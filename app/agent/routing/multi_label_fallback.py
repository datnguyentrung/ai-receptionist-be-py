"""Multi-label LLM fallback router with strict schema and authorization enforcement."""

import json
import logging
from typing import Iterable

from google.genai import Client, types

from app.agent.routing.criteria_registry import AGENTS
from app.agent.routing.multi_label_policy import is_authorized
from app.agent.routing.multi_label_schema import FallbackSelection, MultiRoutingResult
from app.core.config import settings
from app.core.observability import observe_span, set_span_output
from app.core.tenant_context import TrustedTenantContext
from app.agent.orchestration.execution_budget import (
    current_execution_budget,
    TokenBreakdown,
)

logger = logging.getLogger(__name__)

_FALLBACK_SYSTEM_PROMPT = """Bạn là bộ định tuyến đa nhãn (multi-label router) cho trợ lý ảo học viện Taekwondo.
Nhiệm vụ: Chọn 0, 1 hoặc nhiều Agent phù hợp nhất để trả lời yêu cầu của người dùng.

Danh sách Agent hợp lệ:
{agent_descriptions}

Quy tắc:
- Chỉ chọn các Agent thực sự cần thiết để trả lời yêu cầu.
- Có thể chọn nhiều Agent nếu câu hỏi có nhiều ý định độc lập (ví dụ: hỏi cả học phí và lịch tập).
- Không chọn CHATCHIT_AGENT nếu người dùng có ý định nghiệp vụ rõ ràng kèm lời chào.
- Nếu không xác định được domain nghiệp vụ và cần hỏi lại người dùng, đặt needs_clarification=true và targets=[].
- Chỉ trả về JSON hợp lệ theo schema FallbackSelection."""


def _build_agent_descriptions() -> str:
    return "\n".join(
        f"- {agent_id}: {criteria.instructions}"
        for agent_id, criteria in AGENTS.items()
    )


def _format_history(history: Iterable[dict]) -> str:
    lines = []
    for item in list(history)[-6:]:
        role = item.get("role", "user")
        content = str(item.get("content", "")).strip()
        if content:
            lines.append(f"{role}: {content[:300]}")
    return "\n".join(lines)


async def route_with_llm_fallback(
    message: str,
    history: list[dict],
    tenant_context: TrustedTenantContext | None,
    fallback_reason: str,
) -> tuple[MultiRoutingResult, dict[str, str]]:
    """Chạy LLM fallback router trả về MultiRoutingResult đã kiểm tra quyền."""
    budget = current_execution_budget.get()
    if budget:
        allowed, reason = await budget.acquire_llm_call("llm_fallback_router")
        if not allowed:
            return MultiRoutingResult(
                targets=[],
                routing_mode="CLARIFICATION",
                routing_source="LLM_FALLBACK",
                fallback_reason=reason,
            ), {}
    with observe_span(
        "llm.fallback_router",
        as_type="generation",
        attributes={"fallback_reason": fallback_reason},
    ) as span:
        prompt = (
            f"Lịch sử hội thoại gần đây:\n{_format_history(history) or '(Không có)'}\n\n"
            f"Tin nhắn hiện tại: {message}"
        )
        client = Client(api_key=settings.GEMINI_API_KEY)
        response = await client.aio.models.generate_content(
            model=settings.GOOGLE_ADK_LOW_MODEL,
            contents=prompt,
            config=types.GenerateContentConfig(
                system_instruction=_FALLBACK_SYSTEM_PROMPT.format(
                    agent_descriptions=_build_agent_descriptions()
                ),
                response_mime_type="application/json",
                response_schema=FallbackSelection,
                temperature=0.0,
            ),
        )
        raw_text = (response.text or "").strip()
        if budget and response.usage_metadata:
            usage = response.usage_metadata
            await budget.record_tokens(
                TokenBreakdown(
                    agent_id="llm_fallback_router",
                    llm_call_index=budget.llm_calls,
                    input_tokens=usage.prompt_token_count or 0,
                    output_tokens=usage.candidates_token_count or 0,
                    cached_input_tokens=usage.cached_content_token_count or 0,
                    reasoning_tokens=usage.thoughts_token_count or 0,
                )
            )
        selection = FallbackSelection.model_validate(json.loads(raw_text))

        authorized_targets: list[str] = []
        rejected: dict[str, str] = {}
        for target in selection.targets:
            if is_authorized(target, tenant_context):
                authorized_targets.append(target)
            else:
                rejected[target] = "unauthorized"

        if len(authorized_targets) > 1 and "CHATCHIT_AGENT" in authorized_targets:
            authorized_targets.remove("CHATCHIT_AGENT")
            rejected["CHATCHIT_AGENT"] = "business_intent_present"

        if len(authorized_targets) > 1:
            mode = "MULTI"
        elif len(authorized_targets) == 1:
            mode = "SINGLE"
        elif selection.needs_clarification:
            mode = "CLARIFICATION"
        else:
            mode = "NO_ROUTE"

        result = MultiRoutingResult(
            targets=authorized_targets,
            primary_target=authorized_targets[0] if authorized_targets else None,
            routing_mode=mode,
            routing_source="LLM_FALLBACK",
            fallback_reason=f"{fallback_reason}: {selection.reason}",
        )
        set_span_output(
            span,
            {
                "routing_result": result.model_dump(),
                "rejected": rejected,
                "needs_clarification": selection.needs_clarification,
            },
        )
        return result, rejected
