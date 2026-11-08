import uuid
from datetime import date, datetime, timezone
from typing import Optional

from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select
from sqlalchemy.orm import selectinload

from app.models.leave_request import LeaveRequest
from app.models.user import User
from app.models.user_team import user_teams

# The whole lifecycle in one place. "cancelled" is terminal.
TRANSITIONS: dict[str, set[str]] = {
    "pending": {"approved", "rejected", "cancelled"},
    "approved": {"cancelled"},
    "rejected": {"cancelled"},
    "cancelled": set(),
}
STATUSES = set(TRANSITIONS)


class LeaveService:
    def __init__(self, db: AsyncSession):
        self.db = db

    async def _manages(self, requester: User, user_id: uuid.UUID) -> bool:
        """Superadmin, or a team manager sharing a team with the leave's owner."""
        if requester.role == "superadmin":
            return True
        if requester.role != "team_manager":
            return False
        my_team_ids = select(user_teams.c.team_id).where(user_teams.c.user_id == requester.id)
        shared = await self.db.execute(
            select(user_teams.c.team_id).where(
                user_teams.c.user_id == user_id,
                user_teams.c.team_id.in_(my_team_ids),
            ).limit(1)
        )
        return shared.scalar_one_or_none() is not None

    async def create_leave(
        self,
        user_id: uuid.UUID,
        start_date: date,
        end_date: date,
        reason: Optional[str],
    ) -> LeaveRequest:
        if start_date > end_date:
            raise HTTPException(status_code=422, detail="Başlangıç tarihi bitiş tarihinden sonra olamaz.")

        leave = LeaveRequest(
            user_id=user_id,
            start_date=start_date,
            end_date=end_date,
            reason=reason,
            status="pending",  # Requires manager/superadmin approval via PATCH /leaves/{id}
        )
        self.db.add(leave)
        await self.db.flush()

        result = await self.db.execute(
            select(LeaveRequest)
            .where(LeaveRequest.id == leave.id)
            .options(selectinload(LeaveRequest.user), selectinload(LeaveRequest.reviewer))
        )
        return result.scalar_one()

    async def list_leaves(
        self,
        requester: User,
        user_id: Optional[uuid.UUID] = None,
        status: Optional[str] = None,
        date_from: Optional[date] = None,
        date_to: Optional[date] = None,
    ) -> list[LeaveRequest]:
        query = select(LeaveRequest).options(
            selectinload(LeaveRequest.user),
            selectinload(LeaveRequest.reviewer),
        )

        if requester.role == "superadmin":
            if user_id is not None:
                query = query.where(LeaveRequest.user_id == user_id)
        elif requester.role == "team_manager":
            # Scope to users in the manager's teams (junction table is authoritative)
            my_team_ids = select(user_teams.c.team_id).where(user_teams.c.user_id == requester.id)
            team_member_ids = select(user_teams.c.user_id).where(user_teams.c.team_id.in_(my_team_ids))
            query = query.where(LeaveRequest.user_id.in_(team_member_ids))
            if user_id is not None:
                query = query.where(LeaveRequest.user_id == user_id)
        else:
            query = query.where(LeaveRequest.user_id == requester.id)

        if status is not None:
            query = query.where(LeaveRequest.status == status)
        if date_from is not None:
            query = query.where(LeaveRequest.end_date >= date_from)
        if date_to is not None:
            query = query.where(LeaveRequest.start_date <= date_to)

        query = query.order_by(LeaveRequest.created_at.desc())
        result = await self.db.execute(query)
        return list(result.scalars().all())

    async def get_leave(self, leave_id: uuid.UUID, requester: User) -> LeaveRequest:
        result = await self.db.execute(
            select(LeaveRequest)
            .where(LeaveRequest.id == leave_id)
            .options(selectinload(LeaveRequest.user), selectinload(LeaveRequest.reviewer))
        )
        leave = result.scalar_one_or_none()
        if not leave:
            raise HTTPException(status_code=404, detail="İzin talebi bulunamadı.")
        if leave.user_id != requester.id and not await self._manages(requester, leave.user_id):
            raise HTTPException(status_code=403, detail="Bu izin talebine erişim yetkiniz yok.")
        return leave

    async def update_leave(
        self,
        leave_id: uuid.UUID,
        requester: User,
        status: Optional[str] = None,
        review_note: Optional[str] = None,
    ) -> LeaveRequest:
        result = await self.db.execute(
            select(LeaveRequest)
            .where(LeaveRequest.id == leave_id)
            .with_for_update()  # an owner's cancel and a manager's review must not interleave
        )
        leave = result.scalar_one_or_none()
        if not leave:
            raise HTTPException(status_code=404, detail="İzin talebi bulunamadı.")

        is_reviewer = await self._manages(requester, leave.user_id)
        if not is_reviewer and leave.user_id != requester.id:
            raise HTTPException(status_code=403, detail="Bu izin talebini güncelleme yetkiniz yok.")

        if status is not None:
            if status not in STATUSES:
                raise HTTPException(
                    status_code=422,
                    detail=f"Geçersiz durum. Kabul edilenler: {', '.join(sorted(STATUSES))}",
                )
            if leave.status == status:
                raise HTTPException(status_code=422, detail=f"İzin talebi zaten '{status}' durumunda.")
            if status not in TRANSITIONS[leave.status]:
                raise HTTPException(
                    status_code=422,
                    detail=f"'{leave.status}' durumundaki izin talebi '{status}' durumuna geçirilemez.",
                )
            if not is_reviewer:
                # The owner may only withdraw a request nobody has reviewed yet.
                if status != "cancelled":
                    raise HTTPException(status_code=403, detail="Kullanıcılar yalnızca kendi izinlerini iptal edebilir.")
                if leave.status != "pending":
                    raise HTTPException(
                        status_code=422,
                        detail="Yalnızca beklemedeki (pending) izin talepleri iptal edilebilir.",
                    )
            leave.status = status
            if is_reviewer:
                leave.reviewed_by = requester.id
                leave.reviewed_at = datetime.now(timezone.utc)

        if review_note is not None:
            if not is_reviewer:
                raise HTTPException(status_code=403, detail="Değerlendirme notunu yalnızca yönetici yazabilir.")
            leave.review_note = review_note
            leave.reviewed_by = requester.id
            leave.reviewed_at = datetime.now(timezone.utc)

        await self.db.flush()

        result = await self.db.execute(
            select(LeaveRequest)
            .where(LeaveRequest.id == leave_id)
            .options(selectinload(LeaveRequest.user), selectinload(LeaveRequest.reviewer))
            .execution_options(populate_existing=True)
        )
        return result.scalar_one()

    async def delete_leave(self, leave_id: uuid.UUID, requester: User) -> None:
        if requester.role != "superadmin":
            raise HTTPException(status_code=403, detail="Yalnızca superadmin izin talebini silebilir.")

        result = await self.db.execute(
            select(LeaveRequest).where(LeaveRequest.id == leave_id)
        )
        leave = result.scalar_one_or_none()
        if not leave:
            raise HTTPException(status_code=404, detail="İzin talebi bulunamadı.")

        await self.db.delete(leave)
        await self.db.flush()
