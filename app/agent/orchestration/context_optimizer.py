"""Tool result field projection, evidence normalization, and parallel execution."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any
import re

from app.agent.orchestration.execution_budget import ExecutionBudget

_INTERNAL_STRIP_FIELDS = frozenset(
    {
        "createdAt",
        "updatedAt",
        "deletedAt",
        "internalStatus",
        "internalMetadata",
        "auditLog",
        "rawPayload",
    }
)


def project_tool_result(
    payload: Any,
    *,
    keep_fields: set[str] | None = None,
) -> Any:
    """Strip internal/audit fields from model-facing tool results while preserving IDs."""
    if isinstance(payload, list):
        return [project_tool_result(item, keep_fields=keep_fields) for item in payload]
    if not isinstance(payload, dict):
        return payload

    projected: dict[str, Any] = {}
    for k, v in payload.items():
        if k in _INTERNAL_STRIP_FIELDS:
            continue
        if (
            keep_fields is not None
            and k not in keep_fields
            and k not in {"id", "entity_id", "name"}
        ):
            continue
        projected[k] = (
            project_tool_result(v, keep_fields=keep_fields)
            if isinstance(v, (dict, list))
            else v
        )
    # Exact public fact/passage duplicates share a canonical statement. Citations
    # are merged; different subjects, scopes and effective notes stay distinct.
    facts = projected.get("facts")
    passages = projected.get("passages")
    if isinstance(facts, list) and isinstance(passages, list):
        retained = []
        for passage in passages:
            if not isinstance(passage, dict):
                retained.append(passage)
                continue
            text = re.sub(r"\s+", " ", str(passage.get("content", ""))).strip()
            match = next(
                (
                    fact
                    for fact in facts
                    if isinstance(fact, dict)
                    and text
                    and text
                    == re.sub(r"\s+", " ", str(fact.get("statement", ""))).strip()
                    and all(
                        passage.get(k) == fact.get(k)
                        for k in (
                            "entity_id",
                            "entity_type",
                            "scopeKey",
                            "effectiveDate",
                        )
                    )
                    and (
                        not passage.get("currentness_note")
                        or passage.get("currentness_note")
                        == fact.get("currentness_note")
                    )
                ),
                None,
            )
            if match is None:
                retained.append(passage)
            elif passage.get("citation"):
                match["citation_ids"] = sorted(
                    set([*match.get("citation_ids", []), passage["citation"]])
                )
        projected["passages"] = retained
    return projected


def normalize_evidence(
    *,
    source: str,
    entity_type: str,
    entity_id: str,
    facts: dict[str, Any],
) -> dict[str, Any]:
    """Normalize evidence from Business API or GraphRAG with provenance."""
    return {
        "source": source,
        "entity_type": entity_type,
        "entity_id": entity_id,
        "facts": project_tool_result(facts),
    }


async def run_parallel_readonly_tools(
    tasks: list[tuple[str, str, dict[str, Any], Callable[[], Awaitable[Any]]]],
    *,
    budget: ExecutionBudget,
    max_concurrency: int = 4,
) -> dict[str, Any]:
    """Execute independent read-only tool calls in parallel under ExecutionBudget."""
    sem = asyncio.Semaphore(max(1, max_concurrency))
    results: dict[str, Any] = {}

    async def _run_one(
        key: str,
        agent_id: str,
        tool_name: str,
        args: dict[str, Any],
        fn: Callable[[], Awaitable[Any]],
    ) -> None:
        allowed, signal, cached = await budget.check_and_record_tool_call(
            agent_id=agent_id,
            tool_name=tool_name,
            args=args,
            read_only=True,
        )
        if not allowed:
            results[key] = (
                cached if signal == "DUPLICATE_TOOL_REUSED" else {"signal": signal}
            )
            return

        async with sem:
            try:
                res = await fn()
                await budget.store_readonly_result(
                    tool_name=tool_name, args=args, result=res
                )
                results[key] = res
            except Exception as exc:  # noqa: BLE001 - isolate branch failure
                results[key] = {"error": str(exc)}

    await asyncio.gather(
        *(
            _run_one(f"{tool_name}:{idx}", agent_id, tool_name, args, fn)
            for idx, (agent_id, tool_name, args, fn) in enumerate(tasks)
        )
    )
    return results


__all__ = [
    "normalize_evidence",
    "project_tool_result",
    "run_parallel_readonly_tools",
]
