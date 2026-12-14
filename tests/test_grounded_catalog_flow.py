from __future__ import annotations

import asyncio
from typing import Any

from app.agent.orchestration.execution_budget import (
    ExecutionBudget,
    current_execution_budget,
)
from app.agent.tools import java_catalog_tools, tuition_tools
from app.agent.tools.java_catalog_tools import (
    CatalogCollectionSpec,
    resolve_collection,
)
from app.generative_ui.grounded_response import (
    build_default_table_plan,
    build_grounded_markdown,
)
from app.generative_ui.invocation_context import PresentationInvocationContext
from app.generative_ui.models import ClientCapabilities


class _Reader:
    def __init__(self, rows: list[dict[str, Any]], details: dict[str, dict[str, Any]]):
        self.rows = rows
        self.details = details
        self.list_calls = 0
        self.get_calls: list[str] = []

    async def list(self, path: str, params=None):
        self.list_calls += 1
        return self.rows

    async def get(self, path: str):
        self.get_calls.append(path)
        return self.details[path]


_SPEC = CatalogCollectionSpec(
    path="/training-plans",
    id_field="trainingPlanId",
    detail_path="/training-plans/{id}",
    required_fields=frozenset(
        {"trainingPlanId", "basePrice", "finalPrice", "durationMonths"}
    ),
)


def test_tuition_tool_uses_complete_list_without_detail(monkeypatch) -> None:
    async def run() -> None:
        calls = {"list": 0, "detail": 0}
        rows = [
            {
                "trainingPlanId": "p1",
                "level": "BASIC",
                "durationMonths": 1,
                "includedSessionCount": 8,
                "basePrice": 450_000,
                "finalPrice": 450_000,
                "status": "ACTIVE",
            }
        ]

        async def list_resource(path: str):
            calls["list"] += 1
            assert path == "/training-plans"
            return rows

        async def get_resource(path: str):
            calls["detail"] += 1
            raise AssertionError(f"unexpected detail request: {path}")

        monkeypatch.setattr(tuition_tools, "list_resource", list_resource)
        monkeypatch.setattr(tuition_tools, "get_resource", get_resource)
        result = await tuition_tools.search_tuition_packages("bảng học phí")
        assert result["resources"]["trainingPlans"] == rows
        assert calls == {"list": 1, "detail": 0}

    asyncio.run(run())


def test_progress_guard_saturates_only_after_equivalent_results() -> None:
    async def run() -> None:
        budget = ExecutionBudget(tenant_id="tenant-a")
        first = await budget.check_and_record_tool_call(
            agent_id="TUITION_AGENT",
            tool_name="search_tuition_packages",
            args={"query": "bảng học phí"},
        )
        assert first[0] is True
        assert await budget.record_tool_result_fingerprint(
            agent_id="TUITION_AGENT",
            tool_name="search_tuition_packages",
            fingerprint="same-business-records",
        )

        second = await budget.check_and_record_tool_call(
            agent_id="TUITION_AGENT",
            tool_name="search_tuition_packages",
            args={"query": "tất cả gói học phí"},
        )
        assert second[0] is True
        assert not await budget.record_tool_result_fingerprint(
            agent_id="TUITION_AGENT",
            tool_name="search_tuition_packages",
            fingerprint="same-business-records",
        )

        third = await budget.check_and_record_tool_call(
            agent_id="TUITION_AGENT",
            tool_name="search_tuition_packages",
            args={"query": "gói học phí"},
        )
        assert third[:2] == (False, "NO_NEW_EVIDENCE_REUSED")

    asyncio.run(run())


def test_catalog_transport_cache_is_scoped_to_execution_budget(monkeypatch) -> None:
    async def run() -> None:
        calls = 0

        class Client:
            async def __aenter__(self):
                return self

            async def __aexit__(self, exc_type, exc, tb):
                return False

            async def get_page(self, path, params):
                nonlocal calls
                calls += 1
                return [{"trainingPlanId": "p1"}]

        monkeypatch.setattr(java_catalog_tools, "java_catalog_client", lambda path="": Client())
        budget = ExecutionBudget(tenant_id="tenant-a")
        token = current_execution_budget.set(budget)
        try:
            first = await java_catalog_tools.list_resource("/training-plans")
            second = await java_catalog_tools.list_resource("/training-plans")
        finally:
            current_execution_budget.reset(token)
        assert first == second
        assert calls == 1

    asyncio.run(run())


