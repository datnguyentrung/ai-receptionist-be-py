"""FastAPI Router for ADK Agent SSE chat streaming and session endpoints."""

from __future__ import annotations

import asyncio
import base64
import json
import hashlib
import logging
import time
from collections.abc import AsyncGenerator
from datetime import UTC, datetime
from enum import StrEnum
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Any, Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile, status
from fastapi.responses import StreamingResponse
from google.adk.agents import RunConfig
from google.adk.agents._streaming_mode import StreamingMode
from google.adk.artifacts import InMemoryArtifactService
from google.adk.events import Event, EventActions
from google.adk.runners import Runner
from google.adk.sessions import InMemorySessionService
from google.genai import types
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.agent.agent import app as adk_app
from app.core.chat_error_handler import (
    CHAT_FALLBACK_MESSAGES,
    ChatErrorCode,
    ClassifiedChatError,
    build_fallback_chat_response,
    build_fallback_content_blocks,
    classify_chat_error,
)
from app.core.observability import (
    scrub_sensitive_data,
    set_span_error,
    set_span_output,
    trace_request_context,
)
from app.core.tenant_context import (
    TrustedTenantContext,
    resolve_direct_agent_context,
    tenant_context_scope,
)
from app.generative_ui import get_generative_ui_service
from app.generative_ui.invocation_context import (
    PresentationInvocationContext,
    presentation_invocation_scope,
)
from app.generative_ui.models import (
    A2uiActionRequest,
    A2uiChatRequest,
    A2uiChatResponse,
    A2uiContentBlock,
    ClientCapabilities,
    MarkdownContentBlock,
)
from app.generative_ui.validator import A2uiValidationFailure
from app.generative_ui.surface_store import SurfaceRecord
from app.services.chat import (
    ChatIdentity,
    PreparedTurn,
    chat_persistence_service,
    try_resolve_chat_identity,
    resolve_chat_identity,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/agent", tags=["Agent Chat (SSE)"])

_SSE_HEADERS = {
    "Cache-Control": "no-cache",
    "Connection": "keep-alive",
    "X-Accel-Buffering": "no",
}


class ChatStatus(StrEnum):
    RECEIVED = "RECEIVED"
    PROCESSING = "PROCESSING"
    SEARCHING = "SEARCHING"
    GENERATING = "GENERATING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"


_STATUS_MESSAGES: dict[ChatStatus, str] = {
    ChatStatus.RECEIVED: "TBot đang xử lý...",
    ChatStatus.PROCESSING: "TBot đang suy nghĩ...",
    ChatStatus.SEARCHING: "TBot đang tìm thông tin...",
    ChatStatus.GENERATING: "TBot đang soạn câu trả lời...",
    ChatStatus.COMPLETED: "",
    ChatStatus.FAILED: CHAT_FALLBACK_MESSAGES[ChatErrorCode.PROCESSING_FAILED],
}


def _status_frame(request_id: str, chat_status: ChatStatus) -> str:
    return _sse_frame(
        "status",
        {
            "type": "status",
            "requestId": request_id,
            "status": chat_status.value,
            "message": _STATUS_MESSAGES[chat_status],
        },
    )


def _commit_final_response(
    *,
    request_id: str,
    content: str,
    content_blocks: list[dict[str, Any]] | None = None,
    templates: dict[str, dict[str, Any]] | None = None,
    catalog_id: str | None = None,
    catalog_hash: str | None = None,
    message_id: str | None = None,
    conversation_id: str | None = None,
    fallback_used: bool = False,
    error_code: str | None = None,
) -> str:
    """Single commit point allowed to emit the atomic `final` SSE message."""
    cleaned = content.strip()
    if not cleaned:
        raise ValueError("Empty agent response")
    payload: dict[str, Any] = {
        "type": "final",
        "requestId": request_id,
        "messageId": message_id or f"msg_{uuid4().hex[:12]}",
        "content": cleaned,
        "createdAt": datetime.now(UTC).isoformat(),
    }
    if conversation_id:
        payload["conversationId"] = conversation_id
    if content_blocks:
        payload["contentBlocks"] = content_blocks
    if templates:
        payload["templates"] = templates
    if catalog_id:
        payload["catalogId"] = catalog_id
    if catalog_hash:
        payload["catalogHash"] = catalog_hash
    if fallback_used:
        payload["fallbackUsed"] = True
    if error_code:
        payload["errorCode"] = error_code
    return _sse_frame("final", payload)


class AgentFileAttachment(BaseModel):
    """Tệp đính kèm gửi vào phiên chat (ví dụ tài liệu .md/.txt để ingestion)."""

    filename: str = Field(
        min_length=1, description="Tên file hiển thị (artifact_name)."
    )
    mime_type: str = Field(
        default="text/markdown", description="Định dạng MIME của tệp."
    )
    text: str | None = Field(
        default=None, description="Nội dung văn bản UTF-8 trực tiếp."
    )
    content_base64: str | None = Field(
        default=None, description="Nội dung nhị phân mã hóa Base64."
    )
    file_path: str | None = Field(
        default=None,
        description="Đường dẫn tương đối trong repo (ví dụ: 'docs/cam_nang_taekwondo_van_quan_chi_tiet.md').",
    )


class AgentChatRequest(BaseModel):
    """Yêu cầu chat streaming qua SSE với hệ thống ADK Agent."""

    model_config = ConfigDict(populate_by_name=True)

    message: str = Field(
        default="", description="Tin nhắn của người dùng gửi tới Agent."
    )
    user_id: str = Field(
        default="default_user", min_length=1, description="Mã định danh người dùng."
    )
    session_id: str | None = Field(
        default=None,
        description="Mã phiên hội thoại (nếu bỏ trống hệ thống sẽ tự tạo UUID mới).",
    )
    conversation_id: str | None = Field(
        default=None,
        alias="conversationId",
        description="Mã hội thoại lưu trữ trong PostgreSQL (tạo mới khi gửi tin nhắn đầu tiên).",
    )
    client_message_id: str | None = Field(
        default=None,
        alias="clientMessageId",
        description="Idempotency key do client tạo cho tin nhắn người dùng.",
    )
    attachments: list[AgentFileAttachment] = Field(
        default_factory=list,
        description="Danh sách tệp đính kèm được lưu làm ADK Artifact trong session.",
    )
    stream_tokens: bool = Field(
        default=True,
        description="Phát tuần tự các khối Text/A2UI đã validate qua SSE; không phát JSON/token UI chưa hoàn chỉnh.",
    )
    capabilities: ClientCapabilities = Field(default_factory=ClientCapabilities)
    referral_journey_token: str | None = Field(default=None, alias="referralJourneyToken", max_length=2048)
    presentation_preference: Literal["AUTO", "TEXT_ONLY", "UI_ALLOWED"] = Field(
        default="AUTO", alias="presentationPreference"
    )


@lru_cache(maxsize=1)
def get_agent_runner() -> Runner:
    """Khởi tạo singleton ADK Runner gắn với `adk_app` (HybridRootAgent + 4 plugins)."""
    return Runner(
        app=adk_app,
        session_service=InMemorySessionService(),
        artifact_service=InMemoryArtifactService(),
        auto_create_session=True,
    )


def _sse_frame(event_name: str, payload: dict[str, Any]) -> str:
    data = json.dumps(payload, ensure_ascii=False, default=str)
    return f"event: {event_name}\ndata: {data}\n\n"


def _resolve_attachment_bytes(attachment: AgentFileAttachment) -> bytes:
    if attachment.text is not None:
        return attachment.text.encode()
    if attachment.content_base64 is not None:
        try:
            return base64.b64decode(attachment.content_base64, validate=True)
        except Exception as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Invalid base64 content for attachment '{attachment.filename}': {exc}",
            ) from exc
    if attachment.file_path is not None:
        workspace_root = Path.cwd().resolve()
        candidate = (workspace_root / attachment.file_path).resolve()
        if not candidate.is_relative_to(workspace_root) or not candidate.is_file():
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Attachment file_path is invalid or does not exist: {attachment.file_path}",
            )
        return candidate.read_bytes()
    raise HTTPException(
        status_code=status.HTTP_400_BAD_REQUEST,
        detail=f"Attachment '{attachment.filename}' must provide text, content_base64, or file_path.",
    )


