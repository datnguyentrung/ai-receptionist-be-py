"""Tests for Apple 5.1.1(v) Python account deletion: write-blocking, idempotent deletion, and retry safety."""

from __future__ import annotations

import base64
import hashlib
import hmac
import time
import uuid
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from app.api.internal_account_deletion_api import router as internal_deletion_router
from app.core.config import settings
from app.generative_ui.surface_store import ActionIdempotencyStore, SurfaceStore
from app.models.chat import UserDeletionBlock
from app.services.chat.account_deletion import (
    DELETED_USER_TOMBSTONE,
    AccountDeletionService,
)
from app.services.chat.auth import (
    USER_TOKEN_PREFIX,
    ChatIdentity,
    ensure_chat_identity_not_blocked,
    resolve_chat_identity,
)
from app.services.chat.service import ChatPersistenceService


def _make_signed_token(tenant_id: str, user_id: str, secret: str, ttl: int = 300) -> str:
    payload = f"{USER_TOKEN_PREFIX}|{tenant_id}|{user_id}|{int(time.time()) + ttl}"
    payload_b64 = base64.urlsafe_b64encode(payload.encode("utf-8")).decode("ascii").rstrip("=")
    sig = hmac.new(secret.encode("utf-8"), payload_b64.encode("utf-8"), hashlib.sha256).digest()
    sig_b64 = base64.urlsafe_b64encode(sig).decode("ascii").rstrip("=")
    return f"{payload_b64}.{sig_b64}"


class _FakeExecuteResult:
    def __init__(self, *, scalars_list=None, scalar_one=None, rowcount: int = 0) -> None:
        self._scalars_list = scalars_list or []
        self._scalar_one = scalar_one
        self.rowcount = rowcount

    def scalars(self):
        return self

    def all(self):
        return list(self._scalars_list)

    def scalar_one_or_none(self):
        return self._scalar_one


class _FakeAsyncSession:
    def __init__(
        self,
        *,
        blocks: dict[str, UserDeletionBlock],
        conversations: dict[uuid.UUID, dict],
        ontology_refs: dict[str, list[dict]],
        fail_on_execute_call: int | None = None,
    ) -> None:
        self._blocks = blocks
        self._conversations = conversations
        self._ontology_refs = ontology_refs
        self._fail_on_execute_call = fail_on_execute_call
        self._execute_calls = 0
        self.committed = False

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def get(self, model, pk):
        if model is UserDeletionBlock:
            return self._blocks.get(pk)
        return None

    def add(self, obj):
        if isinstance(obj, UserDeletionBlock):
            self._blocks[obj.user_id] = obj

    async def execute(self, stmt):
        self._execute_calls += 1
        if self._fail_on_execute_call and self._execute_calls == self._fail_on_execute_call:
            raise RuntimeError("Simulated transient DB failure")

        sql = str(stmt)
        params = stmt.compile().params

        if "FROM chat.user_deletion_block" in sql:
            uid = next(iter(params.values()))
            found = uid if uid in self._blocks else None
            return _FakeExecuteResult(scalar_one=found)

        if "DELETE FROM chat.conversation" in sql:
            uid = next(iter(params.values()))
            to_delete = [cid for cid, row in self._conversations.items() if row.get("user_id") == uid]
            for cid in to_delete:
                self._conversations.pop(cid, None)
            return _FakeExecuteResult(scalars_list=to_delete)

        if "UPDATE ontology." in sql:
            # Find which user_id is being anonymized
            target_uid = None
            for k, v in params.items():
                if v != DELETED_USER_TOMBSTONE:
                    target_uid = v
            count = 0
            if "knowledge_governance_item" in sql:
                col = "author_user_id" if "SET author_user_id" in sql else "reviewer_user_id"
                for row in self._ontology_refs["governance"]:
                    if row.get(col) == target_uid:
                        row[col] = DELETED_USER_TOMBSTONE
                        count += 1
            elif "knowledge_tenant_proposal" in sql:
                col = "author_user_id" if "SET author_user_id" in sql else "reviewed_by"
                for row in self._ontology_refs["proposals"]:
                    if row.get(col) == target_uid:
                        row[col] = DELETED_USER_TOMBSTONE
                        count += 1
            elif "ingestion_commit_approval" in sql:
                for row in self._ontology_refs["approvals"]:
                    if row.get("user_id") == target_uid:
                        row["user_id"] = DELETED_USER_TOMBSTONE
                        count += 1
            elif "ontology_version" in sql:
                for row in self._ontology_refs["versions"]:
                    if row.get("created_by") == target_uid:
                        row["created_by"] = DELETED_USER_TOMBSTONE
                        count += 1
            return _FakeExecuteResult(rowcount=count)

        return _FakeExecuteResult()

    async def commit(self):
        self.committed = True


