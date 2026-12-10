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


def test_bearer_identity_comes_from_verified_java_context(monkeypatch):
    original = httpx.AsyncClient
    def handler(request):
        assert request.headers["Authorization"] == "Bearer test"
        return httpx.Response(200, json={"tenantId": "tenant-a", "userId": "verified-user",
            "roles": ["STAFF"], "permissions": ["LEAD_CREATE"], "enabledFeatures": ["marketing-enrollment"]})
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: original(transport=httpx.MockTransport(handler), **kwargs))
    client = TestClient(app())
    response = client.get("/context", headers={"Authorization": "Bearer test", "X-Tenant-Id": "tenant-a", "X-User-Id": "spoof", "X-User-Permissions": "ADMIN"})
    assert response.json() == {"user": "verified-user", "roles": ["STAFF"], "permissions": ["LEAD_CREATE"], "source": "java-verified"}
    assert client.get("/context", headers={"Authorization": "Bearer test", "X-Tenant-Id": "tenant-b"}).status_code == 401
