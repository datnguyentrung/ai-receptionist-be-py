"""Centralized Observability module (Langfuse + OpenTelemetry + OpenInference).

Deep module providing:
- Idempotent, process-wide initialization of Langfuse + GoogleADKInstrumentor
- Batch span export with graceful lifecycle flush/shutdown (never per-request)
- Request-scoped root trace & attribute propagation across async/ADK boundaries
- Reusable `observe_span` context manager & `traced_operation` decorator for custom spans
- Export-stage and input-stage PII/secret/biometric redaction (`mask_otel_spans` & `scrub_sensitive_data`)
- Fail-open resilience: observability errors never break business logic
"""

from __future__ import annotations

import functools
import inspect
import logging
import os
import re
import threading
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any, Literal, TypeVar, cast

from opentelemetry import trace as otel_trace_api
from opentelemetry.trace import Status, StatusCode

from app.core.config import settings

logger = logging.getLogger(__name__)

F = TypeVar("F", bound=Callable[..., Any])
_request_log_context: ContextVar[dict[str, Any]] = ContextVar(
    "request_log_context", default={}
)


def request_log_metadata() -> dict[str, Any]:
    metadata = dict(_request_log_context.get())
    context = otel_trace_api.get_current_span().get_span_context()
    if context.is_valid:
        metadata["trace_id"] = format(context.trace_id, "032x")
    return metadata


_REDACTED = "[REDACTED]"

_SENSITIVE_KEY_TOKENS = (
    "password",
    "passwd",
    "secret",
    "api_key",
    "apikey",
    "access_token",
    "refresh_token",
    "auth_token",
    "bearer",
    "authorization",
    "x-internal-service-token",
    "x-fog-secret",
    "x-user-access-token",
    "private_key",
    "secret_key",
    "public_key",
    "face_embedding",
    "embedding_vector",
    "content_base64",
    "image_bytes",
    "cookie",
    "set-cookie",
    "national_code",
    "cccd",
)

_SECRET_VALUE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?i)\bBearer\s+[A-Za-z0-9\-._~+/]+=*"),
    re.compile(r"\bsk-lf-[A-Za-z0-9\-_]{8,}"),
    re.compile(r"\bpk-lf-[A-Za-z0-9\-_]{8,}"),
    re.compile(r"\bAIza[0-9A-Za-z\-_]{20,}"),
    re.compile(r"\beyJ[A-Za-z0-9\-_]+\.[A-Za-z0-9\-_]+\.[A-Za-z0-9\-_]+"),
)


def _is_sensitive_key(key: str) -> bool:
    normalized = key.strip().lower().replace("_", "-")
    # Check both underscore and hyphen variants
    raw_lower = key.strip().lower()
    for token in _SENSITIVE_KEY_TOKENS:
        if token in raw_lower or token.replace("_", "-") in normalized:
            return True
    return False


def _scrub_string(value: str) -> str:
    result = value
    for pattern in _SECRET_VALUE_PATTERNS:
        result = pattern.sub(_REDACTED, result)
    max_chars = max(128, int(getattr(settings, "OTEL_PAYLOAD_MAX_CHARS", 4000)))
    if len(result) > max_chars:
        return f"{result[:max_chars]}...(+{len(result) - max_chars} chars)"
    return result


def scrub_sensitive_data(data: Any, *, _depth: int = 0) -> Any:
    """Recursively redact secrets, tokens, passwords, and biometric vectors."""
    max_depth = max(2, int(getattr(settings, "OTEL_PAYLOAD_MAX_DEPTH", 8)))
    max_items = max(5, int(getattr(settings, "OTEL_PAYLOAD_MAX_ITEMS", 50)))
    if _depth > max_depth:
        return "[TRUNCATED]"
    if data is None or isinstance(data, (bool, int, float)):
        return data
    if isinstance(data, bytes):
        return f"[REDACTED_BYTES(len={len(data)})]"
    if isinstance(data, str):
        return _scrub_string(data)
    if isinstance(data, Mapping):
        cleaned: dict[str, Any] = {}
        for k, v in data.items():
            key_str = str(k)
            if _is_sensitive_key(key_str):
                cleaned[key_str] = _REDACTED
            else:
                cleaned[key_str] = scrub_sensitive_data(v, _depth=_depth + 1)
        return cleaned
    if isinstance(data, (list, tuple)):
        # Redact high-dimensional numeric vectors (e.g. 512-d face embeddings)
        if len(data) >= 64 and all(isinstance(x, (int, float)) for x in data[:16]):
            return f"[REDACTED_VECTOR(len={len(data)})]"
        items = [scrub_sensitive_data(item, _depth=_depth + 1) for item in data[:max_items]]
        if len(data) > max_items:
            items.append(f"...(+{len(data) - max_items} items)")
        return items if isinstance(data, list) else tuple(items)
    return _scrub_string(str(data))


