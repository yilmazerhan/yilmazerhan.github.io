"""Account lifecycle and credential revocation rules."""
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from app.core.exceptions import ForbiddenError, ValidationError
from app.core.security import generate_refresh_token, generate_secure_token, hash_password
from app.models.oauth import OAuthAuthorizationCode, OAuthClient, OAuthGrant
from app.models.team import Team
from app.models.user import PasswordResetToken, RefreshToken, User
from app.services.auth_service import AuthService
from app.services.user_service import UserService


async def _user(db, name, role="user", active=True, logged_in=True):
    u = User(email=f"{name}@state.test", username=name, hashed_password=hash_password("Passw0rd!"),
             full_name=name.title(), role=role, is_active=active,
             last_login_at=datetime.now(timezone.utc) if logged_in else None)
    db.add(u)
    await db.flush()
    return u


async def _token(db, user, purpose, hours=1):
    raw, h = generate_secure_token()
    db.add(PasswordResetToken(user_id=user.id, token_hash=h, purpose=purpose,
                              expires_at=datetime.now(timezone.utc) + timedelta(hours=hours)))
    await db.flush()
    return raw


async def _credentials(db, user):
    """Give the user one of everything that can act as them."""
    _, h = generate_refresh_token()
    db.add(RefreshToken(user_id=user.id, token_hash=h, expires_at=datetime.now(timezone.utc) + timedelta(hours=12)))
    await _token(db, user, "reset")
    client = OAuthClient(client_id=f"c-{user.username}", client_name="Test", redirect_uris=["http://localhost/cb"])
    db.add(client)
    await db.flush()
    db.add(OAuthGrant(user_id=user.id, client_id=client.client_id, client_name="Test", resource="r",
                      refresh_token_hash=f"g-{user.username}",
                      refresh_expires_at=datetime.now(timezone.utc) + timedelta(days=30)))
    db.add(OAuthAuthorizationCode(code_hash=f"code-{user.username}", client_id=client.client_id, user_id=user.id,
                                  redirect_uri="http://localhost/cb", code_challenge="x" * 43, resource="r",
                                  expires_at=datetime.now(timezone.utc) + timedelta(minutes=5)))
    await db.flush()


async def _live_credentials(db, user) -> dict:
    q = lambda stmt: db.execute(stmt)  # noqa: E731
    return {
        "sessions": len((await q(select(RefreshToken).where(RefreshToken.user_id == user.id, RefreshToken.revoked == False))).all()),
        "links": len((await q(select(PasswordResetToken).where(PasswordResetToken.user_id == user.id, PasswordResetToken.used == False))).all()),
        "grants": len((await q(select(OAuthGrant).where(OAuthGrant.user_id == user.id, OAuthGrant.revoked == False))).all()),
        "codes": len((await q(select(OAuthAuthorizationCode).where(OAuthAuthorizationCode.user_id == user.id))).all()),
    }


# ─── One-time links ───────────────────────────────────────────────────────

async def test_reset_link_cannot_activate_an_account(db):
    user = await _user(db, "deact1", active=False)
    raw = await _token(db, user, "reset")
    with pytest.raises(ValidationError):
        await AuthService(db).activate_account(raw)
    assert user.is_active is False


async def test_activation_link_cannot_reset_a_password(db):
    user = await _user(db, "act1", active=True)
    raw = await _token(db, user, "activation", hours=48)
    with pytest.raises(ValidationError):
        await AuthService(db).reset_password(raw, "NewPassw0rd!")


async def test_activation_burns_spare_activation_links(db):
    user = await _user(db, "pending1", active=False, logged_in=False)
    first = await _token(db, user, "activation", hours=48)
    spare = await _token(db, user, "activation", hours=48)
    await AuthService(db).activate_account(first)
    assert user.is_active is True
    user.is_active = False  # later deactivated by an admin
    with pytest.raises(ValidationError):
        await AuthService(db).activate_account(spare)


async def test_activation_link_does_not_revive_a_deleted_account(db):
    user = await _user(db, "deleted1", active=False, logged_in=False)
    raw = await _token(db, user, "activation", hours=48)
    user.is_deleted = True
    await db.flush()
    with pytest.raises(ValidationError):
        await AuthService(db).activate_account(raw)
    assert user.is_active is False


