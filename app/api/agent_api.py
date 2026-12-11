"""FastAPI Router for ADK Agent SSE chat streaming and session endpoints."""

from __future__ import annotations

import asyncio
import base64
import json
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
from app.core.observability import scrub_sensitive_data, set_span_output, trace_request_context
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
    ChatStatus.FAILED: "TBot chưa thể trả lời lúc này. Vui lòng thử lại.",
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
    catalog_id: str | None = None,
    catalog_hash: str | None = None,
    message_id: str | None = None,
    conversation_id: str | None = None,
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
    if catalog_id:
        payload["catalogId"] = catalog_id
    if catalog_hash:
        payload["catalogHash"] = catalog_hash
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
    presentation_preference: Literal["AUTO", "TEXT_ONLY", "UI_ALLOWED"] = Field(
        default="AUTO", alias="presentationPreference"
    )

    model_config = {"populate_by_name": True}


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
) -> tuple[str, str]:
    scoped_user_id, scoped_session_id = _scoped_ids(tenant_context, session_id)
    await _set_a2ui_session_state(
        runner,
        scoped_user_id=scoped_user_id,
        scoped_session_id=scoped_session_id,
        enabled=a2ui_enabled,
        presentation_preference=presentation_preference,
        capabilities=capabilities,
    )
    draft_response = ""
    with tenant_context_scope(tenant_context):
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
        source="chat-token",
    )
    return ctx, identity


