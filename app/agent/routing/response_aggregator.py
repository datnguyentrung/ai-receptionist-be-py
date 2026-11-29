"""Deterministic aggregation and composition for multi-agent execution outcomes."""

from typing import Literal

from pydantic import BaseModel, Field

from app.agent.routing.execution_plan import AgentOutcome
from app.core.observability import observe_span, set_span_output

AggregatedStatus = Literal[
    "SUCCESS",
    "PARTIAL_SUCCESS",
    "FAILED",
    "TIMEOUT",
    "NEEDS_CLARIFICATION",
]


class AggregatedResponse(BaseModel):
    status: AggregatedStatus
    content: str
    succeeded_agents: list[str] = Field(default_factory=list)
    failed_agents: dict[str, str] = Field(default_factory=dict)
    total_duration_ms: float = 0.0


def _deduplicate_paragraphs(chunks: list[str]) -> list[str]:
    seen: set[str] = set()
    unique: list[str] = []
    for chunk in chunks:
        text = chunk.strip()
        if not text:
            continue
        normalized = " ".join(text.split())
        if normalized not in seen:
            seen.add(normalized)
            unique.append(text)
    return unique


def aggregate_outcomes(
    outcomes: list[AgentOutcome],
    wall_clock_ms: float = 0.0,
) -> AggregatedResponse:
    """Tổng hợp kết quả từ nhiều Agent thành một phản hồi thống nhất."""
    with observe_span("response.aggregation", as_type="chain") as agg_span:
        succeeded = [o for o in outcomes if o.status == "SUCCESS" and o.content.strip()]
        failed = {
            o.agent_id: o.error or o.status
            for o in outcomes
            if o.status != "SUCCESS"
        }

        if not succeeded:
            all_timeout = bool(outcomes) and all(o.status == "TIMEOUT" for o in outcomes)
            status: AggregatedStatus = "TIMEOUT" if all_timeout else "FAILED"
            content = (
                "Xin lỗi, hiện tại hệ thống đang quá tải hoặc gặp sự cố khi xử lý yêu cầu của bạn. "
                "Bạn vui lòng thử lại sau ít phút nhé."
            )
            result = AggregatedResponse(
                status=status,
                content=content,
                succeeded_agents=[],
                failed_agents=failed,
                total_duration_ms=wall_clock_ms,
            )
            set_span_output(agg_span, result.model_dump())
            return result

        unique_parts = _deduplicate_paragraphs([o.content for o in succeeded])
        status = "PARTIAL_SUCCESS" if failed else "SUCCESS"

        with observe_span("response.composition", as_type="chain") as comp_span:
            composed = "\n\n".join(unique_parts)
            if failed:
                composed += (
                    "\n\n*Lưu ý: Một phần thông tin hiện chưa thể truy xuất đầy đủ, "
                    "bạn có thể hỏi lại chi tiết nếu cần thêm hỗ trợ.*"
                )
            set_span_output(comp_span, {"status": status, "length": len(composed)})

        result = AggregatedResponse(
            status=status,
            content=composed,
            succeeded_agents=[o.agent_id for o in succeeded],
            failed_agents=failed,
            total_duration_ms=wall_clock_ms,
        )
        set_span_output(agg_span, result.model_dump())
        return result
