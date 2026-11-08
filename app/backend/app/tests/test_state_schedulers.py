"""Scheduler and delivery rules: backup schedule/retention, report and inventory
schedules, workflow e-mail recipients/dedup, SSL and Jira single-active."""
import datetime as dt
import uuid
from datetime import date, datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch
from zoneinfo import ZoneInfo

import pytest
from pydantic import ValidationError as SchemaError
from sqlalchemy import select

from app.core.exceptions import ValidationError
from app.core.security import hash_password
from app.models.backup_record import BackupRecord
from app.models.email_log import EmailLog
from app.models.email_template import EmailTemplate
from app.models.email_workflow import EmailWorkflow
from app.models.kanban import KanbanBoard, KanbanColumn, Task
from app.models.report_schedule import ReportSchedule
from app.models.user import User
from app.models.user_team import user_teams
from app.models.team import Team


# ─── Backup ───────────────────────────────────────────────────────────────

def test_backup_schedule_api_uses_the_stored_keys():
    from app.routers.backup import BackupScheduleUpdate
    body = {"backup_enabled": "true", "backup_frequency": "weekly", "backup_hour": "3",
            "backup_minute": "0", "backup_day_of_week": "6", "backup_retention_count": "5"}
    assert BackupScheduleUpdate(**body).as_settings() == {
        "backup_enabled": "true", "backup_frequency": "weekly", "backup_hour": "3",
        "backup_minute": "0", "backup_day_of_week": "6", "backup_retention_count": "5",
    }
    assert BackupScheduleUpdate(backup_enabled=False).as_settings() == {"backup_enabled": "false"}
    for bad in ({"backup_hour": 24}, {"backup_frequency": "hourly"}, {"backup_day_of_week": 7}):
        with pytest.raises(SchemaError):
            BackupScheduleUpdate(**bad)


async def test_failed_attempts_do_not_push_out_good_backups(db):
    from app.services.backup_service import _prune_old_backups, save_schedule
    await save_schedule(db, {"backup_retention_count": "2"})
    base = datetime.now(timezone.utc) - timedelta(hours=1)
    good = []
    for i in range(3):
        r = BackupRecord(filename=f"good_{i}.sql", display_name=f"good {i}", file_size=1,
                         backup_type="scheduled", status="completed", created_at=base + timedelta(minutes=i))
        db.add(r)
        good.append(r)
    for i in range(25):  # a long outage, newer than every good backup
        db.add(BackupRecord(filename=f"failed_{i}.sql", display_name=f"failed {i}", file_size=0,
                            backup_type="scheduled", status="failed",
                            created_at=base + timedelta(minutes=10 + i)))
    await db.flush()
    with patch("os.path.exists", return_value=False):
        await _prune_old_backups(db)
    rows = (await db.execute(select(BackupRecord))).scalars().all()
    kept_good = {r.id for r in rows if r.status == "completed"}
    assert kept_good == {good[1].id, good[2].id}
    assert sum(1 for r in rows if r.status == "failed") == 20


# ─── Report and inventory schedules ───────────────────────────────────────

def _frozen(y, m, d, h=12):
    class Frozen(dt.datetime):
        @classmethod
        def now(cls, tz=None):
            return dt.datetime(y, m, d, h, tzinfo=timezone.utc)
    return Frozen


@pytest.mark.parametrize("today,expected", [
    ((2026, 1, 31), date(2026, 2, 28)),   # used to give Feb 1
    ((2026, 11, 5), date(2026, 11, 30)),  # used to skip November
    ((2026, 12, 31), date(2027, 1, 31)),
])
def test_monthly_day_31_means_last_day(today, expected):
    import app.services.report_schedule_service as rs
    with patch.object(rs, "datetime", _frozen(*today)):
        nxt = rs.compute_next_run("monthly", None, 31, 8)
    assert nxt.astimezone(ZoneInfo("Europe/Istanbul")).date() == expected


def test_report_schedule_bounds():
    from app.schemas.admin import ReportScheduleCreate, ReportScheduleUpdate
    with pytest.raises(SchemaError):
        ReportScheduleCreate(name="r", frequency="daily", hour=24)
    with pytest.raises(SchemaError):
        ReportScheduleCreate(name="r", frequency="hourly")
    with pytest.raises(SchemaError):
        ReportScheduleUpdate(hour=None)
    assert ReportScheduleUpdate(day_of_week=None).day_of_week is None


