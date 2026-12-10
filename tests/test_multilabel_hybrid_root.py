"""End-to-end tests for HybridRootAgent multi-label routing, fallback, and parallel execution."""

import asyncio
from collections.abc import AsyncGenerator

import pytest
from google.adk.agents import BaseAgent, InvocationContext
from google.adk.events import Event
from google.adk.sessions import InMemorySessionService
from google.genai import types

from app.agent.routing.criteria_registry import AGENTS
from app.agent.routing.hybrid_root_agent import HybridRootAgent
from app.agent.routing.multi_label_schema import ClefScores, MultiRoutingResult
from app.core.tenant_context import TrustedTenantContext, tenant_context_scope


_TRACKER = {"active": 0, "max_active": 0}


class _FakeDomainAgent(BaseAgent):
    response_text: str = ""
    delay: float = 0.0
    fail: bool = False
    track: bool = False

    async def _run_async_impl(self, ctx: InvocationContext) -> AsyncGenerator[Event, None]:
        if self.track:
            _TRACKER["active"] += 1
            _TRACKER["max_active"] = max(_TRACKER["max_active"], _TRACKER["active"])
        try:
            if self.delay:
                await asyncio.sleep(self.delay)
            if self.fail:
                raise RuntimeError(f"{self.name} boom")
            # Mutate local session state to verify isolation
            ctx.session.state[f"visited:{self.name}"] = True
            yield Event(
                author=self.name,
                invocation_id=ctx.invocation_id,
                content=types.Content(role="model", parts=[types.Part(text=self.response_text)]),
            )
        finally:
            if self.track:
                _TRACKER["active"] -= 1


async def _make_ctx(root: HybridRootAgent, message: str) -> InvocationContext:
    session_service = InMemorySessionService()
    session = await session_service.create_session(app_name="test", user_id="u1", session_id="s1")
    return InvocationContext(
        session_service=session_service,
        invocation_id="inv-1",
        agent=root,
        session=session,
        user_content=types.Content(role="user", parts=[types.Part(text=message)]),
    )


def _scores(**overrides: float) -> ClefScores:
    base = {k: 0.05 for k in AGENTS}
    base.update(overrides)
    return ClefScores(scores=base, meaningful=0.95, clarification_score=0.05)


@pytest.mark.anyio
async def test_hybrid_root_single_agent_direct(monkeypatch):
    tuition = _FakeDomainAgent(name="TUITION_AGENT", response_text="Học phí 600k/tháng.")
    root = HybridRootAgent(name="root", sub_agents=[tuition])
    ctx = await _make_ctx(root, "Học phí bao nhiêu?")

    monkeypatch.setattr(
        "app.agent.routing.hybrid_root_agent.infer_scores",
        lambda msg, hist: _scores(TUITION_AGENT=0.92),
    )

    events = [e async for e in root.run_async(ctx)]
    texts = [e.content.parts[0].text for e in events if e.content and e.content.parts]
    assert texts == ["Học phí 600k/tháng."]


@pytest.mark.anyio
async def test_hybrid_root_parallel_execution_and_isolation(monkeypatch):
    _TRACKER["active"] = 0
    _TRACKER["max_active"] = 0
    tuition = _FakeDomainAgent(name="TUITION_AGENT", response_text="Học phí 600k.", delay=0.05, track=True)
    training = _FakeDomainAgent(name="TRAINING_AGENT", response_text="Lịch tập T2-T4-T6.", delay=0.05, track=True)
    root = HybridRootAgent(name="root", sub_agents=[tuition, training])
    ctx = await _make_ctx(root, "Cho hỏi học phí và lịch tập")

    monkeypatch.setattr(
        "app.agent.routing.hybrid_root_agent.infer_scores",
        lambda msg, hist: _scores(TUITION_AGENT=0.9, TRAINING_AGENT=0.88),
    )

    events = [e async for e in root.run_async(ctx)]
    texts = [e.content.parts[0].text for e in events if e.content and e.content.parts]
    assert len(texts) == 1
    assert "Học phí 600k." in texts[0]
    assert "Lịch tập T2-T4-T6." in texts[0]
    assert _TRACKER["max_active"] == 2
    assert "visited:TUITION_AGENT" not in ctx.session.state
    assert "visited:TRAINING_AGENT" not in ctx.session.state


