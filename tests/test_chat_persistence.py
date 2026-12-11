from __future__ import annotations

import base64
import hashlib
import hmac
import sys
import time
import types
import uuid
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import HTTPException
from starlette.requests import Request

# Avoid importing unrelated routers (e.g. face_embedding_api -> cv2) via app/api/__init__.py
if "app.api" not in sys.modules:
    _api_pkg = types.ModuleType("app.api")
    _api_pkg.__path__ = [str(Path(__file__).resolve().parents[1] / "app" / "api")]
    sys.modules["app.api"] = _api_pkg

from app.api.chat_api import claim_guest_conversations
from app.models.chat import ChatMessageStatus, ChatRole
from app.schemas.chat_schema import ClaimGuestConversationsRequest
from app.services.chat.auth import (
    GUEST_TOKEN_PREFIX,
    USER_TOKEN_PREFIX,
    ChatIdentity,
    resolve_chat_identity,
    try_resolve_chat_identity,
    verify_signed_token,
)
from app.services.chat.service import GUEST_TTL_DAYS, ChatPersistenceService


def _sign_test_token(
    prefix: str,
    tenant_id: str,
    principal_id: str,
    expires_epoch: int,
    secret: str,
) -> str:
    body = f"{prefix}|{tenant_id}|{principal_id}|{expires_epoch}".encode("utf-8")
    payload_b64 = base64.urlsafe_b64encode(body).decode("ascii").rstrip("=")
    sig = hmac.new(
        secret.encode("utf-8"),
        payload_b64.encode("ascii"),
        hashlib.sha256,
    ).digest()
    sig_b64 = base64.urlsafe_b64encode(sig).decode("ascii").rstrip("=")
    return f"{payload_b64}.{sig_b64}"


def _make_request(headers: dict[str, str]) -> Request:
    scope = {
        "type": "http",
        "method": "GET",
        "path": "/api/v1/chat/conversations",
        "headers": [(k.lower().encode("latin-1"), v.encode("latin-1")) for k, v in headers.items()],
    }
    return Request(scope)


