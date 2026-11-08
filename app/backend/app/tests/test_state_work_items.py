"""Work-item lifecycle rules: leave, kanban, patches, releases, announcements,
notifications and the work-log edit window."""
import uuid
from datetime import date, datetime, timedelta, timezone

import pytest
from fastapi import HTTPException
from pydantic import ValidationError as SchemaError
from sqlalchemy import select

from app.core.exceptions import ForbiddenError, NotFoundError, ValidationError
from app.core.security import hash_password
from app.models.kanban import Task
from app.models.leave_request import LeaveRequest
from app.models.notification import Notification
from app.models.task_history import TaskHistory
from app.models.team import Team
from app.models.user import User
from app.models.user_team import user_teams
from app.models.worklog import WorkLog, WorkType
from app.services.kanban_service import KanbanService
from app.services.leave_service import LeaveService
from app.services.notification_service import NotificationService
from app.services.worklog_service import WorkLogService


async def _user(db, name, role="user"):
    u = User(email=f"{name}@work.test", username=name, hashed_password=hash_password("Passw0rd!"),
             full_name=name.title(), role=role, is_active=True)
    db.add(u)
    await db.flush()
    return u


async def _team(db, name, *members):
    t = Team(name=name)
    db.add(t)
    await db.flush()
    for m in members:
        await db.execute(user_teams.insert().values(user_id=m.id, team_id=t.id))
    return t


# ─── Leave ────────────────────────────────────────────────────────────────

async def _leave(db, owner, status="pending"):
    leave = LeaveRequest(user_id=owner.id, start_date=date.today() + timedelta(days=5),
                         end_date=date.today() + timedelta(days=6), status=status)
    db.add(leave)
    await db.flush()
    return leave


async def test_cancelled_leave_is_terminal(db, superadmin_user):
    owner = await _user(db, "leaveowner1")
    leave = await _leave(db, owner, "cancelled")
    with pytest.raises(HTTPException) as e:
        await LeaveService(db).update_leave(leave.id, superadmin_user, status="approved")
    assert e.value.status_code == 422


async def test_owner_withdraws_only_unreviewed_leave(db, superadmin_user):
    owner = await _user(db, "leaveowner2")
    svc = LeaveService(db)
    approved = await _leave(db, owner, "approved")
    with pytest.raises(HTTPException) as e:
        await svc.update_leave(approved.id, owner, status="cancelled")
    assert e.value.status_code == 422
    pending = await _leave(db, owner)
    assert (await svc.update_leave(pending.id, owner, status="cancelled")).status == "cancelled"
    # A manager may still cancel an approved leave.
    assert (await svc.update_leave(approved.id, superadmin_user, status="cancelled")).status == "cancelled"


async def test_owner_cannot_write_review_note(db):
    owner = await _user(db, "leaveowner3")
    leave = await _leave(db, owner)
    with pytest.raises(HTTPException) as e:
        await LeaveService(db).update_leave(leave.id, owner, review_note="self review")
    assert e.value.status_code == 403


async def test_manager_reads_only_own_teams_leaves(db):
    mgr = await _user(db, "leavemgr", "team_manager")
    mine, other = await _user(db, "leavemine"), await _user(db, "leaveother")
    await _team(db, "LeaveA", mgr, mine)
    await _team(db, "LeaveB", other)
    svc = LeaveService(db)
    assert (await svc.get_leave((await _leave(db, mine)).id, mgr)).user_id == mine.id
    with pytest.raises(HTTPException) as e:
        await svc.get_leave((await _leave(db, other)).id, mgr)
    assert e.value.status_code == 403


# ─── Kanban ───────────────────────────────────────────────────────────────

async def _board(db, owner, name="Board"):
    svc = KanbanService(db)
    board = await svc.create_board(name, None, "#3b82f6", owner.id)
    cols = await svc.list_columns(board.id)
    return board, cols


async def test_bulk_update_needs_edit_rights(db):
    owner, stranger = await _user(db, "kowner1"), await _user(db, "kstranger1")
    _, cols = await _board(db, owner)
    svc = KanbanService(db)
    task = await svc.create_task("Owner's task", cols[0].id, owner.id, assignee_id=owner.id)
    with pytest.raises(ForbiddenError):
        await svc.bulk_update_tasks([task.id], is_archived=True, requester=stranger)
    await db.refresh(task)
    assert task.is_archived is False


