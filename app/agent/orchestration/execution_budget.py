"""Request-scoped execution budget, loop guard, and token telemetry."""

from __future__ import annotations

import asyncio
import json
import time
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class BudgetLimits:
    """Configurable per-request execution limits."""

    max_llm_calls: int = 6
    max_tool_calls: int = 12
    max_skill_search_calls: int = 2
    max_identical_tool_calls: int = 1
    max_agent_concurrency: int = 3
    max_tool_concurrency: int = 4
    max_agent_llm_calls: int = 6
    deadline_seconds: float = 90.0
    max_calls_per_tool: int = 6


@dataclass
class TokenBreakdown:
    """Normalized per-LLM-call token breakdown."""

    agent_id: str
    llm_call_index: int
    input_tokens: int = 0
    output_tokens: int = 0
    reasoning_tokens: int = 0
    cached_input_tokens: int = 0
    context_breakdown: dict[str, int] = field(default_factory=dict)


def canonicalize_tool_args(args: dict[str, Any] | None) -> str:
    """Produce a deterministic string key for tool arguments."""
    if not args:
        return "{}"
    return json.dumps(args, sort_keys=True, ensure_ascii=False, default=str)


class ExecutionBudget:
    """Concurrency-safe per-request budget, loop guard, and read-only result cache."""

    def __init__(
        self, limits: BudgetLimits | None = None, *, tenant_id: str = ""
    ) -> None:
        self.limits = limits or BudgetLimits()
        self.tenant_id = tenant_id
        self._lock = asyncio.Lock()
        self.llm_calls = 0
        self.tool_calls = 0
        self.skill_search_calls = 0
        self.skill_load_calls = 0
        self.skill_activation_count = 0
        self.exhausted = False
        self.exhaustion_reason: str | None = None
        self._tool_call_counts: dict[tuple[str, str, str], int] = {}
        self._readonly_cache: dict[tuple[str, str, str], Any] = {}
        self._loaded_skills: set[tuple[str, str]] = set()
        self.token_records: list[TokenBreakdown] = []
        self.deadline = time.monotonic() + self.limits.deadline_seconds
        self._agent_llm_calls: dict[str, int] = {}
        self._calls_per_tool: dict[tuple[str, str], int] = {}
        self.invocation_id = ""
        self.execution_path = "AGENTIC_PATH"

    async def acquire_llm_call(self, agent_id: str = "") -> tuple[bool, str | None]:
        """Reserve one LLM call slot; returns (allowed, reason_code)."""
        async with self._lock:
            if (
                time.monotonic() >= self.deadline
                or self.llm_calls >= self.limits.max_llm_calls
                or self._agent_llm_calls.get(agent_id, 0)
                >= self.limits.max_agent_llm_calls
            ):
                self.exhausted = True
                self.exhaustion_reason = "EXECUTION_BUDGET_EXHAUSTED"
                return False, self.exhaustion_reason
            self.llm_calls += 1
            self._agent_llm_calls[agent_id] = self._agent_llm_calls.get(agent_id, 0) + 1
            return True, None

    async def check_and_record_tool_call(
        self,
        *,
        agent_id: str,
        tool_name: str,
        args: dict[str, Any] | None,
        read_only: bool = True,
    ) -> tuple[bool, str | None, Any | None]:
        """Check tool budget & duplicate calls. Returns (allowed, signal, cached_result)."""
        canon = canonicalize_tool_args(args)
        key = (agent_id, tool_name, canon)
        cache_key = (self.tenant_id, tool_name, canon)

        async with self._lock:
            if time.monotonic() >= self.deadline:
                self.exhausted = True
                self.exhaustion_reason = "EXECUTION_DEADLINE_EXCEEDED"
                return False, self.exhaustion_reason, None
            if tool_name == "search_skills":
                if self.skill_search_calls >= self.limits.max_skill_search_calls:
                    return False, "SKILL_DISCOVERY_BUDGET_EXHAUSTED", None
                self.skill_search_calls += 1

            if tool_name == "load_skill":
                skill_name = str(
                    (args or {}).get("skill_name") or (args or {}).get("name") or ""
                )
                skill_key = (agent_id, skill_name)
                if skill_name and skill_key in self._loaded_skills:
                    return False, "DUPLICATE_SKILL_LOAD_BLOCKED", None
                if skill_name:
                    self._loaded_skills.add(skill_key)
                self.skill_load_calls += 1

            if self.tool_calls >= self.limits.max_tool_calls:
                self.exhausted = True
                self.exhaustion_reason = "EXECUTION_BUDGET_EXHAUSTED"
                return False, self.exhaustion_reason, None

            prev_count = self._tool_call_counts.get(key, 0)
            if prev_count >= self.limits.max_identical_tool_calls:
                if read_only and cache_key in self._readonly_cache:
                    return (
                        False,
                        "DUPLICATE_TOOL_REUSED",
                        self._readonly_cache[cache_key],
                    )
                return False, "DUPLICATE_TOOL_BLOCKED", None

            tool_key = (agent_id, tool_name)
            if self._calls_per_tool.get(tool_key, 0) >= self.limits.max_calls_per_tool:
                return False, "TOOL_BUDGET_EXHAUSTED", None

            self.tool_calls += 1
            self._calls_per_tool[tool_key] = self._calls_per_tool.get(tool_key, 0) + 1
            self._tool_call_counts[key] = prev_count + 1
            return True, None, None

    async def store_readonly_result(
        self,
        *,
        tool_name: str,
        args: dict[str, Any] | None,
        result: Any,
    ) -> None:
        """Cache a read-only tool result scoped to tenant + request."""
        canon = canonicalize_tool_args(args)
        cache_key = (self.tenant_id, tool_name, canon)
        async with self._lock:
            self._readonly_cache[cache_key] = result

    async def record_tokens(self, record: TokenBreakdown) -> None:
        async with self._lock:
            self.token_records.append(record)

    def summary(self) -> dict[str, Any]:
        """Aggregate telemetry for observability."""
        total_in = sum(r.input_tokens for r in self.token_records)
        total_out = sum(r.output_tokens for r in self.token_records)
        total_cached = sum(r.cached_input_tokens for r in self.token_records)
        return {
            "llm_call_count": self.llm_calls,
            "tool_call_count": self.tool_calls,
            "skill_load_count": self.skill_load_calls,
            "skill_activation_count": self.skill_activation_count,
            "skill_search_count": self.skill_search_calls,
            "input_tokens": total_in,
            "output_tokens": total_out,
            "cached_tokens": total_cached,
            "budget_exhausted": self.exhausted,
            "exhaustion_reason": self.exhaustion_reason,
        }


__all__ = [
    "BudgetLimits",
    "ExecutionBudget",
    "TokenBreakdown",
    "canonicalize_tool_args",
]

# Inherited by asyncio tasks, never shared between concurrent invocations.
current_execution_budget: ContextVar[ExecutionBudget | None] = ContextVar(
    "current_execution_budget",
    default=None,
)
