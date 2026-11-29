"""Tests for Adaptive Hybrid Multi-Agent Architecture modules."""

import asyncio
from types import SimpleNamespace

from app.agent.orchestration.context_optimizer import (
    normalize_evidence,
    project_tool_result,
    run_parallel_readonly_tools,
)
from app.agent.orchestration.execution_budget import BudgetLimits, ExecutionBudget
from app.generative_ui.instruction import compact_a2ui_instruction, compose_instruction
from app.generative_ui.presentation_policy import (
    PresentationMode,
    decide_presentation_mode,
)


def test_execution_budget_and_loop_guard() -> None:
    async def _run() -> None:
        budget = ExecutionBudget(
            BudgetLimits(
                max_llm_calls=2,
                max_tool_calls=5,
                max_skill_search_calls=1,
                max_identical_tool_calls=1,
            ),
            tenant_id="tenant_a",
        )
        assert (await budget.acquire_llm_call())[0] is True
        assert (await budget.acquire_llm_call())[0] is True
        allowed, reason = await budget.acquire_llm_call()
        assert allowed is False
        assert reason == "EXECUTION_BUDGET_EXHAUSTED"

        ok, sig, _ = await budget.check_and_record_tool_call(
            agent_id="CENTER_INFO_AGENT",
            tool_name="search_center_locations",
            args={"branch": "1"},
            read_only=True,
        )
        assert ok is True and sig is None
        await budget.store_readonly_result(
            tool_name="search_center_locations",
            args={"branch": "1"},
            result={"address": "123 Nguyen Trai"},
        )

        ok2, sig2, cached = await budget.check_and_record_tool_call(
            agent_id="CENTER_INFO_AGENT",
            tool_name="search_center_locations",
            args={"branch": "1"},
            read_only=True,
        )
        assert ok2 is False
        assert sig2 == "DUPLICATE_TOOL_REUSED"
        assert cached == {"address": "123 Nguyen Trai"}

        ok_s1, _, _ = await budget.check_and_record_tool_call(
            agent_id="CENTER_INFO_AGENT",
            tool_name="search_skills",
            args={"query": "co so"},
        )
        ok_s2, sig_s2, _ = await budget.check_and_record_tool_call(
            agent_id="CENTER_INFO_AGENT",
            tool_name="search_skills",
            args={"query": "co so 2"},
        )
        assert ok_s1 is True
        assert ok_s2 is False and sig_s2 == "SKILL_DISCOVERY_BUDGET_EXHAUSTED"

    asyncio.run(_run())


def test_context_optimization() -> None:
    raw = {
        "id": "b1",
        "name": "Cơ sở 1",
        "address": "Văn Quán, Hà Đông",
        "createdAt": "2026-01-01",
        "internalStatus": "ACTIVE",
        "internalMetadata": {"secret": "x"},
    }
    projected = project_tool_result(raw)
    assert projected == {"id": "b1", "name": "Cơ sở 1", "address": "Văn Quán, Hà Đông"}

    ev = normalize_evidence(
        source="BUSINESS_API", entity_type="BRANCH", entity_id="b1", facts=raw
    )
    assert ev["source"] == "BUSINESS_API"
    assert "createdAt" not in ev["facts"]


def test_parallel_readonly_tools_isolation() -> None:
    async def _run() -> None:
        budget = ExecutionBudget(BudgetLimits(max_tool_calls=10), tenant_id="t1")

        async def ok_tool() -> dict[str, str]:
            return {"ok": "yes"}

        async def fail_tool() -> dict[str, str]:
            raise RuntimeError("backend timeout")

        out = await run_parallel_readonly_tools(
            [
                ("CENTER_INFO_AGENT", "search_center_locations", {"b": 1}, ok_tool),
                ("CENTER_INFO_AGENT", "search_center_facilities", {"b": 1}, fail_tool),
            ],
            budget=budget,
        )
        assert out["search_center_locations:0"] == {"ok": "yes"}
        assert "error" in out["search_center_facilities:1"]

    asyncio.run(_run())


def test_conditional_agent_authored_a2ui() -> None:
    async def _run() -> None:
        provider = compose_instruction("BASE")
        ctx_text = SimpleNamespace(
            state={"a2ui:enabled": True, "a2ui:presentation_mode": "TEXT"}
        )
        ctx_gen = SimpleNamespace(
            state={"a2ui:enabled": True, "a2ui:presentation_mode": "GENERATIVE_UI"}
        )

        assert await provider(ctx_text) == "BASE"
        gen_prompt = await provider(ctx_gen)
        assert len(gen_prompt) > len("BASE") + 1000
        assert (
            compact_a2ui_instruction(
                ("markdown", "section", "stack", "comparison_table")
            )
            in gen_prompt
        )
        assert "- upload:" not in gen_prompt

        pres = decide_presentation_mode(a2ui_enabled=True, custom_ui_requested=True)
        assert pres.mode == PresentationMode.GENERATIVE_UI
        assert (
            decide_presentation_mode(a2ui_enabled=False).mode == PresentationMode.TEXT
        )

    asyncio.run(_run())