def _mask_otel_spans(*, params: Any) -> Any:
    """Export-stage OTel span scrubber for both automatic ADK and custom spans."""
    try:
        from langfuse.types import MaskOtelSpansResult, OtelSpanPatch
    except Exception:
        return None

    patches: dict[Any, Any] = {}
    for identifier, span in params.spans.items():
        delete_attrs: list[str] = []
        set_attrs: dict[str, Any] = {}

        for attr_key, attr_val in span.attributes.items():
            if _is_sensitive_key(attr_key):
                delete_attrs.append(attr_key)
                continue

            if isinstance(attr_val, str):
                scrubbed = _scrub_string(attr_val)
                if scrubbed != attr_val:
                    set_attrs[attr_key] = scrubbed
            elif isinstance(attr_val, (list, tuple)):
                if len(attr_val) >= 64 and all(
                    isinstance(x, (int, float)) for x in attr_val[:16]
                ):
                    delete_attrs.append(attr_key)
                    set_attrs[f"{attr_key}.redacted"] = True
                elif attr_val and isinstance(attr_val[0], str):
                    scrubbed_seq = [_scrub_string(str(x)) for x in attr_val]
                    if list(attr_val) != scrubbed_seq:
                        set_attrs[attr_key] = scrubbed_seq

        if delete_attrs or set_attrs:
            patches[identifier] = OtelSpanPatch(
                delete_attributes=tuple(delete_attrs),
                set_attributes=set_attrs,
            )

    return MaskOtelSpansResult(span_patches=patches)


def _mask_langfuse_data(*, data: Any, **_: Any) -> Any:
    return scrub_sensitive_data(data)


@dataclass
class ObservabilityState:
    initialized: bool = False
    enabled: bool = False
    adk_instrumented: bool = False
    langfuse_client: Any = None
    tracer_provider: Any = None
    environment: str = "development"
    sample_rate: float = 1.0
    error: str | None = None


_state = ObservabilityState()
_init_lock = threading.Lock()


def _is_observability_enabled() -> bool:
    if not settings.OBSERVABILITY_ENABLED:
        return False
    env_flag = os.getenv("LANGFUSE_TRACING_ENABLED", "true").strip().lower()
    if env_flag in {"0", "false", "no", "off"}:
        return False
    obs_flag = os.getenv("OBSERVABILITY_ENABLED", "").strip().lower()
    if obs_flag in {"0", "false", "no", "off"}:
        return False
    return True


def _resolve_environment() -> str:
    return (
        settings.OBSERVABILITY_ENVIRONMENT.strip()
        or os.getenv("LANGFUSE_TRACING_ENVIRONMENT", "").strip()
        or os.getenv("ENVIRONMENT", "").strip()
        or "development"
    )


def _resolve_sample_rate() -> float:
    raw = os.getenv("LANGFUSE_SAMPLE_RATE")
    rate = float(raw) if raw is not None else settings.OBSERVABILITY_SAMPLE_RATE
    return min(1.0, max(0.0, rate))


