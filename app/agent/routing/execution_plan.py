"""Dependency-aware scheduler for isolated agent invocations.

The caller must supply a runner that creates an independent session/context for
 each invocation. Results are never applied to the parent session here.
"""
import asyncio
import time
from dataclasses import dataclass, field
from typing import Awaitable, Callable, Literal


@dataclass(frozen=True)
class AgentOutcome:
    agent_id: str
    status: Literal["SUCCESS", "FAILED", "TIMEOUT", "SKIPPED"]
    content: str = ""
    error: str | None = None
    duration_ms: float = 0


@dataclass(frozen=True)
class ExecutionPlan:
    targets: tuple[str, ...]
    dependencies: dict[str, tuple[str, ...]] = field(default_factory=dict)
    max_concurrency: int = 3
    agent_timeout: float = 90
    deadline: float = 120

    def validate(self) -> None:
        targets = set(self.targets)
        if len(targets) != len(self.targets) or self.max_concurrency < 1 or self.agent_timeout <= 0 or self.deadline <= 0:
            raise ValueError("Invalid execution plan")
        if set(self.dependencies) - targets or any(set(deps) - targets for deps in self.dependencies.values()):
            raise ValueError("Unknown dependency")
        remaining = set(targets)
        while remaining:
            ready = {t for t in remaining if not (set(self.dependencies.get(t, ())) & remaining)}
            if not ready:
                raise ValueError("Cyclic dependencies")
            remaining -= ready


async def execute_plan(plan: ExecutionPlan, run: Callable[[str, dict[str, AgentOutcome]], Awaitable[str]]) -> list[AgentOutcome]:
    plan.validate()
    semaphore = asyncio.Semaphore(plan.max_concurrency)
    tasks: dict[str, asyncio.Task[AgentOutcome]] = {}

    async def execute(target: str) -> AgentOutcome:
        deps = {dep: await tasks[dep] for dep in plan.dependencies.get(target, ())}
        if any(outcome.status != "SUCCESS" for outcome in deps.values()):
            return AgentOutcome(target, "SKIPPED", error="Dependency failed")
        async with semaphore:
            start = time.monotonic()
            try:
                content = await asyncio.wait_for(run(target, deps), timeout=plan.agent_timeout)
                return AgentOutcome(target, "SUCCESS", content=content, duration_ms=(time.monotonic()-start)*1000)
            except TimeoutError:
                return AgentOutcome(target, "TIMEOUT", error="Agent timed out", duration_ms=(time.monotonic()-start)*1000)
            except Exception as exc:
                return AgentOutcome(target, "FAILED", error=type(exc).__name__, duration_ms=(time.monotonic()-start)*1000)

    # Coroutine bodies start only after this loop yields to the event loop.
    for target in plan.targets:
        tasks[target] = asyncio.create_task(execute(target))
    try:
        async with asyncio.timeout(plan.deadline):
            return list(await asyncio.gather(*(tasks[target] for target in plan.targets)))
    except TimeoutError:
        for task in tasks.values():
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks.values(), return_exceptions=True)
        return [task.result() if not task.cancelled() and task.exception() is None else AgentOutcome(target, "TIMEOUT", error="Request deadline exceeded") for target, task in tasks.items()]
    except BaseException:
        for task in tasks.values():
            task.cancel()
        await asyncio.gather(*tasks.values(), return_exceptions=True)
        raise