def _build_user_content(
    message: str,
    attachments: list[tuple[str, str, bytes]],
) -> types.Content:
    parts: list[types.Part] = []
    if message.strip():
        parts.append(types.Part(text=message))
    for filename, mime_type, raw_bytes in attachments:
        parts.append(
            types.Part(
                inline_data=types.Blob(
                    display_name=filename,
                    mime_type=mime_type or "text/plain",
                    data=raw_bytes,
                )
            )
        )
    if not parts:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Either message or at least one file attachment is required.",
        )
    return types.Content(role="user", parts=parts)


def _scoped_ids(
    tenant_context: TrustedTenantContext, session_id: str
) -> tuple[str, str]:
    user_id = f"{tenant_context.tenant_id}:{tenant_context.user_id}"
    scoped_session = (
        session_id
        if session_id.startswith(f"{tenant_context.tenant_id}:")
        else f"{tenant_context.tenant_id}:{session_id}"
    )
    return user_id, scoped_session


async def _set_a2ui_session_state(
    runner: Runner,
    *,
    scoped_user_id: str,
    scoped_session_id: str,
    enabled: bool,
    presentation_preference: str = "AUTO",
    capabilities: ClientCapabilities | None = None,
    referral_journey_token: str | None = None,
) -> None:
    state_delta = {
        "a2ui:enabled": enabled,
        "presentation:preference": presentation_preference,
        "a2ui:capabilities": list(
            (capabilities or ClientCapabilities()).supported_component_types
        ),
        "presentation:data_available": False,
        "presentation:data_refs": [],
    }
    if referral_journey_token:
        state_delta["interaction:referral_journey_token"] = referral_journey_token
    session = await runner.session_service.get_session(
        app_name=runner.app_name,
        user_id=scoped_user_id,
        session_id=scoped_session_id,
    )
    if session is None:
        await runner.session_service.create_session(
            app_name=runner.app_name,
            user_id=scoped_user_id,
            session_id=scoped_session_id,
            state=state_delta,
        )
        return
    await runner.session_service.append_event(
        session,
        Event(
            author="a2ui_capability",
            actions=EventActions(state_delta=state_delta),
        ),
    )


async def _run_agent_once(
    *,
    runner: Runner,
    tenant_context: TrustedTenantContext,
    session_id: str,
    user_content: types.Content,
    a2ui_enabled: bool,
    presentation_preference: str = "AUTO",
    capabilities: ClientCapabilities | None = None,
    referral_journey_token: str | None = None,
) -> tuple[str, str]:
    scoped_user_id, scoped_session_id = _scoped_ids(tenant_context, session_id)
    await _set_a2ui_session_state(
        runner,
        scoped_user_id=scoped_user_id,
        scoped_session_id=scoped_session_id,
        enabled=a2ui_enabled,
        presentation_preference=presentation_preference,
        capabilities=capabilities,
        referral_journey_token=referral_journey_token,
    )
    draft_response = ""
    with tenant_context_scope(tenant_context):
        async with asyncio.timeout(75.0):
            async for event in runner.run_async(
                user_id=scoped_user_id,
                session_id=scoped_session_id,
                new_message=user_content,
                run_config=RunConfig(streaming_mode=StreamingMode.NONE),
            ):
                content = getattr(event, "content", None)
                chunks = [
                    part.text
                    for part in (getattr(content, "parts", None) or [])
                    if not getattr(part, "thought", False)
                    and isinstance(getattr(part, "text", None), str)
                ]
                if chunks:
                    draft_response = "".join(chunks)
    if not draft_response.strip():
        raise ValueError("Empty agent response")
    return draft_response, scoped_session_id


async def _resolve_effective_context(
    raw_request: Request,
    fallback_ctx: TrustedTenantContext,
) -> tuple[TrustedTenantContext, ChatIdentity | None]:
    identity = (await resolve_chat_identity(raw_request)
                if raw_request.headers.get("X-Auth-Provider") == "supabase"
                else try_resolve_chat_identity(raw_request))
    if identity is None:
        return fallback_ctx, None
    ctx = TrustedTenantContext(
        tenant_id=identity.tenant_id,
        user_id=identity.actor_id,
        roles=identity.roles,
        permissions=identity.permissions,
        user_access_token=identity.user_access_token or "",
        source="supabase" if identity.auth_provider == "supabase" else "chat-token",
    )
    return ctx, identity


async def _prepare_turn_safe(
    *,
    chat_identity: ChatIdentity | None,
    conversation_id: str | None,
    user_content: types.Content,
    client_message_id: str | None,
    request_id: str,
    tenant_context: TrustedTenantContext,
) -> tuple[PreparedTurn | None, ClassifiedChatError | None]:
    if chat_identity is None:
        return None, None
    user_text_preview = " ".join(
        str(p.text) for p in (user_content.parts or []) if getattr(p, "text", None)
    ).strip()
    try:
        prepared = await chat_persistence_service.prepare_turn(
            identity=chat_identity,
            conversation_id=conversation_id,
            user_content=user_text_preview,
            client_message_id=client_message_id,
            request_id=request_id,
        )
        return prepared, None
    except HTTPException:
        raise
    except Exception as exc:
        classified = classify_chat_error(exc)
        logger.exception(
            "CHAT_PREPARE_TURN_FAILED | requestId=%s | errorCode=%s | exceptionType=%s | tenantId=%s | userId=%s",
            request_id,
            classified.code.value,
            classified.exception_type,
            tenant_context.tenant_id,
            tenant_context.user_id,
        )
        return None, classified