def initialize_observability(*, force_reinit: bool = False) -> ObservabilityState:
    """Initialize Langfuse + OpenTelemetry + GoogleADKInstrumentor once per process."""
    global _state
    with _init_lock:
        if _state.initialized and not force_reinit:
            return _state

        enabled = _is_observability_enabled()
        environment = _resolve_environment()
        sample_rate = _resolve_sample_rate()

        if not enabled:
            _state = ObservabilityState(
                initialized=True,
                enabled=False,
                adk_instrumented=False,
                environment=environment,
                sample_rate=sample_rate,
            )
            logger.info("Observability disabled via configuration")
            return _state

        public_key = (
            settings.LANGFUSE_PUBLIC_KEY.strip()
            or os.getenv("LANGFUSE_PUBLIC_KEY", "").strip()
        )
        secret_key = (
            settings.LANGFUSE_SECRET_KEY.strip()
            or os.getenv("LANGFUSE_SECRET_KEY", "").strip()
        )
        base_url = (
            settings.LANGFUSE_BASE_URL.strip()
            or settings.LANGFUSE_HOST.strip()
            or os.getenv("LANGFUSE_BASE_URL", "").strip()
            or os.getenv("LANGFUSE_HOST", "").strip()
            or None
        )

        if not public_key or not secret_key:
            _state = ObservabilityState(
                initialized=True,
                enabled=False,
                adk_instrumented=False,
                environment=environment,
                sample_rate=sample_rate,
                error="Missing LANGFUSE_PUBLIC_KEY or LANGFUSE_SECRET_KEY",
            )
            logger.warning(
                "Observability disabled: LANGFUSE_PUBLIC_KEY or LANGFUSE_SECRET_KEY not configured"
            )
            return _state

        try:
            from langfuse import Langfuse
            from openinference.instrumentation.google_adk import GoogleADKInstrumentor

            client = Langfuse(
                public_key=public_key,
                secret_key=secret_key,
                base_url=base_url,
                environment=environment,
                sample_rate=sample_rate,
                flush_at=settings.OBSERVABILITY_FLUSH_AT,
                flush_interval=settings.OBSERVABILITY_FLUSH_INTERVAL,
                tracing_enabled=True,
                mask=_mask_langfuse_data,
                mask_otel_spans=_mask_otel_spans,
            )

            tracer_provider = (
                getattr(getattr(client, "_resources", None), "tracer_provider", None)
                or otel_trace_api.get_tracer_provider()
            )

            instrumentor = GoogleADKInstrumentor()
            if not instrumentor.is_instrumented_by_opentelemetry:
                instrumentor.instrument(tracer_provider=tracer_provider)

            _state = ObservabilityState(
                initialized=True,
                enabled=True,
                adk_instrumented=bool(instrumentor.is_instrumented_by_opentelemetry),
                langfuse_client=client,
                tracer_provider=tracer_provider,
                environment=environment,
                sample_rate=sample_rate,
            )
            logger.info(
                "Observability initialized | environment=%s | sample_rate=%s | adk_instrumented=%s",
                environment,
                sample_rate,
                _state.adk_instrumented,
            )
        except Exception as exc:
            _state = ObservabilityState(
                initialized=True,
                enabled=False,
                adk_instrumented=False,
                environment=environment,
                sample_rate=sample_rate,
                error=f"{type(exc).__name__}: {exc}",
            )
            logger.warning(
                "Observability initialization failed; continuing in no-op mode: %s",
                exc,
            )

        return _state


def get_observability_state() -> ObservabilityState:
    return _state


def shutdown_observability(timeout_seconds: float | None = None) -> None:
    """Flush and shutdown Langfuse/OTel gracefully at process shutdown."""
    del (
        timeout_seconds
    )  # LangfuseResourceManager.shutdown() handles flush + worker join
    with _init_lock:
        client = _state.langfuse_client
        if client is None:
            return
        try:
            client.shutdown()
            logger.info("Observability flushed and shut down cleanly")
        except Exception as exc:
            logger.warning("Observability shutdown encountered an error: %s", exc)


def _get_tracer() -> otel_trace_api.Tracer | None:
    if not _state.enabled:
        return None
    if _state.tracer_provider is not None:
        return _state.tracer_provider.get_tracer("ai_receptionist.observability")
    return otel_trace_api.get_tracer("ai_receptionist.observability")