async def test_bulk_move_writes_history_and_appends(db):
    owner = await _user(db, "kowner2")
    _, cols = await _board(db, owner)
    svc = KanbanService(db)
    existing = await svc.create_task("Already there", cols[1].id, owner.id)
    task = await svc.create_task("Moving", cols[0].id, owner.id)
    await svc.bulk_update_tasks([task.id], column_id=cols[1].id, requester=owner)
    await db.refresh(task)
    assert task.column_id == cols[1].id and task.sort_order > existing.sort_order
    moved = await db.execute(select(TaskHistory).where(TaskHistory.task_id == task.id, TaskHistory.action == "moved"))
    assert moved.scalars().first() is not None


async def test_bulk_rejects_invalid_priority(db):
    owner = await _user(db, "kowner3")
    _, cols = await _board(db, owner)
    svc = KanbanService(db)
    task = await svc.create_task("P", cols[0].id, owner.id)
    with pytest.raises(ValidationError):
        await svc.bulk_update_tasks([task.id], priority="urgent", requester=owner)


async def test_move_stays_on_the_tasks_board(db):
    owner = await _user(db, "kowner4")
    _, cols_a = await _board(db, owner, "A")
    _, cols_b = await _board(db, owner, "B")
    svc = KanbanService(db)
    task = await svc.create_task("Stay", cols_a[0].id, owner.id)
    with pytest.raises(ValidationError):
        await svc.move_task(task.id, cols_b[3].id, 0, owner)


async def test_archived_task_is_read_only_until_restored(db):
    owner = await _user(db, "kowner5")
    _, cols = await _board(db, owner)
    svc = KanbanService(db)
    task = await svc.create_task("Archive me", cols[0].id, owner.id)
    await svc.delete_task(task.id, owner)
    with pytest.raises(ValidationError):
        await svc.update_task(task.id, owner, title="Changed")
    with pytest.raises(ValidationError):
        await svc.move_task(task.id, cols[1].id, 0, owner)
    restored = await svc.update_task(task.id, owner, is_archived=False, title="Back")
    assert restored.is_archived is False and restored.title == "Back"


async def test_deleting_a_column_keeps_its_archived_tasks(db, superadmin_user):
    _, cols = await _board(db, superadmin_user)
    svc = KanbanService(db)
    task = await svc.create_task("Archived", cols[2].id, superadmin_user.id)
    await svc.delete_task(task.id, superadmin_user)
    await svc.delete_column(cols[2].id, superadmin_user)
    kept = await db.get(Task, task.id)
    assert kept is not None and kept.column_id == cols[0].id


async def test_changing_jira_ticket_clears_mirrored_status(db):
    owner = await _user(db, "kowner6")
    _, cols = await _board(db, owner)
    svc = KanbanService(db)
    task = await svc.create_task("Jira", cols[0].id, owner.id, jira_ticket="ABC-1")
    task.jira_status = "Done"
    await db.flush()
    updated = await svc.update_task(task.id, owner, jira_ticket="ABC-2")
    assert updated.jira_status is None


async def test_subtasks_need_edit_rights(db):
    from app.schemas.kanban import SubtaskCreate
    owner, reader = await _user(db, "kowner7"), await _user(db, "kreader7")
    _, cols = await _board(db, owner)
    svc = KanbanService(db)
    task = await svc.create_task("Checklist", cols[0].id, owner.id)
    with pytest.raises(ForbiddenError):
        await svc.create_subtask(task.id, SubtaskCreate(title="x"), requester=reader)


async def test_column_settings_belong_to_the_board_manager(db):
    owner = await _user(db, "kowner8")
    other_mgr = await _user(db, "kmgr8", "team_manager")
    _, cols = await _board(db, owner)
    with pytest.raises(ForbiddenError):
        await KanbanService(db).update_column(cols[0].id, None, None, True, None, requester=other_mgr)


async def test_can_edit_flag_matches_the_rule(db):
    mgr = await _user(db, "kmgr9", "team_manager")
    member, outsider = await _user(db, "kmember9"), await _user(db, "koutsider9")
    await _team(db, "K9", mgr, member)
    _, cols = await _board(db, member)
    svc = KanbanService(db)
    t1 = await svc.create_task("Team", cols[0].id, member.id, assignee_id=member.id)
    t2 = await svc.create_task("Other", cols[0].id, outsider.id, assignee_id=outsider.id)
    await svc.annotate_can_edit([t1, t2], mgr)
    assert (t1.can_edit, t2.can_edit) == (True, False)


