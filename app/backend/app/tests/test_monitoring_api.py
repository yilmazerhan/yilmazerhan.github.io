"""Monitoring API: permission gating, rate limit and address restrictions."""
import pytest
from httpx import AsyncClient
from unittest.mock import patch

from app.models.user import User
from app.services.monitoring.probe import probe, resolve_target, discover_host_key
from app.tests.conftest import get_auth_headers

PUB = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOMqqnkVzrm0SdG6UOoqKLsabgH5C9okWi0dh2l9GKJl"
SERVER = {"name": "srv", "host": "10.0.0.1", "port": 22, "username": "pamuser"}


@pytest.fixture(autouse=True)
def _reset_rate_limits():
    from app.core.rate_limit import limiter
    limiter.reset()
    yield
    limiter.reset()


class TestPermissions:
    async def test_regular_user_is_refused_everywhere(self, client: AsyncClient, regular_user: User, manager_user: User):
        mgr = await get_auth_headers(client, manager_user.email, "Manager123!")
        sid = (await client.post("/api/v1/monitoring/servers", json=SERVER, headers=mgr)).json()["id"]
        h = await get_auth_headers(client, regular_user.email, "User123!")
        calls = [
            ("get", "/api/v1/monitoring/servers", None),
            ("post", "/api/v1/monitoring/servers", SERVER),
            ("put", f"/api/v1/monitoring/servers/{sid}/settings", SERVER),
            ("patch", f"/api/v1/monitoring/servers/{sid}/notes", {"notes": "x"}),
            ("post", f"/api/v1/monitoring/servers/{sid}/check", None),
            ("delete", f"/api/v1/monitoring/servers/{sid}", None),
            ("post", "/api/v1/monitoring/discover-host-key", {"host": "10.0.0.1", "port": 22}),
            ("post", "/api/v1/monitoring/test-connection",
             {"host": "10.0.0.1", "port": 22, "username": "pamuser", "password": "x", "host_key": PUB, "server_id": sid}),
        ]
        for method, url, body in calls:
            kwargs = {"json": body} if body is not None else {}
            r = await getattr(client, method)(url, headers=h, **kwargs)
            assert r.status_code == 403, (method, url, r.status_code, r.text)

    async def test_manager_has_full_access(self, client: AsyncClient, manager_user: User):
        h = await get_auth_headers(client, manager_user.email, "Manager123!")
        r = await client.post("/api/v1/monitoring/servers", json=SERVER, headers=h)
        assert r.status_code == 201
        sid = r.json()["id"]
        assert (await client.get("/api/v1/monitoring/servers", headers=h)).status_code == 200
        assert (await client.patch(f"/api/v1/monitoring/servers/{sid}/notes", json={"notes": "n"}, headers=h)).status_code == 200
        assert (await client.delete(f"/api/v1/monitoring/servers/{sid}", headers=h)).status_code == 204

    async def test_view_override_grants_read_only(self, client: AsyncClient, superadmin_user: User, regular_user: User):
        su = await get_auth_headers(client, superadmin_user.email, "Admin123!")
        r = await client.put(f"/api/v1/permissions/users/{regular_user.id}", headers=su,
                             json={"overrides": [{"module": "monitoring", "action": "view", "is_allowed": True}]})
        assert r.status_code == 200, r.text  # 'monitoring' is a valid permission_module value
        h = await get_auth_headers(client, regular_user.email, "User123!")
        assert (await client.get("/api/v1/monitoring/servers", headers=h)).status_code == 200
        assert (await client.post("/api/v1/monitoring/servers", json=SERVER, headers=h)).status_code == 403
        assert (await client.post("/api/v1/monitoring/discover-host-key", json={"host": "10.0.0.1", "port": 22},
                                  headers=h)).status_code == 403
        me = (await client.get("/api/v1/permissions/effective/me", headers=h)).json()
        assert me["permissions"]["monitoring"] == {"create": False, "edit": False, "delete": False, "view": True}


class TestProbeEndpointsLimits:
    async def test_discover_is_rate_limited(self, client: AsyncClient, manager_user: User):
        h = await get_auth_headers(client, manager_user.email, "Manager123!")
        codes = [(await client.post("/api/v1/monitoring/discover-host-key", json={"host": "127.0.0.1", "port": 22},
                                    headers=h)).status_code for _ in range(11)]
        assert codes[:10] == [422] * 10  # loopback refused, but every call counts
        assert codes[10] == 429

    async def test_test_connection_is_rate_limited(self, client: AsyncClient, manager_user: User):
        h = await get_auth_headers(client, manager_user.email, "Manager123!")
        body = {"host": "127.0.0.1", "port": 22, "username": "pamuser", "password": "guess", "host_key": PUB}
        codes = [(await client.post("/api/v1/monitoring/test-connection", json=body, headers=h)).status_code
                 for _ in range(11)]
        assert 429 in codes and codes.index(429) == 10

    async def test_discover_refuses_loopback(self, client: AsyncClient, manager_user: User):
        h = await get_auth_headers(client, manager_user.email, "Manager123!")
        r = await client.post("/api/v1/monitoring/discover-host-key", json={"host": "localhost", "port": 22}, headers=h)
        assert r.status_code == 422 and "not allowed" in r.text


class TestAddressRestrictions:
    @pytest.mark.parametrize("host", ["127.0.0.1", "127.1.2.3", "::1", "::ffff:127.0.0.1", "169.254.169.254",
                                      "0.0.0.0", "0.1.2.3", "224.0.0.1", "localhost"])
    def test_blocked(self, host):
        with pytest.raises(ValueError):
            resolve_target(host)

    @pytest.mark.parametrize("host", ["10.0.0.1", "172.16.5.4", "192.168.1.10", "8.8.8.8"])
    def test_allowed(self, host):
        assert resolve_target(host) == host

    def test_unresolvable_name(self):
        with pytest.raises(LookupError):
            resolve_target("no-such-host.invalid")

    def test_probe_refuses_loopback_before_connecting(self):
        with patch("subprocess.Popen") as popen:
            r = probe("127.0.0.1", 22, "pamuser", "pw", None, PUB, "/pam/gui/netright/netright.properties")
        assert r == {"status": "error", "error": "address_not_allowed"}
        popen.assert_not_called()

    def test_probe_connects_to_the_resolved_address(self):
        """A name is resolved once; ssh gets the IP, so DNS cannot change in between."""
        seen = {}

        class FakePopen:
            def __init__(self, args, **kw):
                seen["args"] = args
                self.pid, self.returncode = 0, 255
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def wait(self, timeout=None): return 255

        with patch("app.services.monitoring.probe.socket.getaddrinfo",
                   return_value=[(2, 1, 6, "", ("10.9.8.7", 0))]), \
             patch("app.services.monitoring.probe.subprocess.Popen", FakePopen):
            probe("pam.example.com", 22, "pamuser", "pw", None, PUB, "/pam/gui/netright/netright.properties")
        args = seen["args"]
        assert args[args.index("--") + 1] == "10.9.8.7"

    def test_discover_refuses_link_local(self):
        with pytest.raises(ValueError):
            discover_host_key("169.254.169.254", 22)