async def _stream_agent_events(
    *,
    runner: Runner,
    tenant_context: TrustedTenantContext,
    session_id: str,
    user_content: types.Content,
    stream_tokens: bool,
    capabilities: ClientCapabilities,
    presentation_preference: Literal["AUTO", "TEXT_ONLY", "UI_ALLOWED"],
    referral_journey_token: str | None = None,
    chat_identity: ChatIdentity | None = None,
    conversation_id: str | None = None,
    client_message_id: str | None = None,
    request_id: str | None = None,
    prepared: PreparedTurn | None = None,
    pre_stream_error: ClassifiedChatError | None = None,
) -> AsyncGenerator[str, None]:
    request_id = request_id or f"req_{uuid4().hex[:12]}"
    started_at = time.perf_counter()
    user_text_preview = " ".join(
        str(p.text) for p in (user_content.parts or []) if getattr(p, "text", None)
    ).strip()

    effective_conversation_id = conversation_id
    if prepared is None and pre_stream_error is None and chat_identity is not None:
        try:
            prepared = await chat_persistence_service.prepare_turn(
                identity=chat_identity,
                conversation_id=conversation_id,
                user_content=user_text_preview,
                client_message_id=client_message_id,
                request_id=request_id,
            )
        except HTTPException:
            raise
        except Exception as exc:
            pre_stream_error = classify_chat_error(exc)
            logger.exception(
                "CHAT_PREPARE_TURN_FAILED | requestId=%s | errorCode=%s | exceptionType=%s | tenantId=%s | userId=%s",
                request_id,
                pre_stream_error.code.value,
                pre_stream_error.exception_type,
                tenant_context.tenant_id,
                tenant_context.user_id,
            )

    if prepared is not None:
        effective_conversation_id = prepared.conversation_id
        session_id = prepared.conversation_id

    scoped_user_id = f"{tenant_context.tenant_id}:{tenant_context.user_id}"
    scoped_session_id = (
        session_id
        if session_id.startswith(f"{tenant_context.tenant_id}:")
        else f"{tenant_context.tenant_id}:{session_id}"
    )

    a2ui_service = get_generative_ui_service()
    a2ui_enabled = presentation_preference != "TEXT_ONLY"
    await _set_a2ui_session_state(
        runner,
        scoped_user_id=scoped_user_id,
        scoped_session_id=scoped_session_id,
        enabled=a2ui_enabled,
        presentation_preference=presentation_preference,
        capabilities=capabilities,
        referral_journey_token=referral_journey_token,
    )

    logger.info(
        "CHAT_REQUEST_RECEIVED | requestId=%s | tenantId=%s | sessionId=%s | userId=%s",
        request_id,
        tenant_context.tenant_id,
        scoped_session_id,
        tenant_context.user_id,
    )

    session_payload: dict[str, Any] = {
        "sessionId": scoped_session_id,
        "userId": tenant_context.user_id,
        "tenantId": tenant_context.tenant_id,
        "requestId": request_id,
    }
    if effective_conversation_id:
        session_payload["conversationId"] = effective_conversation_id
    yield _sse_frame("session", session_payload)

    if pre_stream_error is not None:
        yield _status_frame(request_id, ChatStatus.RECEIVED)
        fallback_msg_id = f"msg_{uuid4().hex[:12]}"
        fallback_blocks = build_fallback_content_blocks(pre_stream_error.user_message)
        yield _sse_frame(
            "error",
            {
                "type": "error",
                "requestId": request_id,
                "code": pre_stream_error.code.value,
                "message": pre_stream_error.user_message,
                "retryable": pre_stream_error.retryable,
            },
        )
        yield _commit_final_response(
            request_id=request_id,
            message_id=fallback_msg_id,
            conversation_id=effective_conversation_id,
            content=pre_stream_error.user_message,
            content_blocks=fallback_blocks if a2ui_enabled else None,
            catalog_id=a2ui_service.catalog_id if a2ui_enabled else None,
            catalog_hash=a2ui_service.catalog_hash if a2ui_enabled else None,
            fallback_used=True,
            error_code=pre_stream_error.code.value,
        )
        done_payload: dict[str, Any] = {
            "type": "done",
            "requestId": request_id,
            "sessionId": scoped_session_id,
            "userId": tenant_context.user_id,
            "tenantId": tenant_context.tenant_id,
            "status": ChatStatus.FAILED.value,
        }
        if effective_conversation_id:
            done_payload["conversationId"] = effective_conversation_id
        yield _sse_frame("done", done_payload)
        return

    if prepared is not None and prepared.already_completed:
        stored_ui = prepared.existing_ui_payload if isinstance(prepared.existing_ui_payload, dict) else {}
        stored_blocks = stored_ui.get("contentBlocks") if isinstance(stored_ui.get("contentBlocks"), list) else None
        stored_catalog_id = stored_ui.get("catalogId") if isinstance(stored_ui.get("catalogId"), str) else None
        stored_catalog_hash = stored_ui.get("catalogHash") if isinstance(stored_ui.get("catalogHash"), str) else None
        if stream_tokens and stored_blocks:
            for index, block in enumerate(stored_blocks):
                yield _sse_frame(
                    "content_block",
                    {
                        "requestId": request_id,
                        "messageId": prepared.assistant_message_id,
                        "index": index,
                        "block": block,
                        "catalogId": stored_catalog_id or a2ui_service.catalog_id,
                        "catalogHash": stored_catalog_hash or a2ui_service.catalog_hash,
                    },
                )
        yield _commit_final_response(
            request_id=request_id,
            message_id=prepared.assistant_message_id,
            conversation_id=effective_conversation_id,
            content=prepared.existing_assistant_content or "Nội dung đã được xử lý trước đó.",
            content_blocks=stored_blocks,
            catalog_id=stored_catalog_id,
            catalog_hash=stored_catalog_hash,
        )
        yield _sse_frame(
            "done",
            {
                "type": "done",
                "requestId": request_id,
                "sessionId": scoped_session_id,
                "conversationId": effective_conversation_id,
                "userId": tenant_context.user_id,
                "tenantId": tenant_context.tenant_id,
                "status": ChatStatus.COMPLETED.value,
            },
        )
        return

    yield _status_frame(request_id, ChatStatus.RECEIVED)
    yield _status_frame(request_id, ChatStatus.PROCESSING)

    run_config = RunConfig(streaming_mode=StreamingMode.NONE)
    last_status = ChatStatus.PROCESSING
    draft_response = ""
    terminal_status = ChatStatus.FAILED

    root_agent_name = getattr(
        getattr(adk_app, "root_agent", None), "name", "root_agent"
    )
    active_root_span: Any = None

    try:
        await _set_a2ui_session_state(
            runner,
            scoped_user_id=scoped_user_id,
            scoped_session_id=scoped_session_id,
            enabled=a2ui_enabled,
            presentation_preference=presentation_preference,
            capabilities=capabilities,
        )
        with trace_request_context(
            trace_name="agent.chat.stream",
            request_id=request_id,
            tenant_id=tenant_context.tenant_id,
            user_id=tenant_context.user_id,
            session_id=scoped_session_id,
            conversation_id=session_id,
            agent_name=root_agent_name,
            input_data={
                "message": user_text_preview,
                "attachmentCount": sum(
                    1
                    for p in (user_content.parts or [])
                    if getattr(p, "inline_data", None) is not None
                ),
            },
        ) as root_span:
            active_root_span = root_span
            invocation = PresentationInvocationContext(
                tenant_id=tenant_context.tenant_id,
                user_id=tenant_context.user_id,
                session_id=scoped_session_id,
                invocation_id=request_id,
                a2ui_enabled=a2ui_enabled,
                capabilities=capabilities,
                preference=presentation_preference,
            )
            async with presentation_invocation_scope(invocation):
                with tenant_context_scope(tenant_context):
                    async with asyncio.timeout(75.0):
                        async for event in runner.run_async(
                            user_id=scoped_user_id,
                            session_id=scoped_session_id,
                            new_message=user_content,
                            run_config=run_config,
                        ):
                            content = getattr(event, "content", None)
                            parts = getattr(content, "parts", None) or []
                            text_chunks: list[str] = []
                            has_tool_activity = False
                            for part in parts:
                                if getattr(part, "thought", False):
                                    continue
                                part_text = getattr(part, "text", None)
                                if isinstance(part_text, str) and part_text:
                                    text_chunks.append(part_text)
                                fn_call = getattr(part, "function_call", None)
                                fn_resp = getattr(part, "function_response", None)
                                if fn_call is not None:
                                    has_tool_activity = True
                                    logger.info(
                                        "AGENT_TOOL_CALL | requestId=%s | author=%s | tool=%s | args=%s",
                                        request_id,
                                        getattr(event, "author", "unknown"),
                                        getattr(fn_call, "name", "unknown"),
                                        json.dumps(
                                            getattr(fn_call, "args", {}) or {},
                                            ensure_ascii=False,
                                            default=str,
                                        )[:500],
                                    )
                                if fn_resp is not None:
                                    has_tool_activity = True
                                    logger.info(
                                        "AGENT_TOOL_RESPONSE | requestId=%s | author=%s | tool=%s | response=%s",
                                        request_id,
                                        getattr(event, "author", "unknown"),
                                        getattr(fn_resp, "name", "unknown"),
                                        json.dumps(
                                            getattr(fn_resp, "response", {}) or {},
                                            ensure_ascii=False,
                                            default=str,
                                        )[:700],
                                    )
                            if has_tool_activity and last_status != ChatStatus.SEARCHING:
                                last_status = ChatStatus.SEARCHING
                                yield _status_frame(request_id, ChatStatus.SEARCHING)
                            if text_chunks:
                                draft_response = "".join(text_chunks)
                                if last_status != ChatStatus.GENERATING:
                                    last_status = ChatStatus.GENERATING
                                    yield _status_frame(request_id, ChatStatus.GENERATING)

                completed_session = await runner.session_service.get_session(
                    app_name=runner.app_name,
                    user_id=scoped_user_id,
                    session_id=scoped_session_id,
                )
                session_state = getattr(completed_session, "state", {}) or {}
                blocks, templates, _ = a2ui_service.compile_govern_and_remember(
                    draft_response,
                    enabled=a2ui_enabled,
                    tenant_id=tenant_context.tenant_id,
                    user_id=tenant_context.user_id,
                    session_id=scoped_session_id,
                    user_message=user_text_preview,
                    routing_targets=session_state.get("routing:last_targets") or (),
                    task_scores=session_state.get("routing:last_task_scores") or {},
                    capabilities=capabilities,
                    text_requested=presentation_preference == "TEXT_ONLY",
                    already_registered=bool(session_state.get("admission:lead_registered", False)),
                )
            markdown_text = (
                "\n\n".join(
                    b["text"]
                    for b in blocks
                    if b.get("type") == "markdown" and b.get("text")
                ).strip()
                or "Nội dung tương tác đã sẵn sàng. Lưu ý các bước xác nhận bên dưới."
            )
            has_a2ui = any(b.get("type") == "a2ui" for b in blocks)
            message_id = prepared.assistant_message_id if prepared is not None else f"msg_{uuid4().hex[:12]}"
            ui_payload = (
                {
                    "schemaVersion": "1.0",
                    "catalogId": a2ui_service.catalog_id,
                    "catalogHash": a2ui_service.catalog_hash,
                    "contentBlocks": blocks,
                    **({"templates": templates} if templates else {}),
                }
                if has_a2ui
                else None
            )
            if prepared is not None:
                await chat_persistence_service.complete_assistant_message(
                    message_id=prepared.assistant_message_id,
                    content=markdown_text,
                    ui_payload=ui_payload,
                )
            if stream_tokens:
                for index, block in enumerate(blocks):
                    yield _sse_frame("content_block", {
                        "requestId": request_id, "messageId": message_id,
                        "index": index, "block": block,
                        "catalogId": a2ui_service.catalog_id,
                        "catalogHash": a2ui_service.catalog_hash,
                    })
            final_frame = _commit_final_response(
                request_id=request_id,
                message_id=message_id,
                conversation_id=effective_conversation_id,
                content=markdown_text,
                content_blocks=blocks if has_a2ui else None,
                templates=templates if (has_a2ui and templates) else None,
                catalog_id=a2ui_service.catalog_id if has_a2ui else None,
                catalog_hash=a2ui_service.catalog_hash if has_a2ui else None,
            )
            terminal_status = ChatStatus.COMPLETED
            total_ms = round((time.perf_counter() - started_at) * 1000)
            set_span_output(
                root_span,
                {"status": terminal_status.value, "response": draft_response},
                total_ms=total_ms,
            )
            logger.info(
                "FINAL_RESPONSE_COMMITTED | requestId=%s | totalMs=%s | status=SUCCEEDED",
                request_id,
                total_ms,
            )
            yield final_frame
    except asyncio.CancelledError:
        if prepared is not None:
            try:
                await chat_persistence_service.cancel_assistant_message(
                    message_id=prepared.assistant_message_id,
                    partial_content=draft_response,
                )
            except Exception:
                logger.warning(
                    "CHAT_CANCEL_PERSIST_FAILED | requestId=%s",
                    request_id,
                    exc_info=True,
                )
        raise
    except Exception as exc:
        terminal_status = ChatStatus.FAILED
        classified = classify_chat_error(exc)
        set_span_error(
            active_root_span,
            exc,
            status_code=classified.http_status,
            extra={
                "error_code": classified.code.value,
                "exception_type": classified.exception_type,
                "fallback_used": True,
            },
        )
        if prepared is not None:
            try:
                await chat_persistence_service.fail_assistant_message(
                    message_id=prepared.assistant_message_id,
                    error_code=classified.code.value,
                    error_message=classified.user_message,
                )
            except Exception:
                logger.warning(
                    "CHAT_FAIL_PERSIST_FAILED | requestId=%s | errorCode=%s",
                    request_id,
                    classified.code.value,
                    exc_info=True,
                )
        total_ms = round((time.perf_counter() - started_at) * 1000)
        logger.exception(
            "CHAT_REQUEST_FAILED | requestId=%s | errorCode=%s | exceptionType=%s | tenantId=%s | sessionId=%s | userId=%s | totalMs=%s | status=FAILED",
            request_id,
            classified.code.value,
            classified.exception_type,
            tenant_context.tenant_id,
            scoped_session_id,
            tenant_context.user_id,
            total_ms,
        )
        fallback_msg_id = (
            prepared.assistant_message_id
            if prepared is not None
            else f"msg_{uuid4().hex[:12]}"
        )
        fallback_blocks = build_fallback_content_blocks(classified.user_message)
        yield _sse_frame(
            "error",
            {
                "type": "error",
                "requestId": request_id,
                "code": classified.code.value,
                "message": classified.user_message,
                "retryable": classified.retryable,
            },
        )
        yield _commit_final_response(
            request_id=request_id,
            message_id=fallback_msg_id,
            conversation_id=effective_conversation_id,
            content=classified.user_message,
            content_blocks=fallback_blocks if a2ui_enabled else None,
            catalog_id=a2ui_service.catalog_id if a2ui_enabled else None,
            catalog_hash=a2ui_service.catalog_hash if a2ui_enabled else None,
            fallback_used=True,
            error_code=classified.code.value,
        )

    done_payload: dict[str, Any] = {
        "type": "done",
        "requestId": request_id,
        "sessionId": scoped_session_id,
        "userId": tenant_context.user_id,
        "tenantId": tenant_context.tenant_id,
        "status": terminal_status.value,
    }
    if effective_conversation_id:
        done_payload["conversationId"] = effective_conversation_id
    yield _sse_frame("done", done_payload)