# ─── Patches, releases, announcements (schemas) ───────────────────────────

def test_patch_status_values_and_nulls():
    from app.schemas.patch import PatchCreate, PatchUpdate
    base = {"customers": ["ACME"], "app_version": "1.0", "apply_date": "2026-01-01"}
    assert PatchCreate(**base).status == "planned"
    with pytest.raises(SchemaError):
        PatchCreate(**base, status="banana")
    with pytest.raises(SchemaError):
        PatchUpdate(status=None)
    with pytest.raises(SchemaError):
        PatchUpdate(app_version=None)
    assert PatchUpdate(environment=None).environment is None  # optional column may be cleared


def test_release_nulls_rejected():
    from app.schemas.release import MilestoneUpdate, PhaseUpdate
    for bad in ({"status": None}, {"start_date": None}, {"name": None}):
        with pytest.raises(SchemaError):
            PhaseUpdate(**bad)
    with pytest.raises(SchemaError):
        MilestoneUpdate(type=None)


async def test_phase_must_belong_to_release_in_url(db):
    from app.services.release_service import ReleaseService
    svc = ReleaseService(db)
    a = await svc.create_release(name="A")
    b = await svc.create_release(name="B")
    phase = await svc.add_phase(a.id, name="P", start_date=date(2026, 1, 1), end_date=date(2026, 1, 5))
    with pytest.raises(NotFoundError):
        await svc.update_phase(phase.id, b.id, name="Hijack")


def test_announcement_validation():
    from app.schemas.announcement import AnnouncementCreate, AnnouncementUpdate
    now = datetime.now(timezone.utc)
    with pytest.raises(SchemaError):
        AnnouncementCreate(title="t", message="m", starts_at=now, ends_at=now - timedelta(hours=1))
    with pytest.raises(SchemaError):
        AnnouncementUpdate(type="banana")
    assert "ends_at" in AnnouncementUpdate(ends_at=None).model_fields_set  # null clears the end date


# ─── Notifications ────────────────────────────────────────────────────────

async def test_unread_count_is_not_capped_by_the_page(db):
    user, other = await _user(db, "notif1"), await _user(db, "notif2")
    for i in range(60):
        db.add(Notification(user_id=user.id, type="info", title=f"n{i}"))
    await db.flush()
    svc = NotificationService(db)
    assert len(await svc.list_for_user(user.id)) == 50
    assert await svc.unread_count(user.id) == 60
    foreign = Notification(user_id=other.id, type="info", title="theirs")
    db.add(foreign)
    await db.flush()
    assert await svc.mark_read(foreign.id, user.id) is False


# ─── Work-log edit window ─────────────────────────────────────────────────

async def _log(db, owner, log_date, created_days_ago=0):
    wt = WorkType(name=f"wt-{uuid.uuid4().hex[:6]}")
    db.add(wt)
    await db.flush()
    log = WorkLog(user_id=owner.id, work_type_id=wt.id, log_date=log_date, duration_hours=1,
                  description="test entry", created_at=datetime.now(timezone.utc) - timedelta(days=created_days_ago))
    db.add(log)
    await db.flush()
    return log


async def test_backdated_entry_is_editable_right_after_creation(db):
    owner = await _user(db, "wl1")
    log = await _log(db, owner, date.today() - timedelta(days=10))
    updated = await WorkLogService(db).update_log(log.id, owner, description="fixed typo")
    assert updated.description == "fixed typo"


async def test_entry_locks_three_days_after_creation(db):
    owner = await _user(db, "wl2")
    log = await _log(db, owner, date.today(), created_days_ago=4)
    with pytest.raises(ForbiddenError):
        await WorkLogService(db).update_log(log.id, owner, description="too late")


async def test_teamless_manager_edits_own_fresh_entry(db):
    mgr = await _user(db, "wl3", "team_manager")
    log = await _log(db, mgr, date.today())
    updated = await WorkLogService(db).update_log(log.id, mgr, description="manager fix")
    assert updated.description == "manager fix"
