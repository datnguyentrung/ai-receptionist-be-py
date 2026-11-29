"""HTTP integration with the real Runner/root/compiler and stubbed external I/O.

These tests are not the live CLEF/Java/Neo4j benchmark.
"""

from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI
from google.adk.apps import App
from google.adk.runners import Runner
from google.adk.sessions import InMemorySessionService
from google.adk.agents import BaseAgent
from google.genai import types
from google.adk.events import Event

from app.agent.routing.hybrid_root_agent import HybridRootAgent
from app.agent.routing.multi_label_schema import MultiRoutingResult
from app.agent.orchestration.execution_budget import (
    ExecutionBudget,
    BudgetLimits,
    current_execution_budget,
)
from app.agent.tools import center_info_tools
from app.api import agent_api
from app.core.config import settings
from app.generative_ui.catalog import load_catalog
from app.utils.ingestion_logger import ADKDetailedLoggerPlugin


@pytest.fixture
def anyio_backend():
    return "asyncio"


class RecordingDomainAgent(BaseAgent):
    async def _run_async_impl(self, ctx):
        # The agent's output, rather than any workflow/template, must reach HTTP.
        yield Event(
            author=self.name,
            invocation_id=ctx.invocation_id,
            content=types.Content(
                role="model",
                parts=[
                    types.Part(text="Agent response: " + ctx.user_content.parts[0].text)
                ],
            ),
        )


@pytest.mark.anyio
@pytest.mark.parametrize(
    "message",
    [
        "So sánh cơ sở 1 và 2",
        "Xin chào",
        "Cho tôi biết học phí",
        "So sánh hai cơ sở lúc nãy",
    ],
)
async def test_http_requests_always_reach_domain_agent(monkeypatch, message):
    monkeypatch.setattr(settings, "INTERNAL_GATEWAY_TOKEN", "integration-test-token")
    monkeypatch.setattr(settings, "A2UI_ENABLED", True)

    async def route(self, message, history):
        return MultiRoutingResult(
            targets=["CENTER_INFO_AGENT"],
            primary_target="CENTER_INFO_AGENT",
            routing_mode="SINGLE",
            routing_source="CLEF",
        ), {}

    monkeypatch.setattr(HybridRootAgent, "_route_request", route)
    root = HybridRootAgent(
        name="root", sub_agents=[RecordingDomainAgent(name="CENTER_INFO_AGENT")]
    )
    runner = Runner(
        app=App(name="integration", root_agent=root),
        session_service=InMemorySessionService(),
        auto_create_session=True,
    )
    monkeypatch.setattr(agent_api, "get_agent_runner", lambda: runner)
    app = FastAPI()
    app.include_router(agent_api.router)
    capabilities = {
        "supportsA2ui": True,
        "supportedProtocolVersions": ["1.0"],
        "supportedCatalogIds": [load_catalog().catalog_id],
    }
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        for enabled in [True, False]:
            response = await client.post(
                "/api/v1/agent/chat",
                headers={
                    "X-Internal-Service-Token": "integration-test-token",
                    "X-Tenant-Id": "tenant",
                    "X-User-Id": "user",
                },
                json={
                    "message": message,
                    "sessionId": "session",
                    "capabilities": capabilities if enabled else {},
                },
            )
            assert response.status_code == 200, response.text
            assert response.json()["content"] == [
                {"type": "markdown", "text": "Agent response: " + message}
            ]
            session = await runner.session_service.get_session(
                app_name=runner.app_name,
                user_id="tenant:user",
                session_id="tenant:session",
            )
            assert session.state["adaptive:execution_path"] == "AGENTIC_PATH"
            assert not session.state.get("adaptive:result")
            assert session.state["a2ui:surface_ids"] == []
        rejected = await client.post("/api/v1/agent/chat", json={"message": message})
        assert rejected.status_code == 401


