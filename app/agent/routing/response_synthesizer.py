"""Synthesize multi-branch outcomes, delegating to UnifiedResponseComposer when active."""

from __future__ import annotations

import json
from typing import Any

from google.adk.models.llm_request import LlmRequest
from google.genai import types

from app.agent.adk.model_factory import create_model
from app.agent.orchestration.execution_budget import current_execution_budget
from app.agent.orchestration.response_composer import (
    ComposerInput,
    DomainBranchResult,
    UnifiedResponseComposer,
)
from app.agent.routing.execution_plan import AgentOutcome
from app.core.observability import observe_span, set_span_output
from app.generative_ui.action_registry import action_registry
from app.generative_ui.invocation_context import current_presentation_invocation
from app.generative_ui.presentation_policy import evaluate_presentation_eligibility


async def synthesize_parallel_response(
    *,
    user_message: str,
    outcomes: list[AgentOutcome],
    fallback: str,
    conversation_context: list[dict[str, Any]] | None = None,
) -> str:
    successful = [outcome for outcome in outcomes if outcome.status == "SUCCESS"]
    invocation = current_presentation_invocation()
    budget = current_execution_budget.get()

    if invocation is not None:
        datasets = invocation.dataset_registry.list_available_datasets()
        if len(successful) >= 2 or (
            datasets and invocation.a2ui_enabled and invocation.preference != "TEXT_ONLY"
        ):
            eligibility = evaluate_presentation_eligibility(
                a2ui_enabled=invocation.a2ui_enabled,
                preference=invocation.preference,
                client_capabilities=invocation.capabilities,
                available_dataset_refs=[d["datasetRef"] for d in datasets],
                available_action_refs=list(action_registry.action_ids()),
            )
            composer = UnifiedResponseComposer()
            composer_input = ComposerInput(
                userMessage=user_message,
                conversationContext=conversation_context or [],
                domainResults=[
                    DomainBranchResult(
                        agentId=o.agent_id,
                        status=o.status,
                        content=o.content,
                        error=o.error,
                    )
                    for o in outcomes
                ],
                datasets=datasets,
                presentationEligibility=eligibility,
            )
            result = await composer.compose(
                composer_input,
                budget=budget,
                deadline=budget.request_deadline if budget else None,
            )
            invocation.composer_state = result
            return result.full_text_answer or fallback

    if len(successful) < 2:
        if budget is not None:
            await budget.release_reservation("final_response")
        return fallback

    if budget:
        allowed, _ = await budget.acquire_llm_call(
            "parallel_response_synthesis", reservation="final_response"
        )
        if not allowed:
            return fallback

    prompt = (
        "Synthesize one concise, grounded Vietnamese answer from the domain branch "
        "results. Preserve uncertainty and do not invent facts. Remove repetition.\n\n"
        f"User request:\n{user_message}\n\n"
        f"Branch results:\n{json.dumps([{'agent': o.agent_id, 'content': o.content} for o in successful], ensure_ascii=False)}"
    )
    with observe_span(
        "response.synthesis",
        as_type="generation",
        attributes={"branch_count": len(successful)},
    ) as span:
        chunks: list[str] = []
        request = LlmRequest(
            contents=[types.Content(role="user", parts=[types.Part(text=prompt)])]
        )
        try:
            async for response in create_model().generate_content_async(
                request, stream=False
            ):
                content = response.content
                for part in getattr(content, "parts", None) or []:
                    if isinstance(getattr(part, "text", None), str):
                        chunks.append(part.text)
        except Exception as exc:  # noqa: BLE001 - deterministic aggregation remains valid
            set_span_output(span, {"fallback": True, "error": type(exc).__name__})
            return fallback
        result_text = "".join(chunks).strip() or fallback
        set_span_output(
            span, {"fallback": result_text == fallback, "length": len(result_text)}
        )
        return result_text


__all__ = ["synthesize_parallel_response"]
