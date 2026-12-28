"""Hybrid Root: Multi-label CLEF first, structured LLM fallback, and parallel execution."""

import asyncio
import hashlib
import logging
import os
import sys
import time
from collections.abc import AsyncGenerator
from contextlib import aclosing
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

from google.adk.agents import BaseAgent, InvocationContext, RunConfig
from google.adk.events import Event, EventActions
from google.adk.sessions import InMemorySessionService
from google.genai import types

from app.agent.orchestration.execution_budget import (
    BudgetLimits,
    ExecutionBudget,
    current_execution_budget,
)
from app.agent.routing.criteria_registry import AGENTS
from app.agent.routing.execution_plan import AgentOutcome, ExecutionPlan, execute_plan
from app.agent.routing.multi_label_clef import infer_scores
from app.agent.routing.multi_label_fallback import route_with_llm_fallback
from app.agent.routing.multi_label_policy import Thresholds, select_routes
from app.agent.routing.multi_label_schema import MultiRoutingResult
from app.agent.routing.response_aggregator import aggregate_outcomes
from app.core.config import settings
from app.core.latency import measure_step
from app.core.observability import observe_span, set_span_output
from app.core.tenant_context import get_current_tenant_context
from app.generative_ui.compiler import constrain_agent_response
from app.generative_ui.invocation_context import current_presentation_invocation
from app.generative_ui.interactions.runtime import consume_domain_output
from app.generative_ui.presentation_policy import evaluate_presentation_eligibility, filter_relevant_datasets
from app.utils.ingestion_logger import write_raw_trace

logger = logging.getLogger(__name__)

FALLBACK_AGENT = "llm_fallback_router"

_CLARIFICATION_TEXT = (
    "Mình chưa rõ bạn đang cần hỗ trợ về thông tin nào "
    "(học phí, lịch tập, tư vấn lớp học hay thông tin cơ sở). "
    "Bạn có thể chia sẻ cụ thể hơn để mình hỗ trợ chính xác nhé!"
)


def extract_message(ctx: InvocationContext) -> str:
    if not ctx.user_content:
        return ""

    return " ".join(
        part.text for part in (ctx.user_content.parts or []) if part.text
    ).strip()


def extract_history(ctx: InvocationContext) -> list[dict]:
    history = []

    for event in ctx.session.events[-12:]:
        if not event.content or not event.content.parts:
            continue

        if event.author == "user":
            role = "user"
        elif event.content.role == "model":
            role = "assistant"
        else:
            continue

        message = " ".join(
            part.text for part in event.content.parts if part.text
        ).strip()

        if message:
            history.append(
                {
                    "role": role,
                    "content": message[:1000],
                }
            )

    return history


def _build_thresholds() -> Thresholds:
    return Thresholds(
        meaningful=settings.CLEF_MEANINGFUL_THRESHOLD,
        agent=settings.CLEF_AGENT_THRESHOLD,
        clarification=settings.CLEF_CLARIFICATION_THRESHOLD,
        uncertainty_lower=settings.CLEF_UNCERTAINTY_LOWER_BOUND,
    )


def _extract_event_text(event: Event) -> str:
    if not event.content or not event.content.parts:
        return ""
    return "".join(
        str(part.text)
        for part in event.content.parts
        if not getattr(part, "thought", False) and getattr(part, "text", None)
    ).strip()