@pytest.mark.anyio
async def test_actual_plugin_budget_and_model_projection():
    budget = ExecutionBudget(BudgetLimits(max_llm_calls=1, max_skill_search_calls=1))
    token = current_execution_budget.set(budget)
    plugin = ADKDetailedLoggerPlugin()
    context = SimpleNamespace(agent_name="CENTER_INFO_AGENT")
    try:
        tool = SimpleNamespace(name="search_skills")
        assert (
            await plugin.before_tool_callback(
                tool=tool, tool_args={"query": "a"}, tool_context=context
            )
            is None
        )
        blocked = await plugin.before_tool_callback(
            tool=tool, tool_args={"query": "a"}, tool_context=context
        )
        assert blocked["error"] == "SKILL_DISCOVERY_BUDGET_EXHAUSTED"
        request = SimpleNamespace(
            contents=[
                types.Content(
                    role="user",
                    parts=[
                        types.Part.from_function_response(
                            name="search_center_locations",
                            response={
                                "branches": [{"branchId": "x", "createdAt": "secret"}]
                            },
                        )
                    ],
                )
            ],
            config=SimpleNamespace(tools=[]),
        )
        original = request.contents[0]
        assert (
            await plugin.before_model_callback(
                callback_context=context, llm_request=request
            )
            is None
        )
        assert (
            "createdAt"
            not in request.contents[0]
            .parts[0]
            .function_response.response["branches"][0]
        )
        assert (
            "createdAt" in original.parts[0].function_response.response["branches"][0]
        )
        response = await plugin.before_model_callback(
            callback_context=context, llm_request=request
        )
        assert response.turn_complete
        assert budget.llm_calls == 1
    finally:
        current_execution_budget.reset(token)


@pytest.mark.parametrize(
    "message",
    [
        "cơ sở 1 và 2",
        "CS1 với CS2",
        "cơ sở số 1 và số 2",
        "điểm tập thứ nhất và thứ hai",
    ],
)
def test_exact_reference_resolution_uses_official_names_not_database_ids(
    monkeypatch, message
):
    from app.core.tenant_context import TrustedTenantContext, tenant_context_scope

    monkeypatch.setattr(
        center_info_tools,
        "list_resource",
        lambda path: [
            {"branchId": 42, "name": "Cơ sở 1"},
            {"branchId": 73, "name": "Cơ sở 2"},
        ],
    )
    monkeypatch.setattr(
        center_info_tools,
        "get_resource",
        lambda path: {"branchId": int(path.split("/")[-1]), "name": path},
    )
    with tenant_context_scope(TrustedTenantContext(tenant_id="t", user_id="u")):
        result = center_info_tools.get_branches(message)
        assert [b["branchId"] for b in result["branches"]] == [42, 73]
        assert result["missing_entities"] == []


@pytest.mark.anyio
async def test_routing_fallback_failure_is_controlled(monkeypatch):
    from app.agent.routing.multi_label_fallback import _build_agent_descriptions

    assert "CENTER_INFO_AGENT" in _build_agent_descriptions()

    def unavailable(*args):
        raise RuntimeError("CLEF unavailable")

    async def fallback_unavailable(**kwargs):
        raise RuntimeError("LLM unavailable")

    monkeypatch.setattr("app.agent.routing.hybrid_root_agent.infer_scores", unavailable)
    monkeypatch.setattr(
        "app.agent.routing.hybrid_root_agent.route_with_llm_fallback",
        fallback_unavailable,
    )
    root = HybridRootAgent(name="root")
    routing, _ = await root._route_request("So sánh cơ sở 1 và 2", [])
    assert routing.targets == []
    assert routing.fallback_reason == "routing_fallback_unavailable"


@pytest.mark.anyio
async def test_runner_repeating_model_stops_before_next_provider_call(monkeypatch):
    from google.adk.agents import Agent
    from google.adk.models.base_llm import BaseLlm
    from google.adk.models.llm_response import LlmResponse
    from app.core.tenant_context import TrustedTenantContext, tenant_context_scope

    counts = {"provider": 0, "tool": 0}

    class RepeatingModel(BaseLlm):
        async def generate_content_async(self, llm_request, stream=False):
            counts["provider"] += 1
            yield LlmResponse(
                content=types.Content(
                    role="model",
                    parts=[
                        types.Part(
                            function_call=types.FunctionCall(
                                name="search_skills",
                                args={"query": "cơ sở võ đường"},
                                id=f"call-{counts['provider']}",
                            )
                        )
                    ],
                )
            )

    def search_skills(query: str) -> dict:
        """Search a controlled test skill catalogue."""
        counts["tool"] += 1
        return {"skills": [], "query": query}

    async def route(self, message, history):
        return MultiRoutingResult(
            targets=["CENTER_INFO_AGENT"],
            primary_target="CENTER_INFO_AGENT",
            routing_mode="SINGLE",
            routing_source="CLEF",
        ), {}

    monkeypatch.setattr(HybridRootAgent, "_route_request", route)
    monkeypatch.setattr(settings, "AGENT_MAX_LLM_CALLS", 3)
    monkeypatch.setattr(settings, "AGENT_MAX_SKILL_SEARCH_CALLS", 1)
    agent = Agent(
        name="CENTER_INFO_AGENT",
        model=RepeatingModel(model="controlled-model"),
        tools=[search_skills],
    )
    root = HybridRootAgent(name="root", sub_agents=[agent])
    runner = Runner(
        app=App(name="loop_test", root_agent=root, plugins=[ADKDetailedLoggerPlugin()]),
        session_service=InMemorySessionService(),
        auto_create_session=True,
    )
    with tenant_context_scope(TrustedTenantContext(tenant_id="t", user_id="u")):
        events = [
            event
            async for event in runner.run_async(
                user_id="t:u",
                session_id="t:loop",
                new_message=types.Content(
                    role="user", parts=[types.Part(text="Tìm kỹ năng tư vấn trung tâm")]
                ),
            )
        ]
    assert counts == {"provider": 3, "tool": 1}
    session = await runner.session_service.get_session(
        app_name=runner.app_name, user_id="t:u", session_id="t:loop"
    )
    assert session.state["adaptive:telemetry"]["budget_exhausted"] is True
    assert any(
        event.content and any(part.text for part in event.content.parts or [])
        for event in events
    )


