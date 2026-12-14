from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import HTTPException
from starlette.requests import Request

from app.services.chat import auth


@pytest.fixture
def anyio_backend():
    return "asyncio"


def request(**extra):
    headers = {"x-auth-provider": "supabase", "authorization": "Bearer user-token",
               "x-tenant-id": "tenant-a", "x-user-id": "spoofed-user",
               "x-user-roles": "ADMIN", "x-user-permissions": "ALL", **extra}
    return Request({"type": "http", "headers": [(k.encode(), v.encode()) for k, v in headers.items()]})


@pytest.fixture
def provider(monkeypatch):
    monkeypatch.setattr(auth.settings, "SUPABASE_URL", "https://project.example")
    monkeypatch.setattr(auth.settings, "SUPABASE_PUBLISHABLE_KEY", "public-key")
    get = AsyncMock(return_value=httpx.Response(200, json={"id": "verified-google-user"}))
    monkeypatch.setattr(httpx.AsyncClient, "get", get)
    return get


@pytest.mark.anyio
async def test_google_identity_is_verified_and_ignores_browser_roles(provider):
    identity = await auth.resolve_chat_identity(request())
    assert identity.user_id == "verified-google-user"
    assert identity.tenant_id == "tenant-a"
    assert not identity.is_guest
    assert identity.guest_id is None
    assert identity.roles == identity.permissions == ()
    provider.assert_awaited_once_with("https://project.example/auth/v1/user", headers={
        "Authorization": "Bearer user-token", "apikey": "public-key"})


@pytest.mark.anyio
@pytest.mark.parametrize("status, expected", [(401, 401), (403, 401), (500, 503), (302, 503)])
async def test_google_invalid_or_unavailable_never_falls_back_to_guest(provider, status, expected):
    provider.return_value = httpx.Response(status, json={})
    with pytest.raises(HTTPException) as error:
        await auth.resolve_chat_identity(request())
    assert error.value.status_code == expected


@pytest.mark.anyio
async def test_google_provider_network_failure(provider):
    provider.side_effect = httpx.ConnectError("offline")
    with pytest.raises(HTTPException) as error:
        await auth.resolve_chat_identity(request())
    assert error.value.status_code == 503


@pytest.mark.anyio
async def test_missing_google_token_cannot_use_guest_headers(provider):
    with pytest.raises(HTTPException) as error:
        await auth.resolve_chat_identity(request(authorization="", **{"x-guest-token": "some-guest-token"}))
    assert error.value.status_code == 401
    provider.assert_not_awaited()