@router.get("/a2ui/catalog/manifest")
async def get_a2ui_catalog_manifest(
    tenant_context: Annotated[
        TrustedTenantContext, Depends(resolve_direct_agent_context)
    ],
):
    del tenant_context
    return get_generative_ui_service().manifest


@router.get("/a2ui/templates/{template_id}")
async def get_a2ui_template(
    template_id: str,
    raw_request: Request,
    tenant_context: Annotated[
        TrustedTenantContext, Depends(resolve_direct_agent_context)
    ],
    version: str | None = None,
) -> dict[str, Any]:
    """Deterministic, zero-LLM endpoint to recover or refresh a registered A2UI template."""
    effective_ctx, _ = await _resolve_effective_context(raw_request, tenant_context)
    from app.generative_ui.template_registry import template_registry

    tpl = template_registry.get(template_id, version)
    if tpl is None:
        raise HTTPException(status_code=404, detail="A2UI template not found")
    if tpl.auth_policy == "authenticated" and not effective_ctx.user_access_token.strip():
        raise HTTPException(status_code=401, detail="Authentication required for template")
    bundle = template_registry.resolve_bundle(template_id, version=version)
    if bundle is None:
        raise HTTPException(status_code=404, detail="A2UI template not available")
    return bundle.model_dump(by_alias=True)


