"""Centralized error classification and graceful fallback builder for TBot chat."""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from dataclasses import dataclass
from enum import StrEnum
from typing import Any
from uuid import uuid4

from app.generative_ui.models import A2uiChatResponse, MarkdownContentBlock


class ChatErrorCode(StrEnum):
    """Canonical error categories for TBot chat pipeline."""

    MODEL_OVERLOADED = "MODEL_OVERLOADED"
    RATE_LIMITED = "RATE_LIMITED"
    REQUEST_TIMEOUT = "REQUEST_TIMEOUT"
    CONNECTION_LOST = "CONNECTION_LOST"
    PROCESSING_FAILED = "PROCESSING_FAILED"
    UNKNOWN_ERROR = "UNKNOWN_ERROR"


CHAT_FALLBACK_MESSAGES: dict[ChatErrorCode, str] = {
    ChatErrorCode.MODEL_OVERLOADED: (
        "TBot đang hơi bận một chút. Bạn vui lòng thử lại sau ít phút nhé!"
    ),
    ChatErrorCode.RATE_LIMITED: (
        "Hiện tại TBot đang tiếp nhận khá nhiều yêu cầu. Bạn vui lòng thử lại sau ít phút nhé!"
    ),
    ChatErrorCode.REQUEST_TIMEOUT: (
        "TBot chưa kịp xử lý yêu cầu của bạn. Bạn có thể thử lại nhé!"
    ),
    ChatErrorCode.CONNECTION_LOST: (
        "TBot đang gặp một chút gián đoạn kết nối. Bạn vui lòng thử lại sau nhé!"
    ),
    ChatErrorCode.PROCESSING_FAILED: (
        "TBot chưa thể xử lý yêu cầu của bạn lúc này. Bạn vui lòng thử lại sau nhé!"
    ),
    ChatErrorCode.UNKNOWN_ERROR: (
        "TBot đang gặp một chút trục trặc. Bạn vui lòng thử lại sau nhé!"
    ),
}


@dataclass(frozen=True)
class ClassifiedChatError:
    """Structured classification of a technical chat error."""

    code: ChatErrorCode
    user_message: str
    http_status: int | None = None
    exception_type: str = ""
    retryable: bool = True


def _iter_exception_chain(exc: BaseException) -> Iterator[BaseException]:
    """Yield an exception and all nested causes/contexts/retry/group exceptions."""
    stack: list[BaseException] = [exc]
    seen: set[int] = set()
    while stack:
        current = stack.pop(0)
        obj_id = id(current)
        if obj_id in seen:
            continue
        seen.add(obj_id)
        yield current

        # Unwrap tenacity.RetryError (last_attempt.exception()) without importing tenacity directly
        last_attempt = getattr(current, "last_attempt", None)
        if last_attempt is not None and hasattr(last_attempt, "exception"):
            try:
                inner = last_attempt.exception()
                if isinstance(inner, BaseException):
                    stack.append(inner)
            except Exception:
                pass

        # Unwrap ExceptionGroup / BaseExceptionGroup
        nested_exceptions = getattr(current, "exceptions", None)
        if isinstance(nested_exceptions, (list, tuple)):
            for item in nested_exceptions:
                if isinstance(item, BaseException):
                    stack.append(item)

        if current.__cause__ is not None:
            stack.append(current.__cause__)
        if current.__context__ is not None:
            stack.append(current.__context__)


def _extract_status_code(exc: BaseException) -> int | None:
    for attr in ("status_code", "code"):
        val = getattr(exc, attr, None)
        if isinstance(val, int) and 100 <= val <= 599:
            return val
    response = getattr(exc, "response", None)
    if response is not None:
        val = getattr(response, "status_code", None)
        if isinstance(val, int) and 100 <= val <= 599:
            return val
    return None