@pytest.mark.anyio
async def test_parallel_branches_receive_their_tool_responses(monkeypatch):
    from google.adk.agents import Agent
    from google.adk.models.base_llm import BaseLlm
    from google.adk.models.llm_response import LlmResponse
    from app.core.tenant_context import TrustedTenantContext, tenant_context_scope

    calls = []

    class ToolThenAnswer(BaseLlm):
        tool_name: str
        answer: str

        async def generate_content_async(self, llm_request, stream=False):
            calls.append(self.tool_name)
            has_result = any(
                part.function_response and part.function_response.name == self.tool_name
                for content in llm_request.contents
                for part in content.parts or []
            )
            part = (
                types.Part(text=self.answer)
                if has_result
                else types.Part(
                    function_call=types.FunctionCall(name=self.tool_name, args={})
                )
            )
            yield LlmResponse(content=types.Content(role="model", parts=[part]))

    def search_tuition() -> dict:
        """Read a controlled tuition fact."""
        return {"tuition": 100}

    def search_schedule() -> dict:
        """Read a controlled schedule fact."""
        return {"day": "Saturday"}

    async def route(self, message, history):
        return MultiRoutingResult(
            targets=["TUITION_AGENT", "TRAINING_AGENT"],
            primary_target="TUITION_AGENT",
            routing_mode="MULTI",
            routing_source="CLEF",
        ), {}

    monkeypatch.setattr(HybridRootAgent, "_route_request", route)
    agents = [
        Agent(
            name=name,
            model=ToolThenAnswer(
                model="controlled", tool_name=fn.__name__, answer=answer
            ),
            tools=[fn],
        )
        for name, fn, answer in [
            ("TUITION_AGENT", search_tuition, "Học phí đã xác nhận."),
            ("TRAINING_AGENT", search_schedule, "Lịch tập đã xác nhận."),
        ]
    ]
    root = HybridRootAgent(name="root", sub_agents=agents)
    runner = Runner(
        app=App(
            name="parallel_tools", root_agent=root, plugins=[ADKDetailedLoggerPlugin()]
        ),
        session_service=InMemorySessionService(),
        auto_create_session=True,
    )
    with tenant_context_scope(TrustedTenantContext(tenant_id="t", user_id="u")):
        events = [
            event
            async for event in runner.run_async(
                user_id="t:u",
                session_id="t:parallel",
                new_message=types.Content(
                    role="user", parts=[types.Part(text="Học phí và lịch tập")]
                ),
            )
        ]
    session = await runner.session_service.get_session(
        app_name=runner.app_name, user_id="t:u", session_id="t:parallel"
    )
    assert len(calls) == 4
    assert session.state["adaptive:telemetry"]["llm_call_count"] == 4
    assert session.state["adaptive:telemetry"]["budget_exhausted"] is False
    answers = [
        part.text
        for event in events
        if event.content
        for part in event.content.parts or []
        if part.text
    ]
    assert (
        len(answers) == 1
        and "Học phí đã xác nhận." in answers[0]
        and "Lịch tập đã xác nhận." in answers[0]
    )
    assert not any(
        part.function_response
        for event in session.events
        if event.content
        for part in event.content.parts or []
    )
