from __future__ import annotations

import base64
import hashlib
import hmac
import time
from dataclasses import dataclass

import httpx

from fastapi import HTTPException, Request, status

from app.core.config import settings
from app.services.chat.account_deletion import account_deletion_service

GUEST_TOKEN_PREFIX = "chat-guest-v1"
USER_TOKEN_PREFIX = "chat-user-v1"


@dataclass(frozen=True)
class ChatIdentity:
    tenant_id: str
    user_id: str | None
    guest_id: str | None
    is_guest: bool
    roles: tuple[str, ...] = ()
    permissions: tuple[str, ...] = ()
    user_access_token: str | None = None
    verified: bool = True
    auth_provider: str = "java"

    @property
    def actor_id(self) -> str:
        if self.user_id:
            return self.user_id
        if self.guest_id:
            return f"guest:{self.guest_id}"
        return "anonymous"


def _b64url_decode(segment: str) -> bytes:
    padding = "=" * (-len(segment) % 4)
    return base64.urlsafe_b64decode(segment + padding)


def verify_signed_token(
    token: str | None,
    expected_prefix: str,
    secret: str | None = None,
) -> tuple[str, str, int] | None:
    """Verify Java-issued HMAC-SHA256 chat capability token.

    Returns `(tenant_id, principal_id, expires_epoch)` or `None` if invalid/expired.
    """
    raw_secret = (secret if secret is not None else settings.INTERNAL_GATEWAY_TOKEN).strip()
    if not token or not raw_secret or len(token) > 2048:
        return None
    parts = token.strip().split(".")
    if len(parts) != 2:
        return None
    payload_b64, sig_b64 = parts
    try:
        expected_mac = hmac.new(
            raw_secret.encode("utf-8"),
            payload_b64.encode("utf-8"),
            hashlib.sha256,
        ).digest()
        provided_mac = _b64url_decode(sig_b64)
        if not hmac.compare_digest(expected_mac, provided_mac):
            return None
        decoded = _b64url_decode(payload_b64).decode("utf-8")
        fields = decoded.split("|")
        if len(fields) != 4 or fields[0] != expected_prefix:
            return None
        tenant_id, principal_id, expires_raw = fields[1], fields[2], fields[3]
        expires_epoch = int(expires_raw)
        if expires_epoch <= int(time.time()):
            return None
        if not tenant_id or not principal_id:
            return None
        return tenant_id, principal_id, expires_epoch
    except Exception:
        return None


def _split_csv(raw: str | None) -> tuple[str, ...]:
    if not raw:
        return ()
    return tuple(part.strip() for part in raw.split(",") if part.strip())


