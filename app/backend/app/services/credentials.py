"""Revoking what can act as a user.

A user's credentials are spread over four tables: web sessions (refresh tokens),
one-time links (activation and password-reset tokens), AI connections (OAuth
grants) and authorization codes not yet exchanged for a connection. Every
"cut this user off" path calls this helper so none of them is forgotten.
"""
import uuid

from sqlalchemy import delete, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.oauth import OAuthAuthorizationCode, OAuthGrant
from app.models.user import PasswordResetToken, RefreshToken


async def revoke_user_credentials(
    db: AsyncSession,
    user_id: uuid.UUID,
    *,
    sessions: bool = True,
    one_time_tokens: bool = True,
    ai_connections: bool = True,
) -> None:
    if sessions:
        await db.execute(
            update(RefreshToken)
            .where(RefreshToken.user_id == user_id, RefreshToken.revoked == False)
            .values(revoked=True)
        )
    if one_time_tokens:
        await db.execute(
            update(PasswordResetToken)
            .where(PasswordResetToken.user_id == user_id, PasswordResetToken.used == False)
            .values(used=True)
        )
    if ai_connections:
        await db.execute(
            update(OAuthGrant)
            .where(OAuthGrant.user_id == user_id, OAuthGrant.revoked == False)
            .values(revoked=True)
        )
        # A code issued before the revocation would otherwise still buy a new
        # connection when exchanged a few minutes later.
        await db.execute(
            delete(OAuthAuthorizationCode).where(
                OAuthAuthorizationCode.user_id == user_id,
                OAuthAuthorizationCode.used == False,
            )
        )
