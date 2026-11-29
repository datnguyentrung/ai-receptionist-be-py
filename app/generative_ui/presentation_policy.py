"""Capability and preference policy for agent-authored text or UI."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum


def requests_generative_ui(message: str) -> bool:
    from app.agent.orchestration.intent_entity_resolver import normalize_vi

    return any(
        term in normalize_vi(message)
        for term in ("giao dien tuong tac", "bieu mau tuong tac", "ui tuy chinh")
    )


class PresentationMode(str, Enum):
    TEXT = "TEXT"
    GENERATIVE_UI = "GENERATIVE_UI"


@dataclass(frozen=True)
class PresentationDecision:
    mode: PresentationMode
    reason_code: str
    capabilities: tuple[str, ...] = ()


def decide_presentation_mode(
    *,
    a2ui_enabled: bool,
    generative_mode_enabled: bool = True,
    custom_ui_requested: bool = False,
    text_requested: bool = False,
) -> PresentationDecision:
    """Select presentation mode deterministically without extra LLM calls."""
    if not a2ui_enabled or text_requested:
        return PresentationDecision(
            mode=PresentationMode.TEXT,
            reason_code="UI_NOT_NEEDED",
        )

    if generative_mode_enabled and custom_ui_requested:
        return PresentationDecision(
            mode=PresentationMode.GENERATIVE_UI,
            reason_code="UI_GENERATIVE_SELECTED",
        )

    return PresentationDecision(
        mode=PresentationMode.TEXT,
        reason_code="UI_NOT_NEEDED",
    )


__all__ = ["PresentationDecision", "PresentationMode", "decide_presentation_mode"]