@pytest.mark.anyio
async def test_hybrid_root_partial_failure_preserves_success(monkeypatch):
    tuition = _FakeDomainAgent(name="TUITION_AGENT", response_text="Học phí 600k.")
    training = _FakeDomainAgent(name="TRAINING_AGENT", fail=True)
    root = HybridRootAgent(name="root", sub_agents=[tuition, training])
    ctx = await _make_ctx(root, "Cho hỏi học phí và lịch tập")

    monkeypatch.setattr(
        "app.agent.routing.hybrid_root_agent.infer_scores",
        lambda msg, hist: _scores(TUITION_AGENT=0.9, TRAINING_AGENT=0.88),
    )

    events = [e async for e in root.run_async(ctx)]
    texts = [e.content.parts[0].text for e in events if e.content and e.content.parts]
    assert len(texts) == 1
    assert "Học phí 600k." in texts[0]
    assert "Lưu ý" in texts[0]


@pytest.mark.anyio
async def test_hybrid_root_fallback_on_clef_error(monkeypatch):
    center = _FakeDomainAgent(name="CENTER_INFO_AGENT", response_text="Cơ sở 1 ở Văn Quán.")
    root = HybridRootAgent(name="root", sub_agents=[center])
    ctx = await _make_ctx(root, "Địa chỉ cơ sở 1?")

    def _boom(msg, hist):
        raise RuntimeError("Cloudflare 500")

    async def _fake_fallback(**kwargs):
        return (
            MultiRoutingResult(
                targets=["CENTER_INFO_AGENT"],
                primary_target="CENTER_INFO_AGENT",
                routing_mode="SINGLE",
                routing_source="LLM_FALLBACK",
                fallback_reason="clef_error",
            ),
            {},
        )

    monkeypatch.setattr("app.agent.routing.hybrid_root_agent.infer_scores", _boom)
    monkeypatch.setattr("app.agent.routing.hybrid_root_agent.route_with_llm_fallback", _fake_fallback)

    events = [e async for e in root.run_async(ctx)]
    texts = [e.content.parts[0].text for e in events if e.content and e.content.parts]
    assert texts == ["Cơ sở 1 ở Văn Quán."]


@pytest.mark.anyio
async def test_guest_cannot_execute_ingestion_agent(monkeypatch):
    ingestion = _FakeDomainAgent(name="INGESTION_AGENT", response_text="Ingested.")
    root = HybridRootAgent(name="root", sub_agents=[ingestion])
    ctx = await _make_ctx(root, "Nạp tài liệu mới vào kho tri thức")

    monkeypatch.setattr(
        "app.agent.routing.hybrid_root_agent.infer_scores",
        lambda msg, hist: _scores(INGESTION_AGENT=0.95),
    )

    async def _fake_fallback(**kwargs):
        return (
            MultiRoutingResult(
                targets=[],
                routing_mode="CLARIFICATION",
                routing_source="LLM_FALLBACK",
                fallback_reason="unauthorized",
            ),
            {"INGESTION_AGENT": "unauthorized"},
        )

    monkeypatch.setattr("app.agent.routing.hybrid_root_agent.route_with_llm_fallback", _fake_fallback)

    guest_ctx = TrustedTenantContext(tenant_id="t1", user_id="u1", roles=["GUEST"])
    with tenant_context_scope(guest_ctx):
        events = [e async for e in root.run_async(ctx)]

    texts = [e.content.parts[0].text for e in events if e.content and e.content.parts]
    assert len(texts) == 1
    assert "Ingested." not in texts[0]


@pytest.mark.anyio
async def test_parallel_branches_preserve_independent_ui_without_composer(monkeypatch):
    import json
    from app.generative_ui.compiler import compile_response
    def response(label):
        return label + '<a2ui-json>' + json.dumps({"components": [
            {"id": "root", "component": "key_value_list", "items": [{"key": label, "value": label}]}]
        }) + '</a2ui-json>'
    root = HybridRootAgent(name="root", sub_agents=[
        _FakeDomainAgent(name="TUITION_AGENT", response_text=response("Fees")),
        _FakeDomainAgent(name="TRAINING_AGENT", response_text=response("Schedule")),
    ])
    ctx = await _make_ctx(root, "fees and schedule")
    monkeypatch.setattr("app.agent.routing.hybrid_root_agent.infer_scores",
        lambda msg, hist: _scores(TUITION_AGENT=0.9, TRAINING_AGENT=0.88))
    events = [e async for e in root.run_async(ctx)]
    text = next(e.content.parts[0].text for e in events if e.content and e.content.parts)
    blocks, failed = compile_response(text)
    surfaces = [message["createSurface"] for block in blocks if block["type"] == "a2ui" for message in block["messages"]]
    assert not failed and len(surfaces) == 2
    assert len({surface["surfaceId"] for surface in surfaces}) == 2
    assert {surface["components"][0]["items"][0]["key"] for surface in surfaces} == {"Fees", "Schedule"}