def test_catalog_collection_skips_detail_when_list_fields_are_complete() -> None:
    async def run() -> None:
        rows = [
            {
                "trainingPlanId": "p1",
                "durationMonths": 1,
                "basePrice": 450_000,
                "finalPrice": 450_000,
            },
            {
                "trainingPlanId": "p2",
                "durationMonths": 3,
                "basePrice": 1_350_000,
                "finalPrice": 1_200_000,
            },
        ]
        reader = _Reader(rows, {})
        result = await resolve_collection(_SPEC, "bảng học phí", reader=reader)
        assert result == rows
        assert reader.list_calls == 1
        assert reader.get_calls == []

    asyncio.run(run())


def test_catalog_collection_hydrates_only_rows_missing_required_fields() -> None:
    async def run() -> None:
        complete = {
            "trainingPlanId": "p1",
            "durationMonths": 1,
            "basePrice": 450_000,
            "finalPrice": 450_000,
        }
        incomplete = {
            "trainingPlanId": "p2",
            "durationMonths": 3,
            "basePrice": 1_350_000,
        }
        detail = {**incomplete, "finalPrice": 1_200_000}
        reader = _Reader(
            [complete, incomplete], {"/training-plans/p2": detail}
        )
        result = await resolve_collection(_SPEC, "", reader=reader)
        assert result == [complete, detail]
        assert reader.get_calls == ["/training-plans/p2"]

    asyncio.run(run())


def test_dataset_identity_ignores_query_and_grounded_output_keeps_prices() -> None:
    async def run() -> None:
        invocation = PresentationInvocationContext(
            tenant_id="tenant-a",
            user_id="user-a",
            session_id="tenant-a:session-a",
            invocation_id="req-grounded",
            a2ui_enabled=True,
            capabilities=ClientCapabilities(
                supportsA2ui=True,
                supportedProtocolVersions=["1.0"],
                supportedCatalogIds=[],
            ),
        )
        records = [
            {
                "trainingPlanId": "p1",
                "level": "BASIC",
                "durationMonths": 1,
                "basePrice": 450_000,
                "finalPrice": 450_000,
            },
            {
                "trainingPlanId": "p2",
                "level": "BASIC",
                "durationMonths": 3,
                "basePrice": 1_350_000,
                "finalPrice": 1_200_000,
            },
        ]
        first, first_reused, _ = await invocation.register_data_result(
            source_tool="search_tuition_packages",
            entity_type="TRAINING_PLAN",
            branch_id="TUITION_AGENT",
            full_data={"query": "bảng học phí", "resources": {"trainingPlans": records}},
            compact_preview=None,
        )
        second, second_reused, _ = await invocation.register_data_result(
            source_tool="search_tuition_packages",
            entity_type="TRAINING_PLAN",
            branch_id="TUITION_AGENT",
            full_data={"query": "tất cả gói học phí", "resources": {"trainingPlans": records}},
            compact_preview=None,
        )
        assert first_reused is False
        assert second_reused is True
        assert second.data_ref == first.data_ref

        datasets = invocation.dataset_registry.list_available_datasets()
        markdown = build_grounded_markdown(
            datasets,
            narrative="Có các gói 1, 3, 6 và 12 tháng.",
        )
        assert "450.000 đồng" in markdown
        assert "1.350.000 đồng" in markdown
        assert "1.200.000 đồng" in markdown
        assert "6 và 12 tháng" not in markdown

        plan = build_default_table_plan(datasets)
        assert plan is not None
        assert {column.source_path for column in plan.columns} >= {
            "basePrice",
            "finalPrice",
        }

    asyncio.run(run())