def _make_fake_session_factory(blocks, conversations, ontology_refs, fail_once_flag=None):
    def _factory():
        fail_call = None
        if fail_once_flag and fail_once_flag["fail"]:
            fail_once_flag["fail"] = False
            fail_call = 1
        return _FakeAsyncSession(
            blocks=blocks,
            conversations=conversations,
            ontology_refs=ontology_refs,
            fail_on_execute_call=fail_call,
        )

    return _factory


@pytest.mark.asyncio
async def test_block_user_blocks_only_target_and_evicts_runtime_state():
    blocks: dict[str, UserDeletionBlock] = {}
    conversations: dict[uuid.UUID, dict] = {}
    ontology_refs = {"governance": [], "proposals": [], "approvals": [], "versions": []}
    service = AccountDeletionService(
        session_factory=_make_fake_session_factory(blocks, conversations, ontology_refs)
    )

    surfaces = SurfaceStore()
    surfaces.remember(
        tenant_id="t1",
        user_id="user-del",
        session_id="s1",
        messages=[{"createSurface": {"surfaceId": "surf-1", "components": [], "dataModel": {}}}],
    )
    surfaces.remember(
        tenant_id="t1",
        user_id="user-other",
        session_id="s2",
        messages=[{"createSurface": {"surfaceId": "surf-2", "components": [], "dataModel": {}}}],
    )
    idempotency = ActionIdempotencyStore()
    idempotency.put("t1", "user-del", "ev-1", {"ok": True})
    idempotency.put("t1", "user-other", "ev-2", {"ok": True})

    service.register_runtime_evictor(lambda uid: surfaces.evict_user(uid) + idempotency.evict_user(uid))

    blocked = await service.block_user(user_id="user-del", request_id="req-1")
    assert blocked is True
    assert await service.is_user_blocked("user-del") is True
    assert await service.is_user_blocked("user-other") is False

    # Evicted target user's runtime state, preserved other user's state
    assert idempotency.get("t1", "user-del", "ev-1") is None
    assert idempotency.get("t1", "user-other", "ev-2") == {"ok": True}

    # Simulate restart (clear in-memory cache) -> durable DB block still blocks user-del
    service.clear_in_memory_cache()
    assert await service.is_user_blocked("user-del") is True
    assert await service.is_user_blocked("user-other") is False


@pytest.mark.asyncio
async def test_execute_deletion_is_idempotent_and_preserves_other_users_and_ontology():
    blocks: dict[str, UserDeletionBlock] = {}
    conv_u1_t1 = uuid.uuid4()
    conv_u1_t2 = uuid.uuid4()
    conv_u2_t1 = uuid.uuid4()
    conv_guest = uuid.uuid4()
    conversations = {
        conv_u1_t1: {"tenant_id": "t1", "user_id": "user-del", "guest_id": None},
        conv_u1_t2: {"tenant_id": "t2", "user_id": "user-del", "guest_id": None},
        conv_u2_t1: {"tenant_id": "t1", "user_id": "user-other", "guest_id": None},
        conv_guest: {"tenant_id": "t1", "user_id": None, "guest_id": "guest-1"},
    }
    ontology_refs = {
        "governance": [
            {"id": "g1", "author_user_id": "user-del", "reviewer_user_id": "user-other"},
            {"id": "g2", "author_user_id": "user-other", "reviewer_user_id": "user-del"},
        ],
        "proposals": [{"id": "p1", "author_user_id": "user-del", "reviewed_by": None}],
        "approvals": [{"id": "a1", "user_id": "user-del"}],
        "versions": [{"id": "v1", "created_by": "user-del"}],
    }
    service = AccountDeletionService(
        session_factory=_make_fake_session_factory(blocks, conversations, ontology_refs)
    )

    result1 = await service.execute_deletion(
        user_id="user-del",
        request_id="req-1",
        idempotency_key="idem-1",
    )
    assert result1.status == "COMPLETED"
    assert result1.deleted_conversations == 2
    assert result1.anonymized_audit_refs == 5

    # Target user's conversations deleted across both tenants; other user & guest intact
    assert conv_u1_t1 not in conversations
    assert conv_u1_t2 not in conversations
    assert conv_u2_t1 in conversations
    assert conv_guest in conversations

    # Ontology records preserved, actor IDs anonymized to tombstone
    assert len(ontology_refs["governance"]) == 2
    assert ontology_refs["governance"][0]["author_user_id"] == DELETED_USER_TOMBSTONE
    assert ontology_refs["governance"][0]["reviewer_user_id"] == "user-other"
    assert ontology_refs["governance"][1]["reviewer_user_id"] == DELETED_USER_TOMBSTONE
    assert ontology_refs["proposals"][0]["author_user_id"] == DELETED_USER_TOMBSTONE
    assert ontology_refs["approvals"][0]["user_id"] == DELETED_USER_TOMBSTONE
    assert ontology_refs["versions"][0]["created_by"] == DELETED_USER_TOMBSTONE

    # Second call (idempotent replay) succeeds cleanly with 0 deleted
    result2 = await service.execute_deletion(
        user_id="user-del",
        request_id="req-1",
        idempotency_key="idem-1",
    )
    assert result2.status == "COMPLETED"
    assert result2.deleted_conversations == 0
    assert result2.anonymized_audit_refs == 0