async def _stream_agent_events(
    *,
    runner: Runner,
    tenant_context: TrustedTenantContext,
    session_id: str,
    user_content: types.Content,
    stream_tokens: bool,
    capabilities: ClientCapabilities,
    presentation_preference: Literal["AUTO", "TEXT_ONLY", "UI_ALLOWED"],
    chat_identity: ChatIdentity | None = None,
    conversation_id: str | None = None,
    client_message_id: str | None = None,
) -> AsyncGenerator[str, None]:
    request_id = f"req_{uuid4().hex[:12]}"
    started_at = time.perf_counter()
    user_text_preview = " ".join(
        str(p.text) for p in (user_content.parts or []) if getattr(p, "text", None)
    ).strip()

    prepared: PreparedTurn | None = None
    effective_conversation_id = conversation_id
    if chat_identity is not None:
        prepared = await chat_persistence_service.prepare_turn(
            identity=chat_identity,
            conversation_id=conversation_id,
            user_content=user_text_preview,
            client_message_id=client_message_id,
            request_id=request_id,
        )
        effective_conversation_id = prepared.conversation_id
        session_id = prepared.conversation_id

    scoped_user_id = f"{tenant_context.tenant_id}:{tenant_context.user_id}"
    scoped_session_id = (
        session_id
        if session_id.startswith(f"{tenant_context.tenant_id}:")
        else f"{tenant_context.tenant_id}:{session_id}"
    )

    a2ui_service = get_generative_ui_service()
    a2ui_enabled = a2ui_service.is_negotiated(capabilities)
    await _set_a2ui_session_state(
        runner,
        scoped_user_id=scoped_user_id,
        scoped_session_id=scoped_session_id,
        enabled=a2ui_enabled,
        presentation_preference=presentation_preference,
        capabilities=capabilities,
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

    try:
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

                blocks, _ = await a2ui_service.assemble_response(
                    draft_response,
                    enabled=a2ui_enabled,
                    tenant_id=tenant_context.tenant_id,
                    user_id=tenant_context.user_id,
                    session_id=scoped_session_id,
                    text_requested=presentation_preference == "TEXT_ONLY",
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
            await chat_persistence_service.cancel_assistant_message(
                message_id=prepared.assistant_message_id,
                partial_content=draft_response,
            )
        raise
    except Exception:
        terminal_status = ChatStatus.FAILED
        if prepared is not None:
            await chat_persistence_service.fail_assistant_message(
                message_id=prepared.assistant_message_id,
                error_code="AI_PROCESSING_FAILED",
                error_message=_STATUS_MESSAGES[ChatStatus.FAILED],
            )
        total_ms = round((time.perf_counter() - started_at) * 1000)
        logger.exception(
            "CHAT_REQUEST_FAILED | requestId=%s | tenantId=%s | sessionId=%s | userId=%s | totalMs=%s | status=FAILED",
            request_id,
            tenant_context.tenant_id,
            scoped_session_id,
            tenant_context.user_id,
            total_ms,
        )
        yield _sse_frame(
            "error",
            {
                "type": "error",
                "requestId": request_id,
                "code": "AI_PROCESSING_FAILED",
                "message": _STATUS_MESSAGES[ChatStatus.FAILED],
            },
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


@router.post("/chat", response_model=A2uiChatResponse, response_model_by_alias=True)
async def chat_non_streaming(
    request: A2uiChatRequest,
    tenant_context: Annotated[
        TrustedTenantContext, Depends(resolve_direct_agent_context)
    ],
) -> A2uiChatResponse:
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
        invocation = PresentationInvocationContext(
            tenant_id=tenant_context.tenant_id,
            user_id=tenant_context.user_id,
            session_id=scoped_session_id,
            invocation_id=request_id,
            a2ui_enabled=enabled,
            capabilities=request.capabilities,
            preference=request.presentation_preference,
        )
        async with presentation_invocation_scope(invocation):
            raw, scoped_session_id = await _run_agent_once(
                runner=get_agent_runner(),
                tenant_context=tenant_context,
                session_id=session_id,
                user_content=_build_user_content(request.message, []),
                a2ui_enabled=enabled,
                presentation_preference=request.presentation_preference,
                capabilities=request.capabilities,
            )
            completed_session = await get_agent_runner().session_service.get_session(
                app_name=get_agent_runner().app_name,
                user_id=scoped_user_id,
                session_id=scoped_session_id,
            )
            blocks, fallback = await service.assemble_response(
                raw,
                enabled=enabled,
                tenant_id=tenant_context.tenant_id,
                user_id=tenant_context.user_id,
                session_id=scoped_session_id,
                text_requested=request.presentation_preference == "TEXT_ONLY",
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
        manifest = service.manifest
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
        )
        set_span_output(
            root_span, {"fallback_used": fallback, "block_count": len(blocks)}
        )
        return response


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
        if definition.kind == "BUSINESS_ACTION":
            with tenant_context_scope(effective_ctx):
                try:
                    result = await service.execute_business_action(request.action)
                except HTTPException as exc:
                    logger.warning("A2UI_ACTION_REJECTED | requestId=%s | stage=business | status=%s | reason=%s",
                                   request_id, exc.status_code, scrub_sensitive_data(exc.detail))
                    raise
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
            invocation = PresentationInvocationContext(
                tenant_id=effective_ctx.tenant_id,
                user_id=effective_ctx.user_id,
                session_id=scoped_session_id,
                invocation_id=request_id,
                a2ui_enabled=True,
                capabilities=request.capabilities,
            )
            async with presentation_invocation_scope(invocation):
                raw, _ = await _run_agent_once(
                    runner=get_agent_runner(),
                    tenant_context=effective_ctx,
                    session_id=scoped_session_id,
                    user_content=_build_user_content(structured_message, []),
                    a2ui_enabled=True,
                    capabilities=request.capabilities,
                )
                blocks, fallback = await service.assemble_response(
                    raw,
                    enabled=True,
                    tenant_id=effective_ctx.tenant_id,
                    user_id=effective_ctx.user_id,
                    session_id=scoped_session_id,
                )
            manifest = service.manifest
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
            )
            service.surfaces.commit(
                record, request.event_id, response.model_dump(by_alias=True)
            )
            set_span_output(
                root_span,
                {"cache_hit": False, "fallback_used": fallback, "block_count": len(blocks)},
            )
            return response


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

    return StreamingResponse(
        _stream_agent_events(
            runner=runner,
            tenant_context=effective_ctx,
            session_id=session_id,
            user_content=user_content,
            stream_tokens=request.stream_tokens,
            capabilities=request.capabilities,
            presentation_preference=request.presentation_preference,
            chat_identity=chat_identity,
            conversation_id=request.conversation_id,
            client_message_id=request.client_message_id,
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
