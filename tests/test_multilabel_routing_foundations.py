from unittest.mock import Mock

import pytest

from app.agent.routing.criteria_registry import AGENTS
from app.agent.routing.multi_label_clef import infer_scores
from app.agent.routing.multi_label_policy import select_routes
from app.agent.routing.multi_label_schema import ClefScores, FallbackSelection
from app.core.tenant_context import TrustedTenantContext


def scores(**overrides):
    values = {agent: 0.01 for agent in AGENTS}
    values.update(overrides)
    return ClefScores(scores=values, meaningful=0.98, clarification_score=0.01)


def test_policy_multiple_and_authorization():
    guest = TrustedTenantContext(tenant_id="t", user_id="u")
    result, fallback, rejected = select_routes(scores(TUITION_AGENT=.95, TRAINING_AGENT=.9, INGESTION_AGENT=.9), guest)
    assert set(result.targets) == {"TUITION_AGENT", "TRAINING_AGENT"}
    assert not fallback
    assert rejected == {"INGESTION_AGENT": "unauthorized"}
    admin = guest.model_copy(update={"roles": ("ADMIN",)})
    result, _, _ = select_routes(scores(INGESTION_AGENT=.9), admin)
    assert result.targets == ["INGESTION_AGENT"]


def test_no_route_and_uncertainty():
    result, fallback, _ = select_routes(scores(), None)
    assert result.targets == [] and fallback
    _, fallback, _ = select_routes(scores(TUITION_AGENT=.45), None)
    assert fallback


@pytest.mark.parametrize("bad", [float('nan'), float('inf'), -1., 1.1])
def test_invalid_score(bad):
    with pytest.raises(ValueError):
        scores(TUITION_AGENT=bad)


def test_fallback_rejects_unknown():
    with pytest.raises(ValueError):
        FallbackSelection(targets=["FAKE"], needs_clarification=False, reason="")


def test_one_request_with_all_questions(monkeypatch):
    from app.agent.routing import multi_label_clef as module
    from app.agent.routing.criteria_registry import TASK_CRITERIA
    monkeypatch.setattr(module.settings, "CLOUDFLARE_ACCOUNT_ID", "account")
    monkeypatch.setattr(module.settings, "CLOUDFLARE_AUTH_TOKEN", "token")
    answers = {key: {"type": "noul", "noul": .9} for key in [*AGENTS, *TASK_CRITERIA, "meaningful", "ASK_CLARIFICATION"]}
    response = Mock(status_code=200)
    response.json.return_value = {"success": True, "result": {"model": "clef", "answers": answers}}
    post = Mock(return_value=response)
    monkeypatch.setattr(module.requests, "post", post)
    result = infer_scores("test", [])
    assert len(result.scores) == len(AGENTS)
    assert post.call_count == 1
    assert set(post.call_args.kwargs["json"]["questions"]) == set(answers)
    assert all(q["type"] == "noul" for q in post.call_args.kwargs["json"]["questions"].values())
    del answers["TUITION_AGENT"]
    with pytest.raises(ValueError):
        infer_scores("test", [])


def test_scheduler_parallel_dependencies_and_partial_failure():
    import asyncio
    from app.agent.routing.execution_plan import ExecutionPlan, execute_plan

    async def scenario():
        started = set()
        both = asyncio.Event()
        completed = set()
        async def run(target, deps):
            if target in {"a", "b"}:
                started.add(target)
                if len(started) == 2:
                    both.set()
                await asyncio.wait_for(both.wait(), 1)
            if target == "c":
                assert "a" in completed and "a" in deps
            if target == "b":
                raise RuntimeError("failure")
            completed.add(target)
            return target
        result = await execute_plan(ExecutionPlan(("a", "b", "c"), {"c": ("a",)}, 2), run)
        assert [r.status for r in result] == ["SUCCESS", "FAILED", "SUCCESS"]
    asyncio.run(scenario())


def test_scheduler_cancellation_and_cycles():
    import asyncio
    from app.agent.routing.execution_plan import ExecutionPlan, execute_plan

    async def scenario():
        entered = asyncio.Event()
        cancelled = asyncio.Event()
        async def run(target, deps):
            try:
                entered.set()
                await asyncio.Event().wait()
            finally:
                cancelled.set()
        task = asyncio.create_task(execute_plan(ExecutionPlan(("a",)), run))
        await entered.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert cancelled.is_set()
        with pytest.raises(ValueError):
            await execute_plan(ExecutionPlan(("a", "b"), {"a": ("b",), "b": ("a",)}), run)
    asyncio.run(scenario())