@router.post("/chat", response_model=A2uiChatResponse, response_model_by_alias=True)
async def chat_non_streaming(
    request: A2uiChatRequest,
    raw_request: Request,
    tenant_context: Annotated[
        TrustedTenantContext, Depends(resolve_direct_agent_context)
    ],
) -> A2uiChatResponse:
    effective_ctx, _ = await _resolve_effective_context(raw_request, tenant_context)
    tenant_context = effective_ctx
    service = get_generative_ui_service()
    enabled = service.is_negotiated(request.capabilities)
    session_id = (request.session_id or "").strip() or str(uuid4())
    request_id = (request.request_id or "").strip() or f"req_{uuid4().hex[:12]}"
    with trace_request_context(
        trace_name="tbot.chat",
        request_id=request_id,
        tenant_id=tenant_context.tenant_id,
        user_id=tenant_context.user_id,
        session_id=session_id,
        conversation_id=request.conversation_id or session_id,
        input_data={"message": request.message, "a2ui_enabled": enabled},
    ) as root_span:
        scoped_user_id, scoped_session_id = _scoped_ids(tenant_context, session_id)
        manifest = service.manifest
        invocation = PresentationInvocationContext(
            tenant_id=tenant_context.tenant_id,
            user_id=tenant_context.user_id,
            session_id=scoped_session_id,
            invocation_id=request_id,
            a2ui_enabled=enabled,
            capabilities=request.capabilities,
            preference=request.presentation_preference,
                referral_journey_token=request.referral_journey_token,
        )
        try:
            async with presentation_invocation_scope(invocation):
                raw, scoped_session_id = await _run_agent_once(
                    runner=get_agent_runner(),
                    tenant_context=tenant_context,
                    session_id=session_id,
                    user_content=_build_user_content(request.message, []),
                    a2ui_enabled=enabled,
                    presentation_preference=request.presentation_preference,
                    capabilities=request.capabilities,
                    referral_journey_token=request.referral_journey_token,
                )
                completed_session = await get_agent_runner().session_service.get_session(
                    app_name=get_agent_runner().app_name,
                    user_id=scoped_user_id,
                    session_id=scoped_session_id,
                )
                session_state = getattr(completed_session, "state", {}) or {}
                blocks, templates, fallback = service.compile_govern_and_remember(
                    raw,
                    enabled=enabled,
                    tenant_id=tenant_context.tenant_id,
                    user_id=tenant_context.user_id,
                    session_id=scoped_session_id,
                    user_message=request.message,
                    routing_targets=session_state.get("routing:last_targets") or (),
                    task_scores=session_state.get("routing:last_task_scores") or {},
                    capabilities=request.capabilities,
                    text_requested=request.presentation_preference == "TEXT_ONLY",
                    already_registered=bool(session_state.get("admission:lead_registered", False)),
                )
            surfaces = [
                message["createSurface"]["surfaceId"]
                for block in blocks
                if block["type"] == "a2ui"
                for message in block["messages"]
                if "createSurface" in message
            ]
            if completed_session:
                await get_agent_runner().session_service.append_event(
                    completed_session,
                    Event(
                        author="presentation_policy",
                        actions=EventActions(
                            state_delta={
                                "a2ui:presentation_mode": "GENERATIVE_UI"
                                if surfaces
                                else "TEXT",
                                "a2ui:surface_ids": surfaces,
                                "a2ui:template_id": None,
                                "a2ui:fallback_used": fallback,
                            }
                        ),
                    ),
                )
            response = A2uiChatResponse(
                messageId=f"msg_{uuid4().hex}",
                conversationId=request.conversation_id or session_id,
                sessionId=scoped_session_id,
                requestId=request_id,
                catalogId=manifest.catalog_id if enabled else None,
                catalogHash=manifest.catalog_hash if enabled else None,
                content=[
                    MarkdownContentBlock.model_validate(block)
                    if block["type"] == "markdown"
                    else A2uiContentBlock.model_validate(block)
                    for block in blocks
                ],
                fallbackUsed=fallback,
                templates=templates or None,
            )
            set_span_output(
                root_span, {"fallback_used": fallback, "block_count": len(blocks)}
            )
            return response
        except HTTPException:
            raise
        except Exception as exc:
            classified = classify_chat_error(exc)
            set_span_error(
                root_span,
                exc,
                status_code=classified.http_status,
                extra={
                    "error_code": classified.code.value,
                    "exception_type": classified.exception_type,
                    "fallback_used": True,
                },
            )
            logger.exception(
                "CHAT_NON_STREAM_FAILED | requestId=%s | errorCode=%s | exceptionType=%s | tenantId=%s | sessionId=%s | userId=%s",
                request_id,
                classified.code.value,
                classified.exception_type,
                tenant_context.tenant_id,
                scoped_session_id,
                tenant_context.user_id,
            )
            return build_fallback_chat_response(
                classified=classified,
                conversation_id=request.conversation_id or session_id,
                session_id=scoped_session_id,
                request_id=request_id,
                catalog_id=manifest.catalog_id if enabled else None,
                catalog_hash=manifest.catalog_hash if enabled else None,
            )