def test_verify_signed_token_valid_and_invalid() -> None:
    secret = "test-internal-secret"
    future = int(time.time()) + 3600
    past = int(time.time()) - 10

    user_tok = _sign_test_token(USER_TOKEN_PREFIX, "t-1", "u-1", future, secret)
    guest_tok = _sign_test_token(GUEST_TOKEN_PREFIX, "t-1", "g-1", future, secret)
    expired_tok = _sign_test_token(GUEST_TOKEN_PREFIX, "t-1", "g-1", past, secret)

    assert verify_signed_token(user_tok, USER_TOKEN_PREFIX, secret) == ("t-1", "u-1", future)
    assert verify_signed_token(guest_tok, GUEST_TOKEN_PREFIX, secret) == ("t-1", "g-1", future)
    assert verify_signed_token(user_tok, GUEST_TOKEN_PREFIX, secret) is None
    assert verify_signed_token(expired_tok, GUEST_TOKEN_PREFIX, secret) is None
    assert verify_signed_token(user_tok + "tampered", USER_TOKEN_PREFIX, secret) is None
    assert verify_signed_token("", USER_TOKEN_PREFIX, secret) is None


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.mark.anyio
async def test_resolve_chat_identity_modes(monkeypatch: pytest.MonkeyPatch) -> None:
    secret = "test-internal-secret"
    monkeypatch.setattr("app.services.chat.auth.settings.INTERNAL_GATEWAY_TOKEN", secret)
    future = int(time.time()) + 3600

    user_tok = _sign_test_token(USER_TOKEN_PREFIX, "tenant-a", "user-1", future, secret)
    guest_tok = _sign_test_token(GUEST_TOKEN_PREFIX, "tenant-a", "guest-1", future, secret)

    # Valid user token
    ident = await resolve_chat_identity(
        _make_request({"X-Tenant-Id": "tenant-a", "X-Chat-User-Token": user_tok})
    )
    assert ident.tenant_id == "tenant-a"
    assert ident.user_id == "user-1"
    assert ident.is_guest is False

    # Valid guest token
    g_ident = await resolve_chat_identity(
        _make_request({"X-Tenant-Id": "tenant-a", "X-Guest-Token": guest_tok})
    )
    assert g_ident.tenant_id == "tenant-a"
    assert g_ident.guest_id == "guest-1"
    assert g_ident.is_guest is True

    # Tenant mismatch -> 403
    with pytest.raises(HTTPException) as exc_403:
        await resolve_chat_identity(
            _make_request({"X-Tenant-Id": "tenant-b", "X-Guest-Token": guest_tok})
        )
    assert exc_403.value.status_code == 403

    # Missing token -> 401
    assert try_resolve_chat_identity(_make_request({"X-Tenant-Id": "tenant-a"})) is None
    with pytest.raises(HTTPException) as exc_401:
        await resolve_chat_identity(_make_request({"X-Tenant-Id": "tenant-a"}))
    assert exc_401.value.status_code == 401

    # Valid internal gateway token
    internal_ident = await resolve_chat_identity(
        _make_request(
            {
                "X-Internal-Service-Token": secret,
                "X-Tenant-Id": "tenant-a",
                "X-User-Id": "user-99",
            }
        )
    )
    assert internal_ident.user_id == "user-99"
    assert internal_ident.is_guest is False


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.mark.anyio
async def test_prepare_turn_lazy_creation_and_guest_ttl() -> None:
    mock_session = AsyncMock()
    mock_session.__aenter__ = AsyncMock(return_value=mock_session)
    mock_session.__aexit__ = AsyncMock(return_value=False)
    session_factory = MagicMock(return_value=mock_session)

    conv_id = uuid.uuid4()
    user_msg_id = uuid.uuid4()
    asst_msg_id = uuid.uuid4()

    mock_repo = MagicMock()
    mock_repo.create_conversation = AsyncMock(return_value=SimpleNamespace(id=conv_id))
    mock_repo.find_message_by_client_id = AsyncMock(return_value=None)
    mock_repo.append_message = AsyncMock(
        side_effect=[
            SimpleNamespace(id=user_msg_id),
            SimpleNamespace(id=asst_msg_id),
        ]
    )

    service = ChatPersistenceService(session_factory=session_factory)
    guest_identity = ChatIdentity(
        tenant_id="tenant-1",
        user_id=None,
        guest_id="guest-1",
        is_guest=True,
    )

    with patch("app.services.chat.service.ChatRepository", return_value=mock_repo):
        prepared = await service.prepare_turn(
            identity=guest_identity,
            conversation_id=None,
            user_content="Học phí lớp Taekwondo thiếu nhi là bao nhiêu?",
            client_message_id="client-1",
            request_id="req-1",
        )

    assert prepared.conversation_id == str(conv_id)
    assert prepared.user_message_id == str(user_msg_id)
    assert prepared.assistant_message_id == str(asst_msg_id)
    assert prepared.already_completed is False

    create_kwargs = mock_repo.create_conversation.call_args.kwargs
    assert create_kwargs["guest_id"] == "guest-1"
    assert create_kwargs["user_id"] is None
    delta = create_kwargs["expires_at"] - datetime.now(timezone.utc)
    assert GUEST_TTL_DAYS - 1 <= delta.days <= GUEST_TTL_DAYS

    first_append = mock_repo.append_message.call_args_list[0].kwargs
    second_append = mock_repo.append_message.call_args_list[1].kwargs
    assert first_append["role"] == ChatRole.USER.value
    assert first_append["status"] == ChatMessageStatus.COMPLETED.value
    assert second_append["role"] == ChatRole.ASSISTANT.value
    assert second_append["status"] == ChatMessageStatus.PENDING.value


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.mark.anyio
async def test_prepare_turn_idempotency_returns_completed_reply() -> None:
    mock_session = AsyncMock()
    mock_session.__aenter__ = AsyncMock(return_value=mock_session)
    mock_session.__aexit__ = AsyncMock(return_value=False)
    session_factory = MagicMock(return_value=mock_session)

    conv_id = uuid.uuid4()
    user_msg_id = uuid.uuid4()
    asst_msg_id = uuid.uuid4()

    mock_repo = MagicMock()
    mock_repo.get_conversation = AsyncMock(return_value=SimpleNamespace(id=conv_id))
    mock_repo.find_message_by_client_id = AsyncMock(
        return_value=SimpleNamespace(id=user_msg_id, request_id="req-old")
    )
    mock_repo.find_assistant_reply_for_request = AsyncMock(
        return_value=SimpleNamespace(
            id=asst_msg_id,
            status=ChatMessageStatus.COMPLETED.value,
            content="Học phí 500.000đ/tháng.",
            ui_payload={"schemaVersion": "1.0", "contentBlocks": [{"type": "markdown", "text": "Học phí 500.000đ/tháng."}]},
        )
    )
    mock_repo.append_message = AsyncMock()

    service = ChatPersistenceService(session_factory=session_factory)
    user_identity = ChatIdentity(
        tenant_id="tenant-1",
        user_id="user-1",
        guest_id=None,
        is_guest=False,
    )

    with patch("app.services.chat.service.ChatRepository", return_value=mock_repo):
        prepared = await service.prepare_turn(
            identity=user_identity,
            conversation_id=str(conv_id),
            user_content="Học phí?",
            client_message_id="client-dup",
            request_id="req-new",
        )

    assert prepared.already_completed is True
    assert prepared.existing_assistant_content == "Học phí 500.000đ/tháng."
    mock_repo.append_message.assert_not_called()


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.mark.anyio
async def test_claim_guest_conversations_enforces_user_and_tenant(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    secret = "test-internal-secret"
    monkeypatch.setattr("app.services.chat.auth.settings.INTERNAL_GATEWAY_TOKEN", secret)
    future = int(time.time()) + 3600
    guest_tok_tenant_a = _sign_test_token(GUEST_TOKEN_PREFIX, "tenant-a", "guest-1", future, secret)
    guest_tok_tenant_b = _sign_test_token(GUEST_TOKEN_PREFIX, "tenant-b", "guest-1", future, secret)

    guest_identity = ChatIdentity(
        tenant_id="tenant-a", user_id=None, guest_id="guest-1", is_guest=True
    )
    user_identity = ChatIdentity(
        tenant_id="tenant-a", user_id="user-1", guest_id=None, is_guest=False
    )

    # Guest cannot claim
    with pytest.raises(HTTPException) as exc_guest:
        await claim_guest_conversations(
            ClaimGuestConversationsRequest(guestToken=guest_tok_tenant_a),
            guest_identity,
        )
    assert exc_guest.value.status_code == 403

    # Cross-tenant claim rejected
    with pytest.raises(HTTPException) as exc_cross:
        await claim_guest_conversations(
            ClaimGuestConversationsRequest(guestToken=guest_tok_tenant_b),
            user_identity,
        )
    assert exc_cross.value.status_code == 403

    # Valid claim succeeds
    with patch(
        "app.api.chat_api.chat_persistence_service.claim_guest_conversations",
        new=AsyncMock(return_value=["conv-1", "conv-2"]),
    ):
        resp = await claim_guest_conversations(
            ClaimGuestConversationsRequest(guestToken=guest_tok_tenant_a),
            user_identity,
        )
    assert resp.claimedCount == 2
    assert resp.conversationIds == ["conv-1", "conv-2"]