def _set_safe_attributes(span: Any, attributes: Mapping[str, Any] | None) -> None:
    if not attributes or span is None:
        return
    for key, value in attributes.items():
        if value is None:
            continue
        if _is_sensitive_key(key):
            span.set_attribute(key, _REDACTED)
            continue
        if isinstance(value, (bool, int, float)):
            span.set_attribute(key, value)
        elif isinstance(value, str):
            span.set_attribute(key, _scrub_string(value))
        elif isinstance(value, (list, tuple)) and all(
            isinstance(x, (str, bool, int, float)) for x in value
        ):
            if len(value) >= 64 and all(
                isinstance(x, (int, float)) for x in value[:16]
            ):
                span.set_attribute(key, f"[REDACTED_VECTOR(len={len(value)})]")
            else:
                span.set_attribute(
                    key,
                    [_scrub_string(x) if isinstance(x, str) else x for x in value],
                )
        else:
            span.set_attribute(key, str(scrub_sensitive_data(value))[:1000])


@contextmanager
def _trace_request_context_impl(
    *,
    trace_name: str,
    request_id: str,
    tenant_id: str,
    user_id: str,
    session_id: str,
    conversation_id: str | None = None,
    agent_name: str | None = None,
    metadata: Mapping[str, Any] | None = None,
    input_data: Any = None,
) -> Iterator[Any]:
    """Create a root trace span and propagate Langfuse/OTel attributes across async tasks."""
    if not _state.initialized:
        initialize_observability()

    if not _state.enabled or _state.langfuse_client is None:
        yield None
        return

    client = _state.langfuse_client
    resolved_conv_id = conversation_id or session_id
    merged_metadata: dict[str, Any] = {
        "request_id": request_id,
        "tenant_id": tenant_id,
        "conversation_id": resolved_conv_id,
        "environment": _state.environment,
    }
    if agent_name:
        merged_metadata["agent_name"] = agent_name
    if metadata:
        merged_metadata.update(
            {
                k: v
                for k, v in scrub_sensitive_data(dict(metadata)).items()
                if v is not None
            }
        )

    # Langfuse propagate_attributes expects string metadata values
    str_metadata = {k: str(v) for k, v in merged_metadata.items() if v is not None}

    try:
        from langfuse import propagate_attributes

        root_cm = client.start_as_current_observation(
            as_type="span",
            name=trace_name,
            input=scrub_sensitive_data(input_data) if input_data is not None else None,
            metadata=merged_metadata,
        )
        root_span = root_cm.__enter__()
        prop_cm = propagate_attributes(
            user_id=user_id,
            session_id=session_id,
            trace_name=trace_name,
            environment=_state.environment,
            metadata=str_metadata,
        )
        prop_cm.__enter__()
    except Exception as exc:
        logger.debug("trace_request_context setup failed (non-fatal): %s", exc)
        if "root_cm" in locals() and root_cm is not None:
            try:
                root_cm.__exit__(None, None, None)
            except Exception:
                pass
        root_cm = None
        prop_cm = None
        root_span = None

    if root_cm is None:
        yield None
        return

    exc_info: tuple[Any, Any, Any] = (None, None, None)
    try:
        yield root_span
    except BaseException as exc:
        exc_info = (type(exc), exc, exc.__traceback__)
        try:
            if root_span is not None:
                root_span.update(level="ERROR", status_message=str(exc)[:500])
        except Exception:
            pass
        raise
    finally:
        if prop_cm is not None:
            try:
                prop_cm.__exit__(*exc_info)
            except Exception:
                pass
        try:
            root_cm.__exit__(*exc_info)
        except Exception:
            pass


@contextmanager
def trace_request_context(**kwargs: Any) -> Iterator[Any]:
    """Propagate request correlation even when tracing/export is disabled."""
    token = _request_log_context.set(
        {
            key: kwargs[key]
            for key in ("request_id", "tenant_id", "user_id", "session_id")
            if key in kwargs
        }
    )
    try:
        with _trace_request_context_impl(**kwargs) as span:
            yield span
    finally:
        _request_log_context.reset(token)