async def test_one_bad_report_schedule_does_not_stop_the_batch(db):
    from app.services.report_schedule_service import run_due_report_schedules
    past = datetime.now(timezone.utc) - timedelta(minutes=1)
    bad = ReportSchedule(name="bad", frequency="daily", hour=24, recipient_emails=[], is_active=True, next_run_at=past)
    good = ReportSchedule(name="good", frequency="daily", hour=8, recipient_emails=[], is_active=True, next_run_at=past)
    db.add_all([bad, good])
    await db.flush()
    with patch("app.services.report_schedule_service.generate_and_send_report", new_callable=AsyncMock) as send:
        await run_due_report_schedules(db)
    assert bad.next_run_at is None                       # parked, not retried every tick
    assert good.next_run_at > datetime.now(timezone.utc)  # advanced
    assert [c.args[1].name for c in send.call_args_list] == ["good"]


async def test_inventory_schedule_update_can_clear_optional_fields(db):
    from app.models.inventory import InventoryEmailSchedule
    from app.services.inventory_service import InventoryService
    sch = InventoryEmailSchedule(name="inv", frequency="weekly", day_of_week=2, hour=8,
                                 recipient_emails=["a@b.c"], is_active=True)
    db.add(sch)
    await db.flush()
    updated = await InventoryService(db).update_schedule(sch.id, {"day_of_week": None, "frequency": "daily"})
    assert updated.day_of_week is None and updated.frequency == "daily"


# ─── Workflow e-mails ─────────────────────────────────────────────────────

def test_local_day_start_is_local_midnight():
    from app.tasks.email_tasks import _local_day_start_utc
    assert _local_day_start_utc(date(2026, 3, 10), ZoneInfo("Europe/Istanbul")) == datetime(2026, 3, 9, 21, tzinfo=timezone.utc)
    assert _local_day_start_utc(date(2026, 3, 10), ZoneInfo("America/New_York")) == datetime(2026, 3, 10, 4, tzinfo=timezone.utc)


async def _user(db, name, role="user"):
    u = User(email=f"{name}@sched.test", username=name, hashed_password=hash_password("Passw0rd!"),
             full_name=name.title(), role=role, is_active=True)
    db.add(u)
    await db.flush()
    return u


async def _workflow(db, trigger="task_due_soon", recipient_type="assignee", **kw):
    tmpl = EmailTemplate(name="T", slug=f"t-{uuid.uuid4().hex[:8]}", subject="{{ task_title }}", html_body="<p>{{ task_title }}</p>")
    db.add(tmpl)
    await db.flush()
    wf = EmailWorkflow(name="WF", trigger_type=trigger, template_id=tmpl.id, recipient_type=recipient_type,
                       is_active=True, **kw)
    db.add(wf)
    await db.flush()
    return wf


async def _column(db, terminal=False, board_archived=False):
    board = KanbanBoard(name=f"B-{uuid.uuid4().hex[:6]}", is_archived=board_archived)
    db.add(board)
    await db.flush()
    col = KanbanColumn(name="C", board_id=board.id, color="#000", sort_order=0, is_terminal=terminal)
    db.add(col)
    await db.flush()
    return col


async def _task(db, col, assignee, due, title="T"):
    t = Task(title=title, column_id=col.id, assignee_id=assignee.id, created_by=assignee.id, due_date=due, sort_order=0)
    db.add(t)
    await db.flush()
    return t


async def test_every_due_task_is_notified_once(db):
    from app.tasks.email_tasks import _handle_task_due_soon
    user = await _user(db, "due1")
    col = await _column(db)
    due = date.today() + timedelta(days=3)
    t1, t2 = await _task(db, col, user, due, "First"), await _task(db, col, user, due, "Second")
    wf = await _workflow(db)
    with patch("app.tasks.email_tasks._dispatch_email_inline", new_callable=AsyncMock) as send:
        await _handle_task_due_soon(db, wf, due)
        await _handle_task_due_soon(db, wf, due)  # a second tick the same day
    assert send.call_count == 2  # one per task, not one per user, and no repeats
    logged = {r.task_id for r in (await db.execute(select(EmailLog).where(EmailLog.workflow_id == wf.id))).scalars()}
    assert logged == {t1.id, t2.id}


