"""Deterministic plan simplification and graceful text fallback resolution."""

from __future__ import annotations

from typing import Sequence

from app.generative_ui.presentation.models import (
    CollectionPresentationPlan,
    PresentationPlan,
    TablePresentationPlan,
)


def simplify_presentation_plan(plan: PresentationPlan) -> PresentationPlan | None:
    """Attempt a deterministic, semantics-preserving simplification without calling an LLM."""
    if isinstance(plan, TablePresentationPlan) and plan.component == "comparison_table":
        return plan.model_copy(update={"component": "data_table"})

    if isinstance(plan, CollectionPresentationPlan) and plan.component in {
        "card_grid",
        "carousel",
    }:
        return plan.model_copy(
            update={"component": "card_list", "orientation": "vertical"}
        )

    return None


def resolve_safe_fallback_text(
    *,
    full_text_answer: str | None = None,
    domain_fallback_texts: Sequence[str] = (),
) -> str:
    """Select the safest human-readable fallback text without ever exposing raw DTOs."""
    if full_text_answer and full_text_answer.strip():
        return full_text_answer.strip()

    cleaned_domain = [t.strip() for t in domain_fallback_texts if t and t.strip()]
    if cleaned_domain:
        return "\n\n".join(cleaned_domain)

    return (
        "Mình đã ghi nhận yêu cầu nhưng chưa thể hiển thị giao diện chi tiết lúc này. "
        "Bạn vui lòng thử lại hoặc đặt câu hỏi cụ thể hơn nhé."
    )


__all__ = ["resolve_safe_fallback_text", "simplify_presentation_plan"]
