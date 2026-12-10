"""Regression coverage for natural-language directories, answer reuse and timing."""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.agent.tools import center_info_tools
from app.core.tenant_context import TrustedTenantContext, tenant_context_scope


@pytest.mark.parametrize("query", [
    "Có mấy cơ sở ?", "Có bao nhiêu chi nhánh?", "danh sách cơ sở phòng tập trung tâm",
    "cơ sở địa chỉ phòng tập", "Các cơ sở hiện tại ở đâu?", "", "danh sách cơ sở",
])
def test_directory_queries_only_list_branches(monkeypatch, query):
    # Directory rows deliberately omit detail fields: counting must not hydrate.
    rows = [{"branchId": 42, "name": "Cơ sở 1"}, {"branchId": 73, "name": "Cơ sở 2"}]
    listing = AsyncMock(return_value=rows)
    details = AsyncMock(side_effect=AssertionError("directory must not hydrate"))
    monkeypatch.setattr(center_info_tools, "list_resource", listing)
    monkeypatch.setattr(center_info_tools, "get_resource", details)
    with tenant_context_scope(TrustedTenantContext(tenant_id="t", user_id="u")):
        result = asyncio.run(center_info_tools.get_branches(query))
    assert result == {"branches": rows, "missing_entities": []}
    listing.assert_awaited_once_with("/branches")
    details.assert_not_awaited()


@pytest.mark.parametrize("query,expected", [
    ("có mấy cơ sở ở Hà Nội", [42]), ("danh sách cơ sở tại Đà Nẵng", []),
    ("cơ sở 99", []), ("so sánh cơ sở 1 và cơ sở 2", [42, 73]),
])
def test_directory_keeps_specific_filters_and_fail_closed(monkeypatch, query, expected):
    rows = [
        {"branchId": 42, "name": "Cơ sở 1", "address": "Hà Nội", "status": "OPERATING"},
        {"branchId": 73, "name": "Cơ sở 2", "address": "Huế", "status": "OPERATING"},
    ]
    monkeypatch.setattr(center_info_tools, "list_resource", AsyncMock(return_value=rows))
    with tenant_context_scope(TrustedTenantContext(tenant_id="t", user_id="u")):
        result = asyncio.run(center_info_tools.get_branches(query))
    assert [row["branchId"] for row in result["branches"]] == expected
    assert bool(result["missing_entities"]) == (not expected)


def test_directory_rejects_cross_tenant_and_handles_empty(monkeypatch):
    listing = AsyncMock(return_value=[{"branchId": 1, "tenantId": "other"}])
    monkeypatch.setattr(center_info_tools, "list_resource", listing)
    with tenant_context_scope(TrustedTenantContext(tenant_id="t", user_id="u")):
        with pytest.raises(center_info_tools.JavaCatalogError):
            asyncio.run(center_info_tools.get_branches("có mấy cơ sở"))
        listing.return_value = []
        assert asyncio.run(center_info_tools.get_branches("có mấy cơ sở")) == {
            "branches": [], "missing_entities": [],
        }


def test_empty_catalog_is_not_a_metadata_record():
    from app.generative_ui.presentation.dataset_registry import extract_records_from_payload

    assert extract_records_from_payload({
        "source": "java-api", "query": "not found",
        "resources": {"branches": [], "missing_entities": ["not found"]},
    }) == []


