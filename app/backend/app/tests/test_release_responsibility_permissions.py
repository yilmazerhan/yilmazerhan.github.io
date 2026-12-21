"""Releases and Responsibility honour the permission system (role defaults + per-user overrides)."""
from httpx import AsyncClient

from app.models.user import User
from app.tests.conftest import get_auth_headers

PHASE = {"name": "Dev", "start_date": "2026-01-01", "end_date": "2026-01-31"}


async def _override(client, admin, user, module, action, allowed):
    r = await client.put(
        f"/api/v1/permissions/users/{user.id}",
        json={"overrides": [{"module": module, "action": action, "is_allowed": allowed}]},
        headers=admin,
    )
    assert r.status_code == 200, r.text


class TestDefaultsUnchanged:
    async def test_non_superadmin_can_read_but_not_write(
        self, client: AsyncClient, superadmin_user: User, manager_user: User, regular_user: User
    ):
        admin = await get_auth_headers(client, superadmin_user.email, "Admin123!")
        rid = (await client.post("/api/v1/releases", json={"name": "R1"}, headers=admin)).json()["id"]
        gid = (await client.post("/api/v1/responsibility-groups", json={"name": "G1"}, headers=admin)).json()["id"]
        for u, pw in [(manager_user, "Manager123!"), (regular_user, "User123!")]:
            h = await get_auth_headers(client, u.email, pw)
            assert (await client.get("/api/v1/releases", headers=h)).status_code == 200
            assert (await client.get("/api/v1/responsibility-groups", headers=h)).status_code == 200
            assert (await client.post("/api/v1/releases", json={"name": "x"}, headers=h)).status_code == 403
            assert (await client.patch(f"/api/v1/releases/{rid}", json={"name": "x"}, headers=h)).status_code == 403
            assert (await client.post(f"/api/v1/releases/{rid}/phases", json=PHASE, headers=h)).status_code == 403
            assert (await client.delete(f"/api/v1/releases/{rid}", headers=h)).status_code == 403
            assert (await client.post("/api/v1/responsibility-groups", json={"name": "x"}, headers=h)).status_code == 403
            assert (await client.patch(f"/api/v1/responsibility-groups/{gid}", json={"name": "x"}, headers=h)).status_code == 403
            assert (await client.post(f"/api/v1/responsibility-groups/{gid}/members",
                                      json={"user_id": str(u.id)}, headers=h)).status_code == 403
            assert (await client.delete(f"/api/v1/responsibility-groups/{gid}", headers=h)).status_code == 403


class TestOverrides:
    async def test_release_overrides_can_be_saved_and_take_effect(
        self, client: AsyncClient, superadmin_user: User, manager_user: User
    ):
        admin = await get_auth_headers(client, superadmin_user.email, "Admin123!")
        await _override(client, admin, manager_user, "releases", "create", True)
        h = await get_auth_headers(client, manager_user.email, "Manager123!")
        r = await client.post("/api/v1/releases", json={"name": "R2"}, headers=h)
        assert r.status_code == 201, r.text
        rid = r.json()["id"]
        # create does not imply edit: phases are part of editing a release
        assert (await client.post(f"/api/v1/releases/{rid}/phases", json=PHASE, headers=h)).status_code == 403
        assert (await client.delete(f"/api/v1/releases/{rid}", headers=h)).status_code == 403

    async def test_release_edit_override_covers_phases(
        self, client: AsyncClient, superadmin_user: User, manager_user: User
    ):
        admin = await get_auth_headers(client, superadmin_user.email, "Admin123!")
        rid = (await client.post("/api/v1/releases", json={"name": "R3"}, headers=admin)).json()["id"]
        await _override(client, admin, manager_user, "releases", "edit", True)
        h = await get_auth_headers(client, manager_user.email, "Manager123!")
        assert (await client.post(f"/api/v1/releases/{rid}/phases", json=PHASE, headers=h)).status_code == 201

    async def test_responsibility_overrides_can_be_saved_and_take_effect(
        self, client: AsyncClient, superadmin_user: User, manager_user: User
    ):
        admin = await get_auth_headers(client, superadmin_user.email, "Admin123!")
        gid = (await client.post("/api/v1/responsibility-groups", json={"name": "G2"}, headers=admin)).json()["id"]
        await _override(client, admin, manager_user, "responsibility", "edit", True)
        h = await get_auth_headers(client, manager_user.email, "Manager123!")
        r = await client.post(f"/api/v1/responsibility-groups/{gid}/members",
                              json={"user_id": str(manager_user.id)}, headers=h)
        assert r.status_code == 201, r.text
        assert (await client.delete(f"/api/v1/responsibility-groups/{gid}", headers=h)).status_code == 403

    async def test_view_can_be_revoked(
        self, client: AsyncClient, superadmin_user: User, regular_user: User
    ):
        admin = await get_auth_headers(client, superadmin_user.email, "Admin123!")
        await _override(client, admin, regular_user, "releases", "view", False)
        h = await get_auth_headers(client, regular_user.email, "User123!")
        assert (await client.get("/api/v1/releases", headers=h)).status_code == 403
        assert (await client.get("/api/v1/responsibility-groups", headers=h)).status_code == 200
