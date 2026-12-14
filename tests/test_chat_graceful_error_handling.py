"""Tests for centralized graceful error handling across BE-Python TBot chat pipeline."""

from __future__ import annotations

import asyncio
import importlib.util
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from app.core.chat_error_handler import (
    CHAT_FALLBACK_MESSAGES,
    ChatErrorCode,
    classify_chat_error,
)
from app.core.tenant_context import TrustedTenantContext, resolve_direct_agent_context

_SPEC = importlib.util.spec_from_file_location(
    "app_api_agent_api_graceful_test",
    Path(__file__).resolve().parents[1] / "app" / "api" / "agent_api.py",
)
assert _SPEC is not None and _SPEC.loader is not None
agent_api = importlib.util.module_from_spec(_SPEC)
sys.modules["app_api_agent_api_graceful_test"] = agent_api
_SPEC.loader.exec_module(agent_api)


def _parse_sse_stream(raw_text: str) -> list[tuple[str, dict]]:
    events: list[tuple[str, dict]] = []
    for block in raw_text.strip().split("\n\n"):
        if not block.strip():
            continue
        event_name = "message"
        data_payload = {}
        for line in block.splitlines():
            if line.startswith("event: "):
                event_name = line.removeprefix("event: ").strip()
            elif line.startswith("data: "):
                data_payload = json.loads(line.removeprefix("data: ").strip())
        events.append((event_name, data_payload))
    return events


class _FakeAttempt:
    def __init__(self, exc: BaseException) -> None:
        self._exc = exc

    def exception(self) -> BaseException:
        return self._exc


class _FakeRetryError(Exception):
    def __init__(self, inner: BaseException) -> None:
        super().__init__(f"RetryError[{inner}]")
        self.last_attempt = _FakeAttempt(inner)