@pytest.mark.parametrize("provider_answer", [None, "WRONG REWRITE"])
def test_single_domain_composer_plans_ui_without_rewriting_answer(monkeypatch, provider_answer):
    from app.agent.orchestration import response_composer as module
    from app.generative_ui.presentation_policy import evaluate_presentation_eligibility
    from app.generative_ui.presentation.schema_builder import build_composer_schema_with_metrics

    answer = "Có **2 cơ sở**.\n\n| Cơ sở | Địa chỉ |\n|---|---|\n| Cơ sở 1 | Hà Nội |\n| Cơ sở 2 | Huế |"
    captured = []

    class FakeClient:
        def __init__(self, **kwargs):
            self.aio = self
            self.models = self

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def generate_content(self, **kwargs):
            captured.append(kwargs)
            # Even unsolicited rewritten text cannot replace the domain answer.
            payload = {
                "presentationMode": "UI",
                "presentationPlan": {"component": "data_table", "datasetRef": "dataset_01",
                                     "columns": [{"sourcePath": "name", "label": "Cơ sở"}]},
            }
            if provider_answer is not None:
                payload["fullTextAnswer"] = provider_answer
            return SimpleNamespace(text=json.dumps(payload), usage_metadata=None)

    monkeypatch.setattr(module, "Client", FakeClient)
    eligibility = evaluate_presentation_eligibility(a2ui_enabled=True, available_dataset_refs=["dataset_01"])
    context = module.ComposerInput(
        userMessage="So sánh cơ sở 1 và cơ sở 2",
        domainResults=[module.DomainBranchResult(agentId="CENTER_INFO_AGENT", status="SUCCESS", content=answer)],
        datasets=[{"datasetRef": "dataset_01", "sourceTool": "search_center_locations",
                   "entityType": "BRANCH", "fields": [{"path": "name", "dataType": "string"}],
                   "records": [{"name": "Cơ sở 1"}, {"name": "Cơ sở 2"}]}],
        presentationEligibility=eligibility, preserveDomainAnswer=True,
    )
    result = asyncio.run(module.UnifiedResponseComposer().compose(context))
    assert result.full_text_answer == answer
    assert result.should_render_ui()
    assert len(captured) == 1
    schema = captured[0]["config"].response_json_schema
    assert "fullTextAnswer" not in schema["properties"]
    assert "fullTextAnswer" not in schema["required"]
    # A subsequent multi-domain composition still has its original schema.
    normal_schema = build_composer_schema_with_metrics(eligibility, model_name="stub").schema
    assert "fullTextAnswer" in normal_schema["properties"]

    async def fail(**kwargs):
        raise RuntimeError("provider unavailable")

    monkeypatch.setattr(FakeClient, "generate_content", lambda self, **kwargs: fail(**kwargs))
    fallback = asyncio.run(module.UnifiedResponseComposer().compose(context))
    assert fallback.full_text_answer == answer


def test_step_timing_logs_errors_without_suppressing_them(monkeypatch):
    from app.core import latency
    from app.utils import ingestion_logger

    events = []
    clock = iter([1.0, 1.125])
    monkeypatch.setattr(latency, "perf_counter", lambda: next(clock))
    monkeypatch.setattr(ingestion_logger, "write_raw_trace", lambda title, data: events.append((title, dict(data))))
    with pytest.raises(ValueError):
        with latency.measure_step("test"):
            raise ValueError("sensitive detail must not be logged")
    assert events[-1][1] == {"step": "test", "outcome": "error", "errorType": "ValueError", "durationMs": 125.0}


def test_empty_tool_view_preserves_missing_reference_and_detects_repeat(monkeypatch):
    from google.adk.tools import FunctionTool
    from app.generative_ui.data_tools import CapturedDataTool
    from app.generative_ui.invocation_context import PresentationInvocationContext, presentation_invocation_scope
    from app.generative_ui.models import ClientCapabilities

    async def lookup(query: str):
        return {}

    monkeypatch.setattr(FunctionTool, "run_async", AsyncMock(return_value={
        "source": "java-api", "query": "cơ sở 99",
        "resources": {"branches": [], "missing_entities": ["branch_99"]},
    }))

    async def run():
        invocation = PresentationInvocationContext(
            tenant_id="t", user_id="u", session_id="t:s", invocation_id="test",
            a2ui_enabled=True, capabilities=ClientCapabilities(supportsA2ui=True),
        )
        tool = CapturedDataTool(lookup)
        context = SimpleNamespace(state={}, agent_name="CENTER_INFO_AGENT")
        async with presentation_invocation_scope(invocation):
            result = await tool.run_async(args={"query": "cơ sở 99"}, tool_context=context)
            assert result["records"] == []
            assert result["totalCount"] == 0
            assert result["missingEntities"] == ["branch_99"]
            assert "Không tìm thấy" in result["message"]
            repeated = await tool.run_async(args={"query": "query reworded"}, tool_context=context)
            assert repeated["reused"] is True
            assert repeated["noNewEvidence"] is True

    asyncio.run(run())


def test_sdk_timing_excludes_adk_consumer_time(monkeypatch):
    from google.adk.models.google_llm import Gemini
    from app.agent.adk import model_factory
    from app.utils import ingestion_logger

    clock = [0.0]
    events = []
    monkeypatch.setattr(model_factory, "perf_counter", lambda: clock[0])
    monkeypatch.setattr(ingestion_logger, "write_raw_trace", lambda title, data: events.append((title, dict(data))))

    async def provider(self, request, stream=False):
        clock[0] += 0.1
        yield SimpleNamespace(usage_metadata=None)
        clock[0] += 0.2
        yield SimpleNamespace(usage_metadata=None)

    monkeypatch.setattr(Gemini, "generate_content_async", provider)

    async def run():
        model = model_factory.TimedGemini(model="stub")
        async for _ in model.generate_content_async(None, stream=True):
            clock[0] += 5.0

    asyncio.run(run())
    assert events[-1][1]["firstResponseMs"] == 100.0
    assert events[-1][1]["sdkActiveMs"] == 300.0