def classify_chat_error(exc: BaseException) -> ClassifiedChatError:
    """Map any technical exception in the chat pipeline to a friendly TBot category."""
    root_type = type(exc).__name__
    first_status: int | None = None

    for err in _iter_exception_chain(exc):
        status_code = _extract_status_code(err)
        if first_status is None and status_code is not None:
            first_status = status_code

        if status_code == 503:
            return ClassifiedChatError(
                code=ChatErrorCode.MODEL_OVERLOADED,
                user_message=CHAT_FALLBACK_MESSAGES[ChatErrorCode.MODEL_OVERLOADED],
                http_status=503,
                exception_type=type(err).__name__,
            )
        if status_code == 429:
            return ClassifiedChatError(
                code=ChatErrorCode.RATE_LIMITED,
                user_message=CHAT_FALLBACK_MESSAGES[ChatErrorCode.RATE_LIMITED],
                http_status=429,
                exception_type=type(err).__name__,
            )
        if status_code in (408, 504):
            return ClassifiedChatError(
                code=ChatErrorCode.REQUEST_TIMEOUT,
                user_message=CHAT_FALLBACK_MESSAGES[ChatErrorCode.REQUEST_TIMEOUT],
                http_status=status_code,
                exception_type=type(err).__name__,
            )
        if status_code == 502:
            return ClassifiedChatError(
                code=ChatErrorCode.CONNECTION_LOST,
                user_message=CHAT_FALLBACK_MESSAGES[ChatErrorCode.CONNECTION_LOST],
                http_status=502,
                exception_type=type(err).__name__,
            )

    for err in _iter_exception_chain(exc):
        err_type = type(err).__name__
        err_module = type(err).__module__ or ""
        msg = str(err).lower()

        if isinstance(err, (TimeoutError, asyncio.TimeoutError)) or "timeout" in err_type.lower():
            return ClassifiedChatError(
                code=ChatErrorCode.REQUEST_TIMEOUT,
                user_message=CHAT_FALLBACK_MESSAGES[ChatErrorCode.REQUEST_TIMEOUT],
                http_status=first_status,
                exception_type=err_type,
            )

        if (
            isinstance(err, (ConnectionError, BrokenPipeError, ConnectionResetError))
            or err_type in {"ConnectError", "NetworkError", "RemoteProtocolError", "ReadError", "WriteError"}
            or "connection" in msg
            or "network" in msg
            or "disconnected" in msg
            or "unreachable" in msg
        ):
            return ClassifiedChatError(
                code=ChatErrorCode.CONNECTION_LOST,
                user_message=CHAT_FALLBACK_MESSAGES[ChatErrorCode.CONNECTION_LOST],
                http_status=first_status,
                exception_type=err_type,
            )

        if "503" in msg or "unavailable" in msg or "high demand" in msg or "overloaded" in msg:
            return ClassifiedChatError(
                code=ChatErrorCode.MODEL_OVERLOADED,
                user_message=CHAT_FALLBACK_MESSAGES[ChatErrorCode.MODEL_OVERLOADED],
                http_status=first_status or 503,
                exception_type=err_type,
            )

        if "429" in msg or "resource_exhausted" in msg or "rate limit" in msg or "quota" in msg:
            return ClassifiedChatError(
                code=ChatErrorCode.RATE_LIMITED,
                user_message=CHAT_FALLBACK_MESSAGES[ChatErrorCode.RATE_LIMITED],
                http_status=first_status or 429,
                exception_type=err_type,
            )

        if "deadline_exceeded" in msg or "timed out" in msg or "timeout" in msg:
            return ClassifiedChatError(
                code=ChatErrorCode.REQUEST_TIMEOUT,
                user_message=CHAT_FALLBACK_MESSAGES[ChatErrorCode.REQUEST_TIMEOUT],
                http_status=first_status,
                exception_type=err_type,
            )

        if (
            first_status == 500
            or "sqlalchemy" in err_module
            or "asyncpg" in err_module
            or "google.genai" in err_module
            or "google.adk" in err_module
            or isinstance(err, (ValueError, RuntimeError, LookupError, TypeError, KeyError, AttributeError))
        ):
            return ClassifiedChatError(
                code=ChatErrorCode.PROCESSING_FAILED,
                user_message=CHAT_FALLBACK_MESSAGES[ChatErrorCode.PROCESSING_FAILED],
                http_status=first_status,
                exception_type=err_type,
            )

    return ClassifiedChatError(
        code=ChatErrorCode.UNKNOWN_ERROR,
        user_message=CHAT_FALLBACK_MESSAGES[ChatErrorCode.UNKNOWN_ERROR],
        http_status=first_status,
        exception_type=root_type,
    )


def build_fallback_content_blocks(message: str) -> list[dict[str, Any]]:
    """Build a Text/A2UI-compatible markdown content block for fallback responses."""
    return [{"type": "markdown", "text": message}]


def build_fallback_chat_response(
    *,
    classified: ClassifiedChatError,
    conversation_id: str,
    session_id: str,
    request_id: str,
    catalog_id: str | None = None,
    catalog_hash: str | None = None,
    message_id: str | None = None,
) -> A2uiChatResponse:
    """Build a standardized A2uiChatResponse containing the friendly fallback text."""
    return A2uiChatResponse(
        messageId=message_id or f"msg_{uuid4().hex}",
        conversationId=conversation_id,
        sessionId=session_id,
        requestId=request_id,
        catalogId=catalog_id,
        catalogHash=catalog_hash,
        content=[MarkdownContentBlock(text=classified.user_message)],
        fallbackUsed=True,
    )