@router.post("/actions", response_model=A2uiChatResponse, response_model_by_alias=True)
async def handle_a2ui_action(
    request: A2uiActionRequest,
    raw_request: Request,
    tenant_context: Annotated[
        TrustedTenantContext, Depends(resolve_direct_agent_context)
    ],
) -> A2uiChatResponse:
    service = get_generative_ui_service()
    if not service.is_negotiated(request.capabilities):
        raise HTTPException(
            status_code=409, detail="A2UI capability was not negotiated"
        )
    effective_ctx, _ = await _resolve_effective_context(raw_request, tenant_context)
    _, scoped_session_id = _scoped_ids(effective_ctx, request.session_id)
    request_id = f"req_{uuid4().hex[:12]}"
    with trace_request_context(
        trace_name="tbot.action",
        request_id=request_id,
        tenant_id=effective_ctx.tenant_id,
        user_id=effective_ctx.user_id,
        session_id=scoped_session_id,
        conversation_id=request.conversation_id or request.session_id,
        input_data={"event_id": request.event_id},
    ) as root_span:
        # Registration is an authenticated DTO command, not a replay of a stored UI.
        # surfaceId/sessionId are transport metadata; Java verifies JWT and tenant.
        from app.generative_ui.action_registry import action_registry
        try:
            definition = action_registry.require([request.action.name])[0]
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        if definition.kind == "UI_LOCAL":
            from app.generative_ui.template_registry import template_registry

            bundle = template_registry.resolve_bundle(
                definition.template_id or "",
                version=definition.template_version,
                prefill=request.action.context.get("prefill")
                if isinstance(request.action.context.get("prefill"), dict)
                else None,
                capabilities=request.capabilities,
            )
            if bundle is None:
                raise HTTPException(status_code=404, detail="Template not available for client")
            manifest = service.manifest
            set_span_output(root_span, {"execution": "ui_local_template_resolve", "llm_calls": 0})
            return A2uiChatResponse(
                messageId=f"msg_{uuid4().hex}",
                conversationId=request.conversation_id or request.session_id,
                sessionId=scoped_session_id,
                requestId=request_id,
                catalogId=manifest.catalog_id,
                catalogHash=manifest.catalog_hash,
                content=[],
                templates={f"{bundle.template_id}@{bundle.version}": bundle.model_dump(by_alias=True)},
                fallbackUsed=False,
            )
        if definition.kind == "BUSINESS_ACTION":
            with tenant_context_scope(effective_ctx):
                try:
                    result = await service.execute_business_action(
                        request.action,
                        event_id=request.event_id,
                    )
                except HTTPException as exc:
                    logger.warning("A2UI_ACTION_REJECTED | requestId=%s | stage=business | status=%s | reason=%s",
                                   request_id, exc.status_code, scrub_sensitive_data(exc.detail))
                    raise
            if result.get("completed"):
                try:
                    scoped_user_id, _ = _scoped_ids(effective_ctx, request.session_id)
                    runner = get_agent_runner()
                    session = await runner.session_service.get_session(
                        app_name=runner.app_name,
                        user_id=scoped_user_id,
                        session_id=scoped_session_id,
                    )
                    if session is not None:
                        await runner.session_service.append_event(
                            session,
                            Event(
                                author="business_action",
                                actions=EventActions(state_delta={"admission:lead_registered": True}),
                            ),
                        )
                except Exception:
                    logger.debug("Could not mark admission:lead_registered in session state", exc_info=True)
            manifest = service.manifest
            set_span_output(root_span, {"execution": "direct_business_action", "surface_required": False})
            return A2uiChatResponse(
                messageId=f"msg_{uuid4().hex}",
                conversationId=request.conversation_id or request.session_id,
                sessionId=scoped_session_id,
                requestId=request_id,
                catalogId=manifest.catalog_id,
                catalogHash=manifest.catalog_hash,
                content=[],
                actionResult=result,
                fallbackUsed=False,
            )
        try:
            record, cached, structured_message = service.authorize_action(
                tenant_id=effective_ctx.tenant_id,
                user_id=effective_ctx.user_id,
                session_id=scoped_session_id,
                event_id=request.event_id,
                action=request.action,
            )
        except (A2uiValidationFailure, ValueError) as exc:
            reason = (exc.errors(include_input=False, include_context=False, include_url=False)
                      if isinstance(exc, ValidationError) else str(exc))
            logger.warning("A2UI_ACTION_REJECTED | requestId=%s | stage=authorize | status=422 | reason=%s",
                           request_id, scrub_sensitive_data(reason))
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        async with record.action_lock:
            cached = record.processed_events.get(request.event_id)
            if cached is not None:
                set_span_output(root_span, {"cache_hit": True})
                return A2uiChatResponse.model_validate(cached)
            if record.interaction:
                return await _dispatch_owned_interaction(request, effective_ctx, scoped_session_id, record)
            from app.generative_ui.action_registry import action_registry
            try:
                action_definition = action_registry.require([request.action.name])[0]
            except ValueError as exc:
                raise HTTPException(status_code=422, detail="Unregistered action") from exc
            if action_definition.kind != "AGENT_EVENT":
                raise HTTPException(status_code=422, detail="Action requires a managed interaction")
            invocation = PresentationInvocationContext(
                tenant_id=effective_ctx.tenant_id,
                user_id=effective_ctx.user_id,
                session_id=scoped_session_id,
                invocation_id=request_id,
                a2ui_enabled=True,
                capabilities=request.capabilities,
            )
            manifest = service.manifest
            try:
                async with presentation_invocation_scope(invocation):
                    raw, _ = await _run_agent_once(
                        runner=get_agent_runner(),
                        tenant_context=effective_ctx,
                        session_id=scoped_session_id,
                        user_content=_build_user_content(structured_message, []),
                        a2ui_enabled=True,
                        capabilities=request.capabilities,
                    )
                    completed_session = await get_agent_runner().session_service.get_session(
                        app_name=get_agent_runner().app_name,
                        user_id=f"{effective_ctx.tenant_id}:{effective_ctx.user_id}",
                        session_id=scoped_session_id,
                    )
                    session_state = getattr(completed_session, "state", {}) or {}
                    blocks, templates, fallback = service.compile_govern_and_remember(
                        raw,
                        enabled=True,
                        tenant_id=effective_ctx.tenant_id,
                        user_id=effective_ctx.user_id,
                        session_id=scoped_session_id,
                        user_message=structured_message,
                        routing_targets=session_state.get("routing:last_targets") or (),
                        task_scores=session_state.get("routing:last_task_scores") or {},
                        capabilities=request.capabilities,
                        already_registered=bool(session_state.get("admission:lead_registered", False)),
                    )
            except HTTPException:
                raise
            except Exception as exc:
                classified = classify_chat_error(exc)
                set_span_error(
                    root_span,
                    exc,
                    status_code=classified.http_status,
                    extra={
                        "error_code": classified.code.value,
                        "exception_type": classified.exception_type,
                        "fallback_used": True,
                    },
                )
                logger.exception(
                    "A2UI_ACTION_FAILED | requestId=%s | errorCode=%s | exceptionType=%s | tenantId=%s | sessionId=%s | userId=%s",
                    request_id,
                    classified.code.value,
                    classified.exception_type,
                    effective_ctx.tenant_id,
                    scoped_session_id,
                    effective_ctx.user_id,
                )
                return build_fallback_chat_response(
                    classified=classified,
                    conversation_id=request.conversation_id or request.session_id,
                    session_id=scoped_session_id,
                    request_id=request_id,
                    catalog_id=manifest.catalog_id,
                    catalog_hash=manifest.catalog_hash,
                )
            response = A2uiChatResponse(
                messageId=f"msg_{uuid4().hex}",
                conversationId=request.conversation_id or request.session_id,
                sessionId=scoped_session_id,
                requestId=request_id,
                catalogId=manifest.catalog_id,
                catalogHash=manifest.catalog_hash,
                content=[
                    MarkdownContentBlock.model_validate(block)
                    if block["type"] == "markdown"
                    else A2uiContentBlock.model_validate(block)
                    for block in blocks
                ],
                fallbackUsed=fallback,
                templates=templates or None,
            )
            service.surfaces.commit(
                record, request.event_id, response.model_dump(by_alias=True)
            )
            set_span_output(
                root_span,
                {"cache_hit": False, "fallback_used": fallback, "block_count": len(blocks)},
            )
            return response


