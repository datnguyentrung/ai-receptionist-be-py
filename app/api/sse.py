"""SSE framing helpers for agent chat streaming."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from app.core.chat_error_handler import CHAT_FALLBACK_MESSAGES, ChatErrorCode
from app.enums.chat_enum import ChatStatus

# Bảng ánh xạ trạng thái xử lý nội bộ sang thông điệp tiếng Việt hiển thị trên typing indicator của UI.
STATUS_MESSAGES: dict[ChatStatus, str] = {
    ChatStatus.RECEIVED: "TBot đang xử lý...",
    ChatStatus.PROCESSING: "TBot đang suy nghĩ...",
    ChatStatus.SEARCHING: "TBot đang tìm thông tin...",
    ChatStatus.GENERATING: "TBot đang soạn câu trả lời...",
    ChatStatus.COMPLETED: "",
    ChatStatus.FAILED: CHAT_FALLBACK_MESSAGES[ChatErrorCode.PROCESSING_FAILED],
}


def sse_frame(event: str, data: dict[str, Any]) -> str:
    """Format a single Server-Sent Event frame."""
    # Chuẩn wire format SSE: mỗi frame gồm `event:`, `data:` (JSON) và kết thúc bắt buộc bằng `\n\n`.
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


def status_frame(request_id: str, chat_status: ChatStatus) -> str:
    """Build an SSE `status` event frame."""
    # Event trung gian cập nhật tiến độ realtime (RECEIVED -> PROCESSING -> SEARCHING -> GENERATING) cho UI.
    return sse_frame(
        "status",
        {
            "type": "status",
            "requestId": request_id,
            "status": chat_status.value,
            "message": STATUS_MESSAGES[chat_status],
        },
    )


def commit_final_response(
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
    # Nguyên tắc Single Atomic Commit Point: chỉ phát event `final` 1 lần duy nhất khi câu trả lời
    # (Markdown + A2UI contentBlocks + templates) đã hoàn chỉnh và qua kiểm duyệt, tránh lộ JSON dở dang lên UI.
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
    return sse_frame("final", payload)