@pytest.mark.asyncio
async def test_execute_deletion_partial_failure_retry():
    blocks: dict[str, UserDeletionBlock] = {}
    conv_id = uuid.uuid4()
    conversations = {conv_id: {"tenant_id": "t1", "user_id": "user-retry", "guest_id": None}}
    ontology_refs = {"governance": [], "proposals": [], "approvals": [], "versions": []}
    fail_flag = {"fail": True}
    service = AccountDeletionService(
        session_factory=_make_fake_session_factory(blocks, conversations, ontology_refs, fail_flag)
    )

    with pytest.raises(RuntimeError, match="Simulated transient DB failure"):
        await service.execute_deletion(user_id="user-retry", request_id="req-retry")

    # User is already blocked in-memory despite DB failure
    assert await service.is_user_blocked("user-retry") is True

    # Retry succeeds and deletes the conversation
    result = await service.execute_deletion(user_id="user-retry", request_id="req-retry")
    assert result.status == "COMPLETED"
    assert result.deleted_conversations == 1
    assert conv_id not in conversations


@pytest.mark.asyncio
async def test_still_valid_chat_token_rejected_immediately_when_blocked():
    secret = "test-internal-secret"
    valid_token = _make_signed_token("t1", "user-blocked", secret)

    fake_request = MagicMock()
    fake_request.headers = {
        "X-Tenant-Id": "t1",
        "X-Chat-User-Token": valid_token,
    }

    with (
        patch.object(settings, "INTERNAL_GATEWAY_TOKEN", secret),
        patch(
            "app.services.chat.auth.account_deletion_service.is_user_blocked",
            new=AsyncMock(return_value=True),
        ),
    ):
        with pytest.raises(HTTPException) as exc_info:
            await resolve_chat_identity(fake_request)
        assert exc_info.value.status_code == 403
        assert exc_info.value.detail["code"] == "ACCOUNT_DELETION_IN_PROGRESS"


@pytest.mark.asyncio
async def test_chat_persistence_blocks_claim_and_prepare_turn_for_blocked_user():
    svc = ChatPersistenceService()
    identity = ChatIdentity(tenant_id="t1", user_id="user-blocked", guest_id=None, is_guest=False)

    with patch(
        "app.services.chat.auth.account_deletion_service.is_user_blocked",
        new=AsyncMock(return_value=True),
    ), patch(
        "app.services.chat.service.account_deletion_service.is_user_blocked",
        new=AsyncMock(return_value=True),
    ):
        with pytest.raises(HTTPException) as exc_claim:
            await svc.claim_guest_conversations(
                tenant_id="t1", guest_id="guest-1", user_id="user-blocked"
            )
        assert exc_claim.value.status_code == 403

        with pytest.raises(HTTPException) as exc_turn:
            await svc.prepare_turn(
                identity=identity,
                conversation_id=None,
                user_content="hello",
                client_message_id="m1",
                request_id="r1",
            )
        assert exc_turn.value.status_code == 403


def test_internal_endpoints_auth_and_contract():
    app = FastAPI()
    app.include_router(internal_deletion_router)
    client = TestClient(app)

    with patch.object(settings, "INTERNAL_GATEWAY_TOKEN", "secret-123"):
        # Missing token -> 401
        res = client.post(
            "/api/v1/internal/account-deletion/block",
            json={"userId": "u1", "requestId": "r1"},
        )
        assert res.status_code == 401

        # Valid token -> /block 200
        with patch(
            "app.api.internal_account_deletion_api.account_deletion_service.block_user",
            new=AsyncMock(return_value=True),
        ):
            res = client.post(
                "/api/v1/internal/account-deletion/block",
                headers={"X-Internal-Service-Token": "secret-123"},
                json={"userId": "u1", "requestId": "r1"},
            )
            assert res.status_code == 200
            assert res.json() == {"blocked": True, "userId": "u1", "requestId": "r1"}

        # Valid token -> /execute 200
        from app.services.chat.account_deletion import AccountDeletionResult

        with patch(
            "app.api.internal_account_deletion_api.account_deletion_service.execute_deletion",
            new=AsyncMock(
                return_value=AccountDeletionResult(
                    user_id="u1",
                    request_id="r1",
                    status="COMPLETED",
                    deleted_conversations=3,
                    evicted_sessions=2,
                    anonymized_audit_refs=1,
                )
            ),
        ):
            res = client.post(
                "/api/v1/internal/account-deletion/execute",
                headers={"X-Internal-Service-Token": "secret-123"},
                json={"userId": "u1", "requestId": "r1", "idempotencyKey": "k1"},
            )
            assert res.status_code == 200
            assert res.json() == {
                "status": "COMPLETED",
                "deletedConversations": 3,
                "evictedSessions": 2,
            }