async def _dispatch_owned_interaction(request: A2uiActionRequest, tenant_context: TrustedTenantContext,
                                      session_id: str, record: SurfaceRecord) -> A2uiChatResponse:
    """Serialize each owned interaction through dispatch and idempotency commit."""
    service = get_generative_ui_service()
    started = time.perf_counter()
    async with record.action_lock:
        fingerprint = hashlib.sha256(json.dumps({"name": request.action.name,
            "component": request.action.source_component_id, "value": request.action.context.get("value")},
            sort_keys=True, ensure_ascii=False).encode()).hexdigest()
        cached = record.processed_events.get(request.event_id)
        if cached is not None:
            return A2uiChatResponse.model_validate(cached)
        if record.completed_response is not None and record.completed_fingerprint == fingerprint:
            return A2uiChatResponse.model_validate(record.completed_response)
        invocation = PresentationInvocationContext(
            tenant_id=tenant_context.tenant_id, user_id=tenant_context.user_id,
            session_id=session_id, invocation_id=f"req_{uuid4().hex[:12]}",
            a2ui_enabled=True, capabilities=request.capabilities,
        )
        try:
            async with presentation_invocation_scope(invocation):
                blocks, conversation_message = await service.interactions.dispatch(
                    record, request.action, invocation, tenant_context,
                )
                if conversation_message is not None:
                    raw, _ = await _run_agent_once(
                        runner=get_agent_runner(), tenant_context=tenant_context,
                        session_id=session_id, user_content=_build_user_content(conversation_message, []),
                        a2ui_enabled=True, capabilities=request.capabilities,
                    )
                    blocks, _ = await service.assemble_response(
                        raw, enabled=True, tenant_id=tenant_context.tenant_id,
                        user_id=tenant_context.user_id, session_id=session_id,
                    )
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except ValueError as exc:
            from pydantic import ValidationError
            detail = {"message": "Thông tin không hợp lệ. Kiểm tra các trường bên dưới.",
                      "fieldErrors": {str(error["loc"][0]): error["msg"] for error in exc.errors(include_input=False, include_url=False) if error["loc"]}} if isinstance(exc, ValidationError) else str(exc)
            raise HTTPException(status_code=422, detail=detail) from exc
        except Exception as exc:
            if record.interaction.get("status") == "COMPLETED":
                record.interaction["status"] = "FAILED"
            logger.warning("interaction.action failed id=%s error_type=%s", request.action.name, type(exc).__name__)
            raise HTTPException(status_code=503, detail="Không thể hoàn tất thao tác. Vui lòng thử lại.") from exc
        response = A2uiChatResponse(
            messageId=f"msg_{uuid4().hex}", conversationId=request.conversation_id or request.session_id,
            sessionId=session_id, requestId=invocation.invocation_id,
            catalogId=service.manifest.catalog_id, catalogHash=service.manifest.catalog_hash,
            content=[MarkdownContentBlock.model_validate(block) if block["type"] == "markdown"
                     else A2uiContentBlock.model_validate(block) for block in blocks], fallbackUsed=False,
        )
        service.surfaces.commit(record, request.event_id, response.model_dump(by_alias=True))
        logger.info("interaction.action completed id=%s status=%s latency_ms=%s", request.action.name,
                    record.interaction["status"], round((time.perf_counter() - started) * 1000, 2))
        if record.interaction["status"] in {"COMPLETED", "DISMISSED"}:
            record.completed_response = response.model_dump(by_alias=True)
            record.completed_fingerprint = fingerprint
        narrative = "\n".join(block["text"] for block in blocks if block["type"] == "markdown")
        if narrative and conversation_message is None:
            try:
                runner = get_agent_runner()
                user_id, _ = _scoped_ids(tenant_context, session_id)
                session = await runner.session_service.get_session(app_name=runner.app_name, user_id=user_id, session_id=session_id)
                if session is not None:
                    await runner.session_service.append_event(session, Event(
                        author="interaction_action", content=types.Content(role="model", parts=[types.Part(text=narrative)]),
                        actions=EventActions(state_delta={"interaction:last_status": record.interaction["status"]}),
                    ))
            except Exception:
                logger.warning("interaction.history_update failed; business receipt remains committed")
        return response


