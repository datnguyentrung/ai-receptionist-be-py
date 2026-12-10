import httpx
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from app.core.tenant_context import resolve_direct_agent_context


def app():
    value = FastAPI()
    @value.get("/context")
    def read(ctx=Depends(resolve_direct_agent_context)):
        return {"user": ctx.user_id, "roles": ctx.roles, "permissions": ctx.permissions, "source": ctx.source}
    return value


def test_guest_cannot_supply_permissions_or_internal_identity():
    client = TestClient(app())
    response = client.get("/context", headers={"X-Tenant-Id": "tenant-a", "X-User-Id": "spoof",
        "X-User-Roles": "ADMIN", "X-User-Permissions": "LEAD_CREATE", "X-User-Access-Token": "fake"})
    assert response.status_code == 200
    assert response.json()["permissions"] == [] and response.json()["roles"] == []
    assert response.json()["source"] == "direct-guest"


def test_bearer_chat_does_not_lookup_access(monkeypatch):
    def unexpected_lookup(*args, **kwargs):
        raise AssertionError("Chat must not call the access service")
    monkeypatch.setattr(httpx, "AsyncClient", unexpected_lookup)
    client = TestClient(app())
    response = client.get("/context", headers={"Authorization": "Bearer test",
        "X-Tenant-Id": "tenant-a", "X-User-Id": "user-a", "X-User-Permissions": "ADMIN"})
    assert response.status_code == 200
    assert response.json() == {"user": "user-a", "roles": [], "permissions": [], "source": "direct-client"}


def test_access_service_remains_available_explicitly(monkeypatch):
    import asyncio
    from app.services.tbot_access_service import fetch_tbot_access
    original = httpx.AsyncClient
    def handler(request):
        assert request.url.path == "/api/v1/tbot/access"
        assert request.headers["Authorization"] == "Bearer test"
        return httpx.Response(200, json={"tenantId": "tenant-a", "userId": "verified-user",
            "roles": ["STAFF"], "permissions": ["LEAD_CREATE"], "enabledFeatures": ["marketing-enrollment"]})
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: original(transport=httpx.MockTransport(handler), **kwargs))
    ctx = asyncio.run(fetch_tbot_access("tenant-a", "test"))
    assert ctx.user_id == "verified-user"
    assert ctx.permissions == ("LEAD_CREATE",)