class _StatusError(Exception):
    def __init__(self, status_code: int, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code


class _OpaqueUnknownError(Exception):
    """Custom exception outside standard RuntimeError/ValueError hierarchy."""


def test_classify_chat_error_all_categories() -> None:
    # 503 wrapped in tenacity-style RetryError
    err_503 = _FakeRetryError(_StatusError(503, "503 UNAVAILABLE. This model is currently experiencing high demand."))
    c503 = classify_chat_error(err_503)
    assert c503.code == ChatErrorCode.MODEL_OVERLOADED
    assert c503.user_message == CHAT_FALLBACK_MESSAGES[ChatErrorCode.MODEL_OVERLOADED]

    # 429
    c429 = classify_chat_error(_StatusError(429, "429 RESOURCE_EXHAUSTED"))
    assert c429.code == ChatErrorCode.RATE_LIMITED
    assert c429.user_message == CHAT_FALLBACK_MESSAGES[ChatErrorCode.RATE_LIMITED]

    # Timeout
    ctimeout = classify_chat_error(asyncio.TimeoutError("Request timed out"))
    assert ctimeout.code == ChatErrorCode.REQUEST_TIMEOUT
    assert ctimeout.user_message == CHAT_FALLBACK_MESSAGES[ChatErrorCode.REQUEST_TIMEOUT]

    # Network / connection
    cconn = classify_chat_error(ConnectionResetError("Connection reset by peer"))
    assert cconn.code == ChatErrorCode.CONNECTION_LOST
    assert cconn.user_message == CHAT_FALLBACK_MESSAGES[ChatErrorCode.CONNECTION_LOST]

    # 500 / Agent / FunctionTool / DB
    c500 = classify_chat_error(_StatusError(500, "Internal Server Error"))
    assert c500.code == ChatErrorCode.PROCESSING_FAILED
    assert c500.user_message == CHAT_FALLBACK_MESSAGES[ChatErrorCode.PROCESSING_FAILED]

    ctool = classify_chat_error(RuntimeError("FunctionTool crash: division by zero"))
    assert ctool.code == ChatErrorCode.PROCESSING_FAILED
    assert ctool.user_message == CHAT_FALLBACK_MESSAGES[ChatErrorCode.PROCESSING_FAILED]

    # Unknown
    cunk = classify_chat_error(_OpaqueUnknownError("something weird"))
    assert cunk.code == ChatErrorCode.UNKNOWN_ERROR
    assert cunk.user_message == CHAT_FALLBACK_MESSAGES[ChatErrorCode.UNKNOWN_ERROR]


class _FailingRunner:
    app_name = "taekwondo_assistant"

    def __init__(self, exc_to_raise: BaseException) -> None:
        self._exc = exc_to_raise
        self.session_service = SimpleNamespace(
            get_session=self._get_session,
            create_session=self._create_session,
            append_event=self._append_event,
        )

    async def _get_session(self, **kwargs):
        return SimpleNamespace(id=kwargs["session_id"], state={}, events=[])

    async def _create_session(self, **kwargs):
        return SimpleNamespace(id=kwargs["session_id"], state={}, events=[])

    async def _append_event(self, *args, **kwargs):
        return None

    async def run_async(self, **kwargs):
        if False:
            yield None
        raise self._exc


def _build_test_client(monkeypatch) -> TestClient:
    app = FastAPI()
    app.include_router(agent_api.router)
    app.dependency_overrides[resolve_direct_agent_context] = lambda: TrustedTenantContext(
        tenant_id="tenant-test",
        user_id="user-test",
        roles=["PARENT"],
        permissions=[],
        user_access_token="",
        source="test",
    )
    monkeypatch.setattr(agent_api, "try_resolve_chat_identity", lambda req: None)
    return TestClient(app)


@pytest.mark.parametrize(
    ("exc", "expected_code"),
    [
        (_FakeRetryError(_StatusError(503, "503 UNAVAILABLE")), ChatErrorCode.MODEL_OVERLOADED),
        (_StatusError(429, "429 RESOURCE_EXHAUSTED"), ChatErrorCode.RATE_LIMITED),
        (_StatusError(500, "500 INTERNAL"), ChatErrorCode.PROCESSING_FAILED),
        (asyncio.TimeoutError("LLM timeout"), ChatErrorCode.REQUEST_TIMEOUT),
        (ConnectionError("Network unreachable"), ChatErrorCode.CONNECTION_LOST),
        (RuntimeError("FunctionTool failed"), ChatErrorCode.PROCESSING_FAILED),
        (_OpaqueUnknownError("mystery"), ChatErrorCode.UNKNOWN_ERROR),
    ],
)
def test_stream_chat_graceful_fallback_scenarios(monkeypatch, caplog, exc, expected_code) -> None:
    monkeypatch.setattr(agent_api, "get_agent_runner", lambda: _FailingRunner(exc))
    client = _build_test_client(monkeypatch)

    with caplog.at_level("ERROR"):
        res = client.post(
            "/api/v1/agent/chat/stream",
            json={"message": "Cho mình hỏi lịch học"},
        )

    assert res.status_code == 200
    events = _parse_sse_stream(res.text)
    event_names = [name for name, _ in events]
    assert "error" in event_names
    assert "final" in event_names
    assert "done" in event_names

    err_evt = next(p for n, p in events if n == "error")
    assert err_evt["code"] == expected_code.value
    assert err_evt["message"] == CHAT_FALLBACK_MESSAGES[expected_code]

    final_evt = next(p for n, p in events if n == "final")
    assert final_evt["fallbackUsed"] is True
    assert final_evt["errorCode"] == expected_code.value
    assert final_evt["content"] == CHAT_FALLBACK_MESSAGES[expected_code]

    done_evt = next(p for n, p in events if n == "done")
    assert done_evt["status"] == "FAILED"

    # Logging still records actual failure
    assert any("CHAT_REQUEST_FAILED" in rec.message and expected_code.value in rec.message for rec in caplog.records)


def test_stream_chat_pre_stream_db_error_still_streams_fallback(monkeypatch) -> None:
    monkeypatch.setattr(agent_api, "get_agent_runner", lambda: _FailingRunner(RuntimeError("unused")))

    async def fake_resolve_ctx(raw_req, fallback_ctx):
        identity = SimpleNamespace(
            tenant_id="tenant-test",
            actor_id="user-test",
            user_id="user-test",
            guest_id=None,
            is_guest=False,
            roles=["PARENT"],
            permissions=[],
            user_access_token="",
        )
        return fallback_ctx, identity

    async def failing_prepare_turn(**kwargs):
        raise ConnectionError("PostgreSQL connection lost")

    monkeypatch.setattr(agent_api, "_resolve_effective_context", fake_resolve_ctx)
    monkeypatch.setattr(agent_api.chat_persistence_service, "prepare_turn", failing_prepare_turn)

    client = _build_test_client(monkeypatch)
    res = client.post("/api/v1/agent/chat/stream", json={"message": "Xin chào"})

    assert res.status_code == 200
    events = _parse_sse_stream(res.text)
    final_evt = next(p for n, p in events if n == "final")
    assert final_evt["fallbackUsed"] is True
    assert final_evt["content"] == CHAT_FALLBACK_MESSAGES[ChatErrorCode.CONNECTION_LOST]


def test_stream_chat_preserves_http_validation_and_auth_errors(monkeypatch) -> None:
    client = _build_test_client(monkeypatch)
    # Empty message & no attachments -> HTTP 400 validation error, not swallowed
    res = client.post("/api/v1/agent/chat/stream", json={"message": "   "})
    assert res.status_code == 400


def test_non_streaming_chat_returns_fallback_a2ui_response(monkeypatch) -> None:
    monkeypatch.setattr(
        agent_api,
        "get_agent_runner",
        lambda: _FailingRunner(_StatusError(503, "503 UNAVAILABLE")),
    )
    client = _build_test_client(monkeypatch)
    res = client.post("/api/v1/agent/chat", json={"message": "Học phí thế nào?"})

    assert res.status_code == 200
    body = res.json()
    assert body["fallbackUsed"] is True
    assert body["content"] == [
        {"type": "markdown", "text": CHAT_FALLBACK_MESSAGES[ChatErrorCode.MODEL_OVERLOADED]}
    ]


def test_business_action_http_exception_is_not_swallowed(monkeypatch) -> None:
    class _FakeService:
        manifest = SimpleNamespace(catalog_id="cat-1", catalog_hash="hash-1")

        def is_negotiated(self, caps):
            return True

        async def execute_business_action(self, action):
            raise HTTPException(status_code=422, detail={"message": "Số điện thoại không hợp lệ", "fieldErrors": {"phoneNumber": "Sai định dạng"}})

    monkeypatch.setattr(agent_api, "get_generative_ui_service", lambda: _FakeService())
    client = _build_test_client(monkeypatch)
    res = client.post(
        "/api/v1/agent/actions",
        json={
            "version": "1.0",
            "sessionId": "sess-1",
            "eventId": "evt-1",
            "capabilities": {"supportsA2ui": True, "supportedCatalogIds": ["cat-1"]},
            "action": {
                "name": "admission.register_lead",
                "surfaceId": "surf-1",
                "sourceComponentId": "comp-1",
                "timestamp": "2026-12-11T10:00:00Z",
                "context": {},
            },
        },
    )
    assert res.status_code == 422