@router.get("/interactions")
async def resume_interactions(
    session_id: str,
    tenant_context: Annotated[TrustedTenantContext, Depends(resolve_direct_agent_context)],
) -> dict[str, Any]:
    service = get_generative_ui_service()
    _, scoped = _scoped_ids(tenant_context, session_id)
    return {"interactions": service.surfaces.interaction_snapshot(
        (tenant_context.tenant_id, tenant_context.user_id, scoped), service.catalog_id)}


@router.post("/chat/stream")
async def stream_agent_chat(
    request: AgentChatRequest,
    raw_request: Request,
    tenant_context: Annotated[
        TrustedTenantContext, Depends(resolve_direct_agent_context)
    ],
) -> StreamingResponse:
    """Chat với ADK Agent qua luồng Server-Sent Events (SSE) dùng JSON payload."""
    effective_ctx, chat_identity = await _resolve_effective_context(raw_request, tenant_context)
    session_id = (request.session_id or "").strip() or str(uuid4())
    resolved_attachments = [
        (item.filename, item.mime_type, _resolve_attachment_bytes(item))
        for item in request.attachments
    ]
    user_content = _build_user_content(request.message, resolved_attachments)
    runner = get_agent_runner()
    request_id = f"req_{uuid4().hex[:12]}"
    prepared, pre_stream_error = await _prepare_turn_safe(
        chat_identity=chat_identity,
        conversation_id=request.conversation_id,
        user_content=user_content,
        client_message_id=request.client_message_id,
        request_id=request_id,
        tenant_context=effective_ctx,
    )

    return StreamingResponse(
        _stream_agent_events(
            runner=runner,
            tenant_context=effective_ctx,
            session_id=session_id,
            user_content=user_content,
            stream_tokens=request.stream_tokens,
            capabilities=request.capabilities,
            presentation_preference=request.presentation_preference,
            referral_journey_token=request.referral_journey_token,
            chat_identity=chat_identity,
            conversation_id=request.conversation_id,
            client_message_id=request.client_message_id,
            request_id=request_id,
            prepared=prepared,
            pre_stream_error=pre_stream_error,
        ),
        media_type="text/event-stream",
        headers=_SSE_HEADERS,
    )


@router.post("/chat/upload/stream")
async def stream_agent_chat_with_upload(
    raw_request: Request,
    tenant_context: Annotated[
        TrustedTenantContext, Depends(resolve_direct_agent_context)
    ],
    message: Annotated[str, Form()] = "",
    session_id: Annotated[str | None, Form()] = None,
    conversation_id: Annotated[str | None, Form(alias="conversationId")] = None,
    client_message_id: Annotated[str | None, Form(alias="clientMessageId")] = None,
    stream_tokens: Annotated[bool, Form()] = True,
    capabilities_json: Annotated[str | None, Form(alias="capabilities")] = None,
    presentation_preference: Annotated[
        Literal["AUTO", "TEXT_ONLY", "UI_ALLOWED"], Form(alias="presentationPreference")
    ] = "AUTO",
    files: Annotated[list[UploadFile] | None, File()] = None,
) -> StreamingResponse:
    """Chat với ADK Agent qua SSE kèm upload file trực tiếp (multipart/form-data)."""
    effective_ctx, chat_identity = await _resolve_effective_context(raw_request, tenant_context)
    resolved_session_id = (session_id or "").strip() or str(uuid4())
    resolved_attachments: list[tuple[str, str, bytes]] = []
    for upload in files or []:
        raw_bytes = await upload.read()
        filename = upload.filename or f"upload_{uuid4().hex[:8]}.md"
        mime_type = upload.content_type or "text/markdown"
        resolved_attachments.append((filename, mime_type, raw_bytes))

    user_content = _build_user_content(message, resolved_attachments)
    runner = get_agent_runner()
    try:
        capabilities = (
            ClientCapabilities.model_validate_json(capabilities_json)
            if capabilities_json
            else ClientCapabilities()
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Invalid A2UI capabilities payload",
        ) from exc

    request_id = f"req_{uuid4().hex[:12]}"
    prepared, pre_stream_error = await _prepare_turn_safe(
        chat_identity=chat_identity,
        conversation_id=conversation_id,
        user_content=user_content,
        client_message_id=client_message_id,
        request_id=request_id,
        tenant_context=effective_ctx,
    )

    return StreamingResponse(
        _stream_agent_events(
            runner=runner,
            tenant_context=effective_ctx,
            session_id=resolved_session_id,
            user_content=user_content,
            stream_tokens=stream_tokens,
            capabilities=capabilities,
            presentation_preference=presentation_preference,
            chat_identity=chat_identity,
            conversation_id=conversation_id,
            client_message_id=client_message_id,
            request_id=request_id,
            prepared=prepared,
            pre_stream_error=pre_stream_error,
        ),
        media_type="text/event-stream",
        headers=_SSE_HEADERS,
    )


@router.get("/sessions/{session_id}")
async def get_agent_session(
    session_id: str,
    tenant_context: Annotated[
        TrustedTenantContext, Depends(resolve_direct_agent_context)
    ],
) -> dict[str, Any]:
    """Lấy trạng thái (`state`) và số lượng sự kiện của một phiên chat ADK."""
    runner = get_agent_runner()
    scoped_user_id = f"{tenant_context.tenant_id}:{tenant_context.user_id}"
    scoped_session_id = (
        session_id
        if session_id.startswith(f"{tenant_context.tenant_id}:")
        else f"{tenant_context.tenant_id}:{session_id}"
    )
    session = await runner.session_service.get_session(
        app_name=runner.app_name,
        user_id=scoped_user_id,
        session_id=scoped_session_id,
    )
    if session is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Session '{session_id}' not found.",
        )
    return {
        "sessionId": session.id,
        "userId": tenant_context.user_id,
        "tenantId": tenant_context.tenant_id,
        "appName": session.app_name,
        "state": dict(session.state),
        "eventCount": len(session.events),
    }