async def test_done_and_archived_board_tasks_are_not_due(db):
    from app.tasks.email_tasks import _handle_task_due_soon
    user = await _user(db, "due2")
    due = date.today() + timedelta(days=3)
    await _task(db, await _column(db, terminal=True), user, due)
    await _task(db, await _column(db, board_archived=True), user, due)
    wf = await _workflow(db)
    with patch("app.tasks.email_tasks._dispatch_email_inline", new_callable=AsyncMock) as send:
        await _handle_task_due_soon(db, wf, due)
    send.assert_not_called()


async def test_team_manager_recipients(db):
    from app.tasks.email_tasks import _task_recipients
    member, mgr, other_mgr = await _user(db, "rm1"), await _user(db, "rmgr1", "team_manager"), await _user(db, "rmgr2", "team_manager")
    team = Team(name=f"R-{uuid.uuid4().hex[:6]}")
    db.add(team)
    await db.flush()
    for u in (member, mgr):
        await db.execute(user_teams.insert().values(user_id=u.id, team_id=team.id))
    task = await _task(db, await _column(db), member, date.today())
    await db.refresh(task, ["assignee", "creator"])
    wf = await _workflow(db, recipient_type="team_manager")
    assert [r[1] for r in await _task_recipients(db, wf, task)] == [mgr.email]
    wf.recipient_type, wf.recipient_users = "specific_emails", ["ops@example.com", "not-an-email"]
    assert await _task_recipients(db, wf, task) == [(None, "ops@example.com", "ops@example.com")]


def test_only_supported_triggers_can_be_created():
    from app.schemas.email import EmailWorkflowCreate
    with pytest.raises(SchemaError):
        EmailWorkflowCreate(name="x", trigger_type="password_reset", template_id=uuid.uuid4(), recipient_type="assignee")


# ─── SSL and Jira ─────────────────────────────────────────────────────────

def _cert_and_key(days=365):
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "test.local")])
    now = datetime.now(timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(days=2)).not_valid_after(now + timedelta(days=days))
            .sign(key, hashes.SHA256()))
    key_pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    return cert.public_bytes(serialization.Encoding.PEM), key_pem


async def test_ssl_upload_rejects_wrong_key_and_expired_certificate(db, superadmin_user):
    from app.services.ssl_service import SslService
    svc = SslService(db)
    cert, _ = _cert_and_key()
    _, other_key = _cert_and_key()
    with pytest.raises(ValidationError):
        await svc.upload_pem("mismatch", cert, other_key, superadmin_user.id)
    expired_cert, expired_key = _cert_and_key(days=-1)
    with pytest.raises(ValidationError):
        await svc.upload_pem("expired", expired_cert, expired_key, superadmin_user.id)


async def test_only_one_certificate_is_active(db, superadmin_user, tmp_path):
    import app.services.ssl_service as ssl_mod
    from app.models.ssl_certificate import SslCertificate
    svc = ssl_mod.SslService(db)
    a = await svc.upload_pem("a", *_cert_and_key(), superadmin_user.id)
    b = await svc.upload_pem("b", *_cert_and_key(), superadmin_user.id)
    with patch.object(ssl_mod, "SSL_CERT_PATH", tmp_path / "current.crt"), \
         patch.object(ssl_mod, "SSL_KEY_PATH", tmp_path / "current.key"):
        await svc.activate_certificate(a.id)
        await svc.activate_certificate(b.id)
        assert (tmp_path / "current.crt").read_bytes() == b.cert_pem
    active = (await db.execute(select(SslCertificate.id).where(SslCertificate.is_active == True))).scalars().all()
    assert active == [b.id]


async def test_one_active_jira_config(db, superadmin_user):
    from app.models.jira_config import JiraConfig
    from app.services.jira_service import JiraService
    svc = JiraService(db)
    first = await svc.create_config("A", "https://a.example", "a@a", "tok", "A", superadmin_user.id)
    second = await svc.create_config("B", "https://b.example", "b@b", "tok", "B", superadmin_user.id)
    await db.refresh(first)
    assert (first.is_active, second.is_active) == (False, True)
    await svc.update_config(first.id, is_active=True)
    await db.refresh(second)
    active = (await db.execute(select(JiraConfig.id).where(JiraConfig.is_active == True))).scalars().all()
    assert active == [first.id]