class HybridRootAgent(BaseAgent):
    """Điều phối Multi-label CLEF, Routing Policy, Execution Planner và LLM Fallback."""

    def _resolve_target_agent(self, target_name: str) -> BaseAgent | None:
        """Tìm agent đích trong cây sub-agent hoặc trong các AgentTool của fallback router."""
        direct = self.find_agent(target_name)
        if direct is not None:
            return direct

        fallback = self.find_agent(FALLBACK_AGENT)
        for tool in getattr(fallback, "tools", None) or []:
            wrapped_agent = getattr(tool, "agent", None)
            if (
                isinstance(wrapped_agent, BaseAgent)
                and wrapped_agent.name == target_name
            ):
                return wrapped_agent
        return None

    def _resolve_task_scoped_agent(
        self, target_name: str, task_scores: dict[str, float] | None = None
    ) -> BaseAgent | None:
        """Trả về agent với skill/tool được lọc theo CLEF task_scores nếu có."""
        if not task_scores:
            return self._resolve_target_agent(target_name)
        enabled_tasks = {k for k, v in task_scores.items() if v >= 0.5}
        if target_name == "ADMISSION_AGENT":
            from app.agent.domains.admission.agent import create_admission_agent

            return create_admission_agent(enabled_tasks=enabled_tasks)
        if target_name == "TUITION_AGENT":
            from app.agent.domains.tuition.agent import create_tuition_agent

            return create_tuition_agent(enabled_tasks=enabled_tasks)
        if target_name == "TRAINING_AGENT":
            from app.agent.domains.training.agent import create_training_agent

            return create_training_agent(enabled_tasks=enabled_tasks)
        if target_name == "CENTER_INFO_AGENT":
            from app.agent.domains.center_info.agent import create_center_info_agent

            return create_center_info_agent(enabled_tasks=enabled_tasks)
        if target_name == "CHATCHIT_AGENT":
            from app.agent.domains.chatchit.agent import create_chatchit_agent

            return create_chatchit_agent(enabled_tasks=enabled_tasks)
        return self._resolve_target_agent(target_name)

    async def _run_isolated_agent(
        self,
        ctx: InvocationContext,
        target_name: str,
        deps: dict[str, AgentOutcome],
        task_scores: dict[str, float] | None = None,
    ) -> str:
        """Chạy một agent trong InvocationContext cô lập để tránh race condition trên session."""
        target_agent = self._resolve_task_scoped_agent(target_name, task_scores)
        if target_agent is None:
            raise RuntimeError(f"Routing target not found: {target_name}")

        base_text = extract_message(ctx)
        user_content = types.Content(
            role="user",
            parts=[
                types.Part(
                    text=(
                        f"{base_text}\n\nBạn đang xử lý nhánh {target_name}. Chỉ trả lời phần yêu cầu thuộc "
                        "nhiệm vụ của nhánh này; các phần thuộc domain khác đang được nhánh khác xử lý. "
                        "Chỉ dùng các skill và công cụ trong danh mục của nhánh này. "
                        "Nếu thiếu thông tin, nêu rõ phần chưa xác nhận; không tìm skill ngoài domain."
                    )
                )
            ],
        )
        if deps:
            dep_notes = "\n".join(
                f"[{dep_id}]: {outcome.content}"
                for dep_id, outcome in deps.items()
                if outcome.content
            )
            if dep_notes:
                base_text = " ".join(
                    part.text for part in user_content.parts or [] if part.text
                )
                user_content = types.Content(
                    role="user",
                    parts=[
                        types.Part(
                            text=f"{base_text}\n\nThông tin liên quan đã tra cứu:\n{dep_notes}"
                        )
                    ],
                )

        branch_sessions = InMemorySessionService()
        isolated_session = await branch_sessions.create_session(
            app_name=ctx.session.app_name,
            user_id=ctx.session.user_id,
            session_id=f"{ctx.session.id}:{target_name}",
            state=dict(ctx.session.state),
        )
        isolated_session.events = list(ctx.session.events)
        # ADK builds model contents from session events, not only user_content.
        # Rewrite the current user event in this private branch copy so scope
        # and dependency notes actually reach the model; preserve canonical history.
        for index in range(len(isolated_session.events) - 1, -1, -1):
            event = isolated_session.events[index]
            if event.author == "user" and event.invocation_id == ctx.invocation_id:
                isolated_session.events[index] = event.model_copy(
                    update={"content": user_content}
                )
                break
        isolated_session.state["adaptive:branch_scope"] = target_name
        branch_run_config = (
            ctx.run_config.model_copy(
                update={"max_llm_calls": settings.AGENT_MAX_LLM_CALLS}
            )
            if ctx.run_config is not None
            else RunConfig(max_llm_calls=settings.AGENT_MAX_LLM_CALLS)
        )
        branch_ctx = ctx.model_copy(
            update={
                "session": isolated_session,
                "session_service": branch_sessions,
                "branch": f"{ctx.branch}.{target_name}" if ctx.branch else target_name,
                "invocation_id": f"{ctx.invocation_id}:{target_name}",
                "agent": target_agent,
                "user_content": user_content,
                "run_config": branch_run_config,
            }
        )

        chunks: list[str] = []
        try:
            async with aclosing(target_agent.run_async(branch_ctx)) as events:
                async for event in events:
                    # A nested run_async has no Runner consuming its events.
                    # Commit tool responses/state to this branch's private ADK
                    # session, otherwise the next model call sees no progress.
                    await branch_sessions.append_event(isolated_session, event)
                    text = _extract_event_text(event)
                    if text and event.author != "user" and event.is_final_response():
                        chunks.append(text)
        except Exception as exc:
            logger.exception("Isolated agent %s failed", target_name)
            write_raw_trace(
                f"❌ [ISOLATED AGENT ERROR] {target_name}",
                {"error": f"{type(exc).__name__}: {exc}"},
            )
            raise
        invocation = current_presentation_invocation()
        raw = chunks[-1] if chunks and invocation and target_name in invocation.interaction_scopes else "\n".join(chunks).strip()
        return constrain_agent_response(consume_domain_output(raw, target_name, invocation), target_agent)

    async def _route_request(
        self,
        message: str,
        history: list[dict],
    ) -> tuple[MultiRoutingResult, dict[str, str]]:
        tenant_context = get_current_tenant_context()
        if not message:
            return (
                MultiRoutingResult(
                    targets=[],
                    routing_mode="CLARIFICATION",
                    routing_source="CLEF",
                    fallback_reason="empty_message",
                ),
                {},
            )

        try:
            with measure_step("routing.clef.total"):
                scores = await asyncio.to_thread(infer_scores, message, history)
            with observe_span("routing.policy", as_type="chain") as policy_span:
                result, needs_fallback, rejected = select_routes(
                    scores,
                    tenant_context,
                    _build_thresholds(),
                )
                set_span_output(
                    policy_span,
                    {
                        "result": result.model_dump(),
                        "needs_fallback": needs_fallback,
                        "rejected": rejected,
                    },
                )
            if not needs_fallback:
                return result, rejected
            fallback_reason = "uncertain_or_no_route"
        except (OSError, ValueError, TypeError, RuntimeError) as exc:
            logger.warning("Multi-label CLEF failed; using LLM fallback: %s", exc)
            write_raw_trace(
                "⚠️ [HYBRID ROUTER FALLBACK ON CLEF ERROR]",
                {"error": str(exc)},
            )
            fallback_reason = f"clef_error: {exc!s}"

        try:
            return await route_with_llm_fallback(
                message=message,
                history=history,
                tenant_context=tenant_context,
                fallback_reason=fallback_reason,
            )
        except Exception as exc:
            logger.exception("Routing fallback unavailable")
            write_raw_trace("[ROUTING FALLBACK FAILED]", {"reason": type(exc).__name__})
            return MultiRoutingResult(
                targets=[],
                routing_mode="CLARIFICATION",
                routing_source="LLM_FALLBACK",
                fallback_reason="routing_fallback_unavailable",
            ), {}

    async def _run_async_impl(
        self,
        ctx: InvocationContext,
    ) -> AsyncGenerator[Event, None]:
        tenant = get_current_tenant_context()
        budget = ExecutionBudget(
            BudgetLimits(
                max_llm_calls=settings.AGENT_MAX_LLM_CALLS,
                max_tool_calls=settings.AGENT_MAX_TOOL_CALLS,
                max_skill_search_calls=settings.AGENT_MAX_SKILL_SEARCH_CALLS,
                max_identical_tool_calls=settings.AGENT_MAX_IDENTICAL_TOOL_CALLS,
                max_agent_concurrency=settings.AGENT_MAX_CONCURRENCY,
                max_tool_concurrency=settings.TOOL_MAX_CONCURRENCY,
            ),
            tenant_id=tenant.tenant_id if tenant else "",
        )
        token = current_execution_budget.set(budget)
        budget.invocation_id = ctx.invocation_id
        try:
            def _pkg_version(pkg_name: str) -> str:
                try:
                    return version(pkg_name)
                except PackageNotFoundError:
                    return "not-installed"

            runtime = {
                "pid": os.getpid(),
                "python": sys.executable,
                "cwd": os.getcwd(),
                "module": __file__,
                "module_sha256": hashlib.sha256(
                    Path(__file__).read_bytes()
                ).hexdigest(),
                "versions": {
                    name: _pkg_version(name)
                    for name in (
                        "google-adk",
                        "langfuse",
                        "openinference-instrumentation-google-adk",
                    )
                },
                "flags": {
                    name: getattr(settings, name)
                    for name in (
                        "CONDITIONAL_A2UI_ENABLED",
                        "A2UI_GENERATIVE_MODE_ENABLED",
                    )
                },
            }
            write_raw_trace("[RUNTIME ENVIRONMENT]", runtime)
            yield Event(
                author=self.name,
                invocation_id=ctx.invocation_id,
                actions=EventActions(
                    state_delta={
                        "adaptive:result": None,
                        "adaptive:intent": None,
                        "adaptive:execution_path": "AGENTIC_PATH",
                        "adaptive:referenced_branches": [],
                        "adaptive:runtime": runtime,
                        "a2ui:presentation_mode": "TEXT",
                    }
                ),
            )
            with measure_step("request.agentic"):
                async with asyncio.timeout(budget.limits.deadline_seconds):
                    async for event in self._run_routed_impl(ctx):
                        yield event
        except TimeoutError:
            yield Event(
                author=self.name,
                invocation_id=ctx.invocation_id,
                content=types.Content(
                    role="model",
                    parts=[
                        types.Part(
                            text="Mình chưa hoàn tất tra cứu trong thời gian cho phép. Bạn vui lòng thu hẹp yêu cầu nhé."
                        )
                    ],
                ),
            )
        finally:
            summary = budget.summary()
            write_raw_trace("[EXECUTION BUDGET]", summary)
            current_execution_budget.reset(token)
        yield Event(
            author=self.name,
            invocation_id=ctx.invocation_id,
            actions=EventActions(state_delta={"adaptive:telemetry": summary}),
        )

    async def _run_routed_impl(
        self,
        ctx: InvocationContext,
    ) -> AsyncGenerator[Event, None]:
        message = extract_message(ctx)
        history = extract_history(ctx)
        invocation = current_presentation_invocation()
        if invocation is not None:
            invocation.user_messages = [item["content"] for item in history if item["role"] == "user"] + [message]

        write_raw_trace(
            "🧭 [HYBRID ROUTER EVALUATING]",
            {"userMessage": message, "historyCount": len(history)},
        )

        routing_result, rejected = await self._route_request(message, history)

        execution_mode = (
            "NONE"
            if not routing_result.targets
            else "SINGLE"
            if len(routing_result.targets) == 1
            else "PARALLEL"
        )

        write_raw_trace(
            "🚀 [HYBRID ROUTER DECISION]",
            {
                **routing_result.model_dump(),
                "rejected": rejected,
                "execution_mode": execution_mode,
            },
        )

        yield Event(
            author=self.name,
            invocation_id=ctx.invocation_id,
            actions=EventActions(
                state_delta={
                    "routing:last_source": routing_result.routing_source,
                    "routing:last_targets": routing_result.targets,
                    "routing:last_primary_target": routing_result.primary_target,
                    "routing:last_mode": routing_result.routing_mode,
                    "routing:last_execution_mode": execution_mode,
                    "routing:last_task_scores": routing_result.task_scores,
                    "routing:last_reason": routing_result.fallback_reason or "accepted",
                },
            ),
        )

        if not routing_result.targets:
            yield Event(
                author=self.name,
                invocation_id=ctx.invocation_id,
                content=types.Content(
                    role="model",
                    parts=[types.Part(text=_CLARIFICATION_TEXT)],
                ),
            )
            return

        if len(routing_result.targets) == 1:
            target_name = routing_result.targets[0]
            target_agent = self._resolve_task_scoped_agent(
                target_name, routing_result.task_scores
            )
            if target_agent is None:
                raise RuntimeError(f"Routing target not found: {target_name}")
            async with aclosing(target_agent.run_async(ctx)) as events:
                async for event in events:
                    text = _extract_event_text(event)
                    has_tool_parts = bool(
                        event.content
                        and any(
                            getattr(p, "function_call", None) is not None
                            or getattr(p, "function_response", None) is not None
                            for p in (event.content.parts or [])
                        )
                    )
                    if text and event.author != "user":
                        collected_text.append(text)
                    if (
                        invocation is not None
                        and invocation.a2ui_enabled
                        and invocation.preference != "TEXT_ONLY"
                        and text
                        and not has_tool_parts
                        and event.author != "user"
                    ):
                        buffered_text_events.append(event)
                    else:
                        if event.is_final_response() and event.content and event.content.parts:
                            text_parts = [
                                part.text
                                for part in event.content.parts
                                if not getattr(part, "thought", False)
                                and isinstance(getattr(part, "text", None), str)
                                and part.text
                            ]
                            if text_parts:
                                combined = "".join(text_parts)
                                constrained = constrain_agent_response(combined, target_agent)
                                preserved = [
                                    part
                                    for part in event.content.parts
                                    if getattr(part, "thought", False)
                                    or not (isinstance(getattr(part, "text", None), str) and part.text)
                                ]
                                event.content.parts = [*preserved, types.Part(text=constrained)]
                        yield event

            if invocation is not None and invocation.a2ui_enabled and invocation.preference != "TEXT_ONLY":
                raw = collected_text[-1] if collected_text and target_name in invocation.interaction_scopes else "\n".join(collected_text).strip()
                answer = constrain_agent_response(consume_domain_output(raw, target_name, invocation), target_agent)
                collected_text = [answer]
                if target_name in invocation.interaction_outputs:
                    buffered_text_events = [Event(
                        author=target_name, invocation_id=ctx.invocation_id,
                        content=types.Content(role="model", parts=[types.Part(text=answer)]),
                    )]
                datasets = invocation.dataset_registry.list_available_datasets()
                interaction_only = bool(invocation.interaction_outputs) and not filter_relevant_datasets(
                    datasets, user_message=message
                ).relevant_datasets
                if datasets and not interaction_only:
                    budget = current_execution_budget.get()
                    eligibility = evaluate_presentation_eligibility(
                        a2ui_enabled=invocation.a2ui_enabled,
                        preference=invocation.preference,
                        client_capabilities=invocation.capabilities,
                        available_dataset_refs=[d["datasetRef"] for d in datasets],
                        available_action_refs=[],
                    )
                    composer = UnifiedResponseComposer()
                    composer_result = await composer.compose(
                        ComposerInput(
                            userMessage=message,
                            conversationContext=history,
                            domainResults=[
                                DomainBranchResult(
                                    agentId=target_name,
                                    status="SUCCESS",
                                    content="\n".join(collected_text).strip(),
                                )
                            ],
                            datasets=datasets,
                            presentationEligibility=eligibility,
                            preserveDomainAnswer=True,
                        ),
                        budget=budget,
                        deadline=budget.request_deadline if budget else None,
                    )
                    invocation.composer_state = composer_result
                    if composer_result.full_text_answer:
                        yield Event(
                            author=self.name,
                            invocation_id=ctx.invocation_id,
                            content=types.Content(
                                role="model",
                                parts=[types.Part(text=composer_result.full_text_answer)],
                            ),
                        )
                    return

                budget = current_execution_budget.get()
                if budget is not None:
                    await budget.release_reservation("final_response")
                for ev in buffered_text_events:
                    yield ev
            else:
                budget = current_execution_budget.get()
                if budget is not None:
                    await budget.release_reservation("final_response")
            return

        # Multi-agent execution with dependency-aware parallel scheduler.
        targets_tuple = tuple(routing_result.targets)
        target_set = set(targets_tuple)
        dependencies = {
            t: tuple(
                d for d in getattr(AGENTS[t], "dependencies", ()) if d in target_set
            )
            for t in targets_tuple
            if any(d in target_set for d in getattr(AGENTS[t], "dependencies", ()))
        }
        plan = ExecutionPlan(
            targets=targets_tuple,
            dependencies=dependencies,
            max_concurrency=settings.AGENT_MAX_CONCURRENCY,
        )

        with observe_span("execution.planning", as_type="chain") as plan_span:
            set_span_output(
                plan_span,
                {
                    "targets": list(plan.targets),
                    "dependencies": {k: list(v) for k, v in plan.dependencies.items()},
                    "max_concurrency": plan.max_concurrency,
                },
            )

        wall_start = time.monotonic()

        with observe_span("agents.parallel_execution", as_type="chain") as exec_span:
            outcomes = await execute_plan(
                plan,
                lambda target, deps: self._run_isolated_agent(
                    ctx, target, deps, routing_result.task_scores
                ),
            )
            wall_ms = (time.monotonic() - wall_start) * 1000
            set_span_output(
                exec_span,
                {
                    "wall_clock_ms": wall_ms,
                    "outcomes": [
                        {
                            "agent_id": o.agent_id,
                            "status": o.status,
                            "duration_ms": o.duration_ms,
                            "error": o.error,
                        }
                        for o in outcomes
                    ],
                },
            )

        aggregated = aggregate_outcomes(outcomes, wall_clock_ms=wall_ms)
        write_raw_trace(
            "📦 [PARALLEL AGGREGATION]",
            {
                "status": aggregated.status,
                "succeeded": aggregated.succeeded_agents,
                "failed": aggregated.failed_agents,
                "wall_ms": wall_ms,
            },
        )
        yield Event(
            author=self.name,
            invocation_id=ctx.invocation_id,
            content=types.Content(
                role="model",
                parts=[types.Part(text=aggregated.content)],
            ),
        )
