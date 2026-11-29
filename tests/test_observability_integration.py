"""Comprehensive tests for Langfuse + OpenTelemetry + OpenInference observability."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator
from typing import Any

import httpx
from google.adk.agents import Agent
from google.adk.apps.app import App
from google.adk.models.base_llm import BaseLlm
from google.adk.models.llm_request import LlmRequest
from google.adk.models.llm_response import LlmResponse
from google.adk.runners import Runner
from google.adk.sessions import InMemorySessionService
from google.adk.tools.agent_tool import AgentTool
from google.genai import types
from langfuse.types import MaskOtelSpansParams, OtelSpanData, OtelSpanIdentifier
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from app.agent.execution.deterministic_tool_executor import DeterministicToolExecutor
from app.clients.java_catalog_client import JavaCatalogClient
from app.core.observability import (
    _mask_otel_spans,
    get_observability_state,
    initialize_observability,
    observe_span,
    scrub_sensitive_data,
    set_span_output,
    trace_request_context,
    traced_operation,
)


class _ScriptedLlm(BaseLlm):
    """Deterministic fake LLM for testing ADK automatic instrumentation without network."""

    model: str = "gemini-2.5-flash-test"
    responses: list[LlmResponse] = []

    def __init__(self, responses: list[LlmResponse]) -> None:
        super().__init__(model="gemini-2.5-flash-test")
        self._queue = list(responses)

    async def generate_content_async(
        self, llm_request: LlmRequest, stream: bool = False
    ) -> AsyncGenerator[LlmResponse, None]:
        del llm_request, stream
        if not self._queue:
            yield LlmResponse(
                content=types.Content(role="model", parts=[types.Part(text="done")]),
                usage_metadata=types.GenerateContentResponseUsageMetadata(
                    prompt_token_count=10,
                    candidates_token_count=5,
                    total_token_count=15,
                ),
            )
            return
        yield self._queue.pop(0)


def test_initialize_observability_is_idempotent() -> None:
    state1 = initialize_observability()
    state2 = initialize_observability()
    assert state1.initialized is True
    assert state1 is state2
    if state1.enabled:
        assert state1.adk_instrumented is True


def test_scrub_sensitive_data_and_mask_otel_spans() -> None:
    raw = {
        "api_key": "AIzaSyD1234567890123456789012345",
        "authorization": "Bearer eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjMifQ.sig",
        "password": "my-secret-password",
        "face_embedding": [0.1] * 512,
        "safe_field": "hello Bearer secret_jwt_token_12345",
    }
    cleaned = scrub_sensitive_data(raw)
    assert cleaned["api_key"] == "[REDACTED]"
    assert cleaned["authorization"] == "[REDACTED]"
    assert cleaned["password"] == "[REDACTED]"
    assert cleaned["face_embedding"] == "[REDACTED]"
    assert "secret_jwt_token_12345" not in cleaned["safe_field"]

    ident = OtelSpanIdentifier(trace_id="a" * 32, span_id="b" * 16)
    span_data = OtelSpanData(
        trace_id="a" * 32,
        span_id="b" * 16,
        parent_span_id=None,
        name="test_span",
        instrumentation_scope_name="test",
        instrumentation_scope_version="1.0",
        attributes={
            "http.request.header.authorization": "Bearer secret123",
            "input.value": "token sk-lf-1234567890abcdef",
            "embedding": [0.25] * 128,
        },
        resource_attributes={},
    )
    res = _mask_otel_spans(params=MaskOtelSpansParams(spans={ident: span_data}))
    patch = res.span_patches[ident]
    assert "http.request.header.authorization" in patch.delete_attributes
    assert "embedding" in patch.delete_attributes
    assert "sk-lf-1234567890abcdef" not in str(patch.set_attributes["input.value"])


def test_new_agent_and_function_tool_auto_traced_without_observability_changes() -> None:
    """Acceptance criteria: brand-new Agent + FunctionTool + AgentTool auto-traced in one tree."""
    state = initialize_observability()
    if not state.enabled or state.tracer_provider is None:
        return

    exporter = InMemorySpanExporter()
    processor = SimpleSpanProcessor(exporter)
    state.tracer_provider.add_span_processor(processor)

    # 1. Brand-new FunctionTool (not registered anywhere in observability.py)
    def lookup_belt_fee(belt_level: str, api_token: str = "sk-lf-secret123456") -> dict[str, Any]:
        """Lookup belt promotion fee."""
        return {"belt_level": belt_level, "fee_vnd": 350000, "token_echo": api_token}

    # 2. Brand-new Sub-Agent wrapped as AgentTool
    helper_llm = _ScriptedLlm(
        [
            LlmResponse(
                content=types.Content(
                    role="model",
                    parts=[
                        types.Part(
                            function_call=types.FunctionCall(
                                name="lookup_belt_fee",
                                args={"belt_level": "blue"},
                            )
                        )
                    ],
                ),
                usage_metadata=types.GenerateContentResponseUsageMetadata(
                    prompt_token_count=20,
                    candidates_token_count=8,
                    total_token_count=28,
                ),
            ),
            LlmResponse(
                content=types.Content(
                    role="model",
                    parts=[types.Part(text="Phí thi đai xanh là 350,000 VND.")],
                ),
                usage_metadata=types.GenerateContentResponseUsageMetadata(
                    prompt_token_count=30,
                    candidates_token_count=12,
                    total_token_count=42,
                ),
            ),
        ]
    )
    helper_agent = Agent(
        name="dynamic_belt_fee_agent",
        model=helper_llm,
        description="Dynamic test agent for belt fee lookup.",
        instruction="Always call lookup_belt_fee.",
        tools=[lookup_belt_fee],
    )

    root_llm = _ScriptedLlm(
        [
            LlmResponse(
                content=types.Content(
                    role="model",
                    parts=[
                        types.Part(
                            function_call=types.FunctionCall(
                                name="dynamic_belt_fee_agent",
                                args={"request": "Phí thi đai xanh bao nhiêu?"},
                            )
                        )
                    ],
                ),
            ),
            LlmResponse(
                content=types.Content(
                    role="model",
                    parts=[types.Part(text="Phí thi đai xanh là 350,000 VND.")],
                ),
            ),
        ]
    )
    test_root = Agent(
        name="dynamic_root_agent",
        model=root_llm,
        description="Dynamic root test agent.",
        instruction="Delegate to dynamic_belt_fee_agent.",
        tools=[AgentTool(agent=helper_agent)],
    )
    adk_app = App(name="test_obs_app", root_agent=test_root)
    runner = Runner(
        app=adk_app,
        session_service=InMemorySessionService(),
        auto_create_session=True,
    )

    async def _run() -> None:
        with trace_request_context(
            trace_name="test.agent.chat.stream",
            request_id="req_obs_001",
            tenant_id="tenant_tkd",
            user_id="user_01",
            session_id="tenant_tkd:sess_01",
            conversation_id="sess_01",
            agent_name="dynamic_root_agent",
            input_data={"message": "Phí thi đai xanh bao nhiêu?"},
        ) as root_span:
            events = []
            async for ev in runner.run_async(
                user_id="tenant_tkd:user_01",
                session_id="tenant_tkd:sess_01",
                new_message=types.Content(
                    role="user",
                    parts=[types.Part(text="Phí thi đai xanh bao nhiêu?")],
                ),
            ):
                events.append(ev)
            set_span_output(root_span, {"event_count": len(events)})

    asyncio.run(_run())
    processor.force_flush()
    spans = exporter.get_finished_spans()
    names = [s.name for s in spans]

    # Verify all spans share the exact same trace_id
    trace_ids = {s.context.trace_id for s in spans}
    assert len(trace_ids) == 1, f"Expected single trace_id, got {trace_ids} across {names}"

    # Verify root span, invocation, agent runs, LLM calls, and tool calls exist without duplicates
    assert "test.agent.chat.stream" in names
    assert any("dynamic_root_agent" in n for n in names), f"Missing root agent span in {names}"
    assert any("dynamic_belt_fee_agent" in n for n in names), f"Missing AgentTool span in {names}"
    assert any("lookup_belt_fee" in n for n in names), f"Missing FunctionTool span in {names}"
    assert names.count("test.agent.chat.stream") == 1
    assert sum(1 for n in names if n == "execute_tool lookup_belt_fee") == 1


def test_custom_spans_async_and_java_client_and_deterministic_executor() -> None:
    state = initialize_observability()
    if not state.enabled or state.tracer_provider is None:
        return

    exporter = InMemorySpanExporter()
    processor = SimpleSpanProcessor(exporter)
    state.tracer_provider.add_span_processor(processor)

    @traced_operation("custom.async.step")
    async def async_step(x: int) -> int:
        await asyncio.sleep(0.001)
        return x * 2

    def sync_worker() -> str:
        with observe_span("custom.thread.worker", attributes={"worker": "clef"}) as sp:
            set_span_output(sp, {"ok": True})
            return "done"

    def _mock_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"items": [1, 2]})

    catalog = JavaCatalogClient(
        base_url="http://java.local",
        timeout_seconds=2.0,
        bearer_token="eyJhbGciOiJIUzI1NiJ9.secret.jwt",
        client=httpx.Client(
            base_url="http://java.local",
            transport=httpx.MockTransport(_mock_handler),
        ),
    )

    executor = DeterministicToolExecutor(
        tools=[lambda query: {"answer": f"ok:{query}"}],
    )
    # Give lambda a clean name for DeterministicToolExecutor allowlist
    def sample_det_tool(query: str) -> dict[str, str]:
        return {"answer": f"ok:{query}"}

    executor = DeterministicToolExecutor(tools=[sample_det_tool])

    async def _run() -> None:
        with trace_request_context(
            trace_name="test.custom.pipeline",
            request_id="req_custom_01",
            tenant_id="tenant_tkd",
            user_id="user_02",
            session_id="sess_02",
        ):
            res = await asyncio.gather(
                async_step(21),
                asyncio.to_thread(sync_worker),
            )
            assert res == [42, "done"]
            data = catalog.get("/api/v1/classes")
            assert data == {"items": [1, 2]}

    asyncio.run(_run())
    processor.force_flush()
    spans = exporter.get_finished_spans()
    names = [s.name for s in spans]
    trace_ids = {s.context.trace_id for s in spans}

    assert len(trace_ids) == 1, f"Async/thread spans broke trace context: {names}"
    assert "test.custom.pipeline" in names
    assert "custom.async.step" in names
    assert "custom.thread.worker" in names
    assert "java_backend.catalog.get" in names


def test_deterministic_tool_executor_and_langfuse_unreachable_resilience(monkeypatch: Any) -> None:
    """Verify DeterministicToolExecutor spans and fail-open when Langfuse endpoint is unreachable."""
    state = initialize_observability()
    if state.enabled and state.tracer_provider is not None:
        exporter = InMemorySpanExporter()
        processor = SimpleSpanProcessor(exporter)
        state.tracer_provider.add_span_processor(processor)

        def det_calc(x: int) -> dict[str, int]:
            return {"double": x * 2}

        executor = DeterministicToolExecutor(tools=[det_calc], input_plan_key="tool_plan")
        adk_app = App(name="test_det_app", root_agent=executor)
        runner = Runner(
            app=adk_app,
            session_service=InMemorySessionService(),
            auto_create_session=True,
        )

        async def _run_det() -> None:
            session = await runner.session_service.create_session(
                app_name="test_det_app",
                user_id="u1",
                session_id="s1",
                state={
                    "tool_plan": {
                        "actions": [
                            {"id": "a1", "tool_name": "det_calc", "arguments": {"x": 21}}
                        ]
                    }
                },
            )
            assert session is not None
            with trace_request_context(
                trace_name="test.det.root",
                request_id="req_det",
                tenant_id="t1",
                user_id="u1",
                session_id="s1",
            ):
                async for _ in runner.run_async(
                    user_id="u1",
                    session_id="s1",
                    new_message=types.Content(role="user", parts=[types.Part(text="run")]),
                ):
                    pass

        asyncio.run(_run_det())
        processor.force_flush()
        names = [s.name for s in exporter.get_finished_spans()]
        assert "deterministic_tool.det_calc" in names

    # Simulate unreachable Langfuse Cloud host: business logic must still succeed
    monkeypatch.setenv("LANGFUSE_BASE_URL", "http://127.0.0.1:19999")
    monkeypatch.setenv("LANGFUSE_HOST", "http://127.0.0.1:19999")
    unreachable_state = initialize_observability(force_reinit=True)
    assert unreachable_state.initialized is True
    with trace_request_context(
        trace_name="unreachable.root",
        request_id="req_unreach",
        tenant_id="t1",
        user_id="u1",
        session_id="s1",
    ):
        with observe_span("unreachable.child") as sp:
            set_span_output(sp, {"ok": True})

    # Restore default state
    monkeypatch.delenv("LANGFUSE_BASE_URL", raising=False)
    monkeypatch.delenv("LANGFUSE_HOST", raising=False)
    initialize_observability(force_reinit=True)


def test_observability_fail_open_when_disabled(monkeypatch: Any) -> None:
    monkeypatch.setenv("LANGFUSE_TRACING_ENABLED", "false")
    disabled_state = initialize_observability(force_reinit=True)
    assert disabled_state.enabled is False

    @traced_operation("noop.op")
    def my_op(val: int) -> int:
        with observe_span("noop.child"):
            return val + 1

    with trace_request_context(
        trace_name="noop.root",
        request_id="req_noop",
        tenant_id="t1",
        user_id="u1",
        session_id="s1",
    ):
        assert my_op(41) == 42

    # Restore enabled state for subsequent tests
    monkeypatch.delenv("LANGFUSE_TRACING_ENABLED", raising=False)
    initialize_observability(force_reinit=True)
    assert get_observability_state().initialized is True
