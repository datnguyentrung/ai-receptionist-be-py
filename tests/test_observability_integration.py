"""Integration tests for unified OpenTelemetry trace lifecycle across async, parallel, and A2UI."""

import asyncio

import pytest
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter


@pytest.mark.anyio
async def test_unified_trace_id_and_parent_child_across_parallel_and_a2ui():
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    tracer = provider.get_tracer("test.tbot")

    async def _parallel_branch(name: str):
        with tracer.start_as_current_span(name):
            await asyncio.sleep(0.01)

    with tracer.start_as_current_span("tbot.chat") as root_span:
        root_ctx = root_span.get_span_context()
        with tracer.start_as_current_span("invocation [taekwondo_agent]"):
            with tracer.start_as_current_span("agents.parallel_execution"):
                await asyncio.gather(
                    asyncio.create_task(_parallel_branch("CENTER_INFO_AGENT")),
                    asyncio.create_task(_parallel_branch("TRAINING_AGENT")),
                )
        with tracer.start_as_current_span("a2ui.compile_validate"):
            pass

    spans = exporter.get_finished_spans()
    by_name = {s.name: s for s in spans}

    assert set(by_name) == {
        "tbot.chat",
        "invocation [taekwondo_agent]",
        "agents.parallel_execution",
        "CENTER_INFO_AGENT",
        "TRAINING_AGENT",
        "a2ui.compile_validate",
    }

    trace_ids = {s.context.trace_id for s in spans}
    assert trace_ids == {root_ctx.trace_id}

    roots = [s for s in spans if s.parent is None]
    assert len(roots) == 1
    assert roots[0].name == "tbot.chat"

    assert by_name["invocation [taekwondo_agent]"].parent.span_id == root_ctx.span_id
    assert by_name["a2ui.compile_validate"].parent.span_id == root_ctx.span_id
    par_id = by_name["agents.parallel_execution"].context.span_id
    assert by_name["CENTER_INFO_AGENT"].parent.span_id == par_id
    assert by_name["TRAINING_AGENT"].parent.span_id == par_id
