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


class RequestDeadline:
    """Monotonic deadline tracker with configurable margin checks."""

    def __init__(self, deadline_monotonic: float) -> None:
        self._deadline = deadline_monotonic

    @property
    def deadline_monotonic(self) -> float:
        return self._deadline

    def remaining_seconds(self) -> float:
        return max(0.0, self._deadline - time.monotonic())

    def has_remaining_time(self, min_seconds: float = 0.0) -> bool:
        return (self._deadline - time.monotonic()) > max(0.0, min_seconds)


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
        self._resource_cache: dict[str, Any] = {}
        self._tool_result_fingerprints: dict[tuple[str, str], str] = {}
        self._saturated_tools: set[tuple[str, str]] = set()
        self._loaded_skills: set[tuple[str, str]] = set()
        self.token_records: list[TokenBreakdown] = []
        self.deadline = time.monotonic() + self.limits.deadline_seconds
        self.request_deadline = RequestDeadline(self.deadline)
        self._agent_llm_calls: dict[str, int] = {}
        self._calls_per_tool: dict[tuple[str, str], int] = {}
        self._reservations: dict[str, int] = {}
        self.invocation_id = ""
        self.execution_path = "AGENTIC_PATH"

    @property
    def total_calls(self) -> int:
        return self.limits.max_llm_calls

    @property
    def used_calls(self) -> int:
        return self.llm_calls

    @property
    def reserved_calls(self) -> int:
        return sum(self._reservations.values())

    def remaining_calls(self) -> int:
        return max(0, self.limits.max_llm_calls - self.llm_calls)

    def available_unreserved_calls(self) -> int:
        return max(
            0, self.limits.max_llm_calls - self.llm_calls - self.reserved_calls
        )

    def has_remaining_time(self, min_seconds: float = 0.0) -> bool:
        return self.request_deadline.has_remaining_time(min_seconds)

    async def reserve(self, purpose: str, calls: int = 1) -> bool:
        """Atomically reserve LLM call capacity for a named purpose (e.g. final_response)."""
        if calls <= 0 or not purpose:
            return False
        async with self._lock:
            if not self.request_deadline.has_remaining_time():
                return False
            available = (
                self.limits.max_llm_calls - self.llm_calls - self.reserved_calls
            )
            if calls > available:
                return False
            self._reservations[purpose] = self._reservations.get(purpose, 0) + calls
            return True

    async def release_reservation(self, purpose: str) -> None:
        """Release any unused reserved slots for a purpose back to the shared pool."""
        async with self._lock:
            self._reservations.pop(purpose, None)

    async def acquire_llm_call(
        self,
        purpose: str = "",
        *,
        reservation: str | None = None,
    ) -> tuple[bool, str | None]:
        """Acquire one LLM call slot; returns (allowed, reason_code)."""
        agent_id = purpose
        async with self._lock:
            if not self.request_deadline.has_remaining_time():
                self.exhausted = True
                self.exhaustion_reason = "EXECUTION_DEADLINE_EXCEEDED"
                return False, self.exhaustion_reason

            if self._agent_llm_calls.get(agent_id, 0) >= self.limits.max_agent_llm_calls:
                self.exhausted = True
                self.exhaustion_reason = "EXECUTION_BUDGET_EXHAUSTED"
                return False, self.exhaustion_reason

            if reservation and self._reservations.get(reservation, 0) > 0:
                if self.llm_calls >= self.limits.max_llm_calls:
                    self.exhausted = True
                    self.exhaustion_reason = "EXECUTION_BUDGET_EXHAUSTED"
                    return False, self.exhaustion_reason
                remaining_res = self._reservations[reservation] - 1
                if remaining_res > 0:
                    self._reservations[reservation] = remaining_res
                else:
                    self._reservations.pop(reservation, None)
                self.llm_calls += 1
                self._agent_llm_calls[agent_id] = (
                    self._agent_llm_calls.get(agent_id, 0) + 1
                )
                return True, None

            unreserved = (
                self.limits.max_llm_calls - self.llm_calls - self.reserved_calls
            )
            if unreserved <= 0:
                self.exhausted = True
                self.exhaustion_reason = "EXECUTION_BUDGET_EXHAUSTED"
                return False, self.exhaustion_reason

            self.llm_calls += 1
            self._agent_llm_calls[agent_id] = self._agent_llm_calls.get(agent_id, 0) + 1
            return True, None

    def snapshot(self) -> dict[str, Any]:
        """Return instantaneous budget counters including reservations."""
        return {
            "total_calls": self.total_calls,
            "used_calls": self.used_calls,
            "reserved_calls": self.reserved_calls,
            "available_unreserved_calls": self.available_unreserved_calls(),
            "remaining_calls": self.remaining_calls(),
            "reservations": dict(self._reservations),
            "remaining_seconds": round(self.request_deadline.remaining_seconds(), 3),
        }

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
            tool_key = (agent_id, tool_name)
            if read_only and tool_key in self._saturated_tools:
                cached = next(
                    (
                        value
                        for (tenant, cached_tool, _), value in self._readonly_cache.items()
                        if tenant == self.tenant_id and cached_tool == tool_name
                    ),
                    None,
                )
                return False, "NO_NEW_EVIDENCE_REUSED", cached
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

            if self._calls_per_tool.get(tool_key, 0) >= self.limits.max_calls_per_tool:
                return False, "TOOL_BUDGET_EXHAUSTED", None

            self.tool_calls += 1
            self._calls_per_tool[tool_key] = self._calls_per_tool.get(tool_key, 0) + 1
            self._tool_call_counts[key] = prev_count + 1
            return True, None, None

    async def record_tool_result_fingerprint(
        self, *, agent_id: str, tool_name: str, fingerprint: str
    ) -> bool:
        """Record evidence progress; return False when a read tool added no new evidence."""
        key = (agent_id, tool_name)
        async with self._lock:
            previous = self._tool_result_fingerprints.get(key)
            self._tool_result_fingerprints[key] = fingerprint
            if previous == fingerprint:
                self._saturated_tools.add(key)
                return False
            return True

    async def get_resource_cache(self, key: str) -> tuple[bool, Any]:
        """Read invocation-scoped transport data without leaking across requests."""
        async with self._lock:
            if key not in self._resource_cache:
                return False, None
            return True, self._resource_cache[key]

    async def store_resource_cache(self, key: str, value: Any) -> None:
        async with self._lock:
            self._resource_cache[key] = value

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
            "reserved_llm_calls": self.reserved_calls,
            "available_unreserved_calls": self.available_unreserved_calls(),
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
    "RequestDeadline",
    "TokenBreakdown",
    "canonicalize_tool_args",
    "current_execution_budget",
]

# Inherited by asyncio tasks, never shared between concurrent invocations.
current_execution_budget: ContextVar[ExecutionBudget | None] = ContextVar(
    "current_execution_budget",
    default=None,
)