async def test_reset_link_dies_with_deactivation(db, superadmin_user):
    user = await _user(db, "reset2")
    raw = await _token(db, user, "reset")
    await UserService(db).update_user(user.id, superadmin_user, is_active=False)
    with pytest.raises(ValidationError):
        await AuthService(db).reset_password(raw, "NewPassw0rd!")


async def test_resend_activation_only_for_never_used_accounts(db):
    used = await _user(db, "used1", active=False, logged_in=True)
    with pytest.raises(ValidationError):
        await UserService(db).resend_activation(used.id)
    pending = await _user(db, "pending2", active=False, logged_in=False)
    _, raw = await UserService(db).resend_activation(pending.id)
    await AuthService(db).activate_account(raw)
    assert pending.is_active is True


# ─── Revocation on every "cut off" path ───────────────────────────────────

NONE = {"sessions": 0, "links": 0, "grants": 0, "codes": 0}


async def test_deactivation_revokes_everything(db, superadmin_user):
    user = await _user(db, "cut1")
    await _credentials(db, user)
    await UserService(db).update_user(user.id, superadmin_user, is_active=False)
    assert await _live_credentials(db, user) == NONE


async def test_soft_delete_revokes_everything_and_restore_stays_inactive(db, superadmin_user):
    user = await _user(db, "cut2")
    await _credentials(db, user)
    svc = UserService(db)
    await svc.soft_delete_user(user.id, superadmin_user)
    assert await _live_credentials(db, user) == NONE
    restored = await svc.restore_user(user.id, superadmin_user)
    assert restored.is_deleted is False and restored.is_active is False


async def test_email_change_revokes_links_and_ai_but_keeps_sessions(db, superadmin_user):
    user = await _user(db, "cut3")
    await _credentials(db, user)
    await UserService(db).update_user(user.id, superadmin_user, email="moved@state.test")
    assert await _live_credentials(db, user) == {**NONE, "sessions": 1}


async def test_password_change_revokes_everything(db):
    user = await _user(db, "cut4")
    await _credentials(db, user)
    await UserService(db).change_own_password(user, "Passw0rd!", "Another1!")
    assert await _live_credentials(db, user) == NONE


# ─── Role and activity guards ─────────────────────────────────────────────

async def test_cannot_deactivate_or_demote_yourself(db, superadmin_user):
    svc = UserService(db)
    with pytest.raises(ForbiddenError):
        await svc.update_user(superadmin_user.id, superadmin_user, is_active=False)
    with pytest.raises(ForbiddenError):
        await svc.update_user(superadmin_user.id, superadmin_user, role="user")
    # Re-sending the unchanged values (what the edit form does) is fine.
    await svc.update_user(superadmin_user.id, superadmin_user, role="superadmin", is_active=True, full_name="Renamed")
    assert superadmin_user.full_name == "Renamed"


async def test_last_active_superadmin_is_protected(db, superadmin_user):
    other = await _user(db, "admin2", role="superadmin")
    svc = UserService(db)
    await svc.update_user(other.id, superadmin_user, is_active=False)  # superadmin_user remains
    with pytest.raises(ForbiddenError):
        await svc._ensure_other_active_superadmin(superadmin_user.id)


async def test_team_manager_can_update_own_profile(db, manager_user):
    updated = await UserService(db).update_own_profile(manager_user, full_name="New Name", preferred_language="en")
    assert updated.full_name == "New Name" and updated.preferred_language == "en"


async def test_demoted_manager_hands_over_their_teams(db, superadmin_user):
    mgr = await _user(db, "mgr1", role="team_manager")
    team = Team(name="Handover", manager_id=mgr.id)
    db.add(team)
    await db.flush()
    await UserService(db).update_user(mgr.id, superadmin_user, role="user")
    await db.refresh(team)
    assert team.manager_id != mgr.id


# ─── HTTP behaviour ───────────────────────────────────────────────────────

async def test_inactive_user_token_is_unauthenticated(db, client):
    from app.core.security import create_access_token
    user = await _user(db, "inactive401", active=False)
    r = await client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {create_access_token(user.id, user.role)}"})
    assert r.status_code == 401