def try_resolve_chat_identity(request: Request) -> ChatIdentity | None:
    """Resolve verified ChatIdentity from request headers, or return None if unverified."""
    header_tenant = (request.headers.get("X-Tenant-Id") or "").strip()
    user_token = (request.headers.get("X-Chat-User-Token") or "").strip()
    guest_token = (request.headers.get("X-Guest-Token") or "").strip()
    internal_token = (request.headers.get("X-Internal-Service-Token") or "").strip()

    user_access_token = (request.headers.get("X-User-Access-Token") or "").strip() or None
    if not user_access_token:
        auth_header = (request.headers.get("Authorization") or "").strip()
        if auth_header.lower().startswith("bearer "):
            user_access_token = auth_header[7:].strip() or None

    roles = _split_csv(request.headers.get("X-User-Roles"))
    permissions = _split_csv(request.headers.get("X-User-Permissions"))

    if user_token:
        parsed = verify_signed_token(user_token, USER_TOKEN_PREFIX)
        if parsed is None:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid or expired X-Chat-User-Token",
            )
        tenant_id, user_id, _ = parsed
        if header_tenant and header_tenant != tenant_id:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Tenant mismatch for chat user token",
            )
        return ChatIdentity(
            tenant_id=tenant_id,
            user_id=user_id,
            guest_id=None,
            is_guest=False,
            roles=roles,
            permissions=permissions,
            user_access_token=user_access_token,
            verified=True,
        )

    if guest_token:
        parsed = verify_signed_token(guest_token, GUEST_TOKEN_PREFIX)
        if parsed is None:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid or expired X-Guest-Token",
            )
        tenant_id, guest_id, _ = parsed
        if header_tenant and header_tenant != tenant_id:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Tenant mismatch for guest token",
            )
        return ChatIdentity(
            tenant_id=tenant_id,
            user_id=None,
            guest_id=guest_id,
            is_guest=True,
            roles=(),
            permissions=(),
            user_access_token=None,
            verified=True,
        )

    configured_secret = settings.INTERNAL_GATEWAY_TOKEN.strip()
    if (
        internal_token
        and configured_secret
        and hmac.compare_digest(internal_token, configured_secret)
    ):
        if not header_tenant:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Missing X-Tenant-Id header",
            )
        header_user = (request.headers.get("X-User-Id") or "").strip() or None
        header_guest = (request.headers.get("X-Guest-Id") or "").strip() or None
        if not header_user and not header_guest:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Missing X-User-Id or X-Guest-Id header",
            )
        return ChatIdentity(
            tenant_id=header_tenant,
            user_id=header_user,
            guest_id=None if header_user else header_guest,
            is_guest=header_user is None,
            roles=roles,
            permissions=permissions,
            user_access_token=user_access_token,
            verified=True,
        )

    return None


async def ensure_chat_identity_not_blocked(identity: ChatIdentity | None) -> None:
    """Reject requests for any user currently blocked for account deletion."""
    if identity is None or not identity.user_id:
        return
    if await account_deletion_service.is_user_blocked(identity.user_id):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "code": "ACCOUNT_DELETION_IN_PROGRESS",
                "message": "Account deletion is in progress.",
            },
        )


async def resolve_chat_identity(request: Request) -> ChatIdentity:
    """FastAPI dependency requiring a verified ChatIdentity."""
    if request.headers.get("X-Auth-Provider") == "supabase":
        identity = await _resolve_supabase_identity(request)
    else:
        identity = try_resolve_chat_identity(request)
        if identity is None:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Missing chat authentication token",
            )
    await ensure_chat_identity_not_blocked(identity)
    return identity


async def _resolve_supabase_identity(request: Request) -> ChatIdentity:
    """Validate the user token with the configured Auth server; never trust browser user IDs."""
    authorization = request.headers.get("Authorization", "")
    tenant_id = request.headers.get("X-Tenant-Id", "").strip()
    if not authorization.lower().startswith("bearer ") or not authorization[7:].strip():
        raise HTTPException(401, "Missing Google authentication token")
    if not tenant_id:
        raise HTTPException(403, "Missing X-Tenant-Id header")
    if not settings.SUPABASE_URL or not settings.SUPABASE_PUBLISHABLE_KEY:
        raise HTTPException(503, "Google chat authentication is not configured")
    try:
        async with httpx.AsyncClient(timeout=10, follow_redirects=False) as client:
            response = await client.get(
                f"{settings.SUPABASE_URL.rstrip('/')}/auth/v1/user",
                headers={"Authorization": authorization, "apikey": settings.SUPABASE_PUBLISHABLE_KEY},
            )
        if response.status_code in (401, 403):
            raise HTTPException(401, "Invalid or expired Google authentication token")
        if response.status_code != 200:
            raise HTTPException(503, "Google authentication provider unavailable")
        user_id = response.json().get("id")
        if not isinstance(user_id, str) or not user_id.strip():
            raise HTTPException(401, "Invalid Google user identity")
    except (httpx.HTTPError, ValueError, TypeError, AttributeError) as exc:
        raise HTTPException(503, "Google authentication provider unavailable") from exc
    return ChatIdentity(tenant_id=tenant_id, user_id=user_id, guest_id=None, is_guest=False, auth_provider="supabase")