@contextmanager
def observe_span(
    name: str,
    *,
    as_type: Literal[
        "span", "tool", "agent", "retriever", "generation", "chain"
    ] = "span",
    attributes: Mapping[str, Any] | None = None,
    input_data: Any = None,
) -> Iterator[Any]:
    """Create a child OpenTelemetry/Langfuse span for custom non-ADK operations."""
    if not _state.enabled:
        yield None
        return

    client = _state.langfuse_client
    if client is not None and as_type in {
        "span",
        "tool",
        "agent",
        "retriever",
        "chain",
    }:
        cm = None
        span = None
        try:
            cm = client.start_as_current_observation(
                as_type=cast(Any, as_type),
                name=name,
                input=scrub_sensitive_data(input_data)
                if input_data is not None
                else None,
                metadata=scrub_sensitive_data(dict(attributes)) if attributes else None,
            )
            span = cm.__enter__()
        except Exception as exc:
            logger.debug("observe_span langfuse setup failed (non-fatal): %s", exc)
            cm = None
            span = None

        if cm is not None:
            exc_info: tuple[Any, Any, Any] = (None, None, None)
            try:
                yield span
            except BaseException as exc:
                exc_info = (type(exc), exc, exc.__traceback__)
                try:
                    if span is not None:
                        span.update(level="ERROR", status_message=str(exc)[:500])
                except Exception:
                    pass
                raise
            finally:
                try:
                    cm.__exit__(*exc_info)
                except Exception as exit_exc:
                    logger.debug(
                        "observe_span langfuse exit failed (non-fatal): %s", exit_exc
                    )
            return

    tracer = _get_tracer()
    if tracer is None:
        yield None
        return

    with tracer.start_as_current_span(name) as otel_span:
        _set_safe_attributes(otel_span, attributes)
        try:
            yield otel_span
        except Exception as exc:
            otel_span.record_exception(exc)
            otel_span.set_status(Status(StatusCode.ERROR, str(exc)[:500]))
            raise


def set_span_output(span: Any, output_data: Any = None, **attributes: Any) -> None:
    """Safely attach scrubbed output or metadata to a span returned by `observe_span`."""
    if span is None:
        return
    try:
        if hasattr(span, "update"):
            kwargs: dict[str, Any] = {}
            if output_data is not None:
                kwargs["output"] = scrub_sensitive_data(output_data)
            if attributes:
                kwargs["metadata"] = scrub_sensitive_data(attributes)
            if kwargs:
                span.update(**kwargs)
        elif hasattr(span, "set_attribute"):
            if output_data is not None:
                _set_safe_attributes(span, {"output": output_data})
            _set_safe_attributes(span, attributes)
    except Exception:
        pass


def set_span_error(
    span: Any,
    exc: BaseException,
    *,
    status_code: int | None = None,
    extra: Mapping[str, Any] | None = None,
) -> None:
    """Record sanitized error details on the given span without raising."""
    if span is None:
        return
    payload: dict[str, Any] = {
        "error_type": type(exc).__name__,
        "error": _scrub_string(str(exc)),
    }
    if status_code is not None:
        payload["status_code"] = status_code
    if extra:
        payload.update(dict(extra))
    try:
        if hasattr(span, "update"):
            span.update(
                level="ERROR",
                status_message=_scrub_string(str(exc))[:500],
                output=scrub_sensitive_data(payload),
            )
            return
        set_span_output(span, payload)
    except Exception:
        pass


def traced_operation(
    name: str | None = None,
    *,
    as_type: Literal[
        "span", "tool", "agent", "retriever", "generation", "chain"
    ] = "span",
) -> Callable[[F], F]:
    """Decorator for sync/async functions outside ADK automatic instrumentation."""

    def decorator(func: F) -> F:
        span_name = name or f"{func.__module__}.{func.__qualname__}"

        if inspect.iscoroutinefunction(func):

            @functools.wraps(func)
            async def async_wrapper(*args: Any, **kwargs: Any) -> Any:
                with observe_span(span_name, as_type=as_type) as span:
                    result = await func(*args, **kwargs)
                    set_span_output(span, {"status": "ok"})
                    return result

            return cast(F, async_wrapper)

        @functools.wraps(func)
        def sync_wrapper(*args: Any, **kwargs: Any) -> Any:
            with observe_span(span_name, as_type=as_type) as span:
                result = func(*args, **kwargs)
                set_span_output(span, {"status": "ok"})
                return result

        return cast(F, sync_wrapper)

    return decorator


__all__ = [
    "ObservabilityState",
    "get_observability_state",
    "initialize_observability",
    "observe_span",
    "scrub_sensitive_data",
    "set_span_error",
    "set_span_output",
    "shutdown_observability",
    "trace_request_context",
    "traced_operation",
]
