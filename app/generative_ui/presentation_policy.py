"""Hard presentation constraints and capability eligibility evaluation."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Sequence

from pydantic import BaseModel, ConfigDict, Field

from app.generative_ui.catalog import load_catalog
from app.generative_ui.component_registry import CAPABILITY_COMPONENTS
from app.generative_ui.contracts import PresentationCapability
from app.generative_ui.models import ClientCapabilities


class PresentationMode(str, Enum):
    TEXT = "TEXT"
    GENERATIVE_UI = "GENERATIVE_UI"


@dataclass(frozen=True)
class PresentationDecision:
    mode: PresentationMode
    reason_code: str
    capabilities: tuple[str, ...] = ()


class PresentationEligibility(BaseModel):
    """Policy output answering: Is UI allowed, and which capabilities/components/refs are exposed?"""

    model_config = ConfigDict(populate_by_name=True, extra="forbid")

    enabled: bool
    allowed_capabilities: list[str] = Field(default_factory=list, alias="allowedCapabilities")
    allowed_components: list[str] = Field(default_factory=list, alias="allowedComponents")
    available_dataset_refs: list[str] = Field(
        default_factory=list, alias="availableDatasetRefs"
    )
    available_action_refs: list[str] = Field(
        default_factory=list, alias="availableActionRefs"
    )
    reason: str | None = None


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


def evaluate_presentation_eligibility(
    *,
    a2ui_enabled: bool,
    preference: str = "AUTO",
    client_capabilities: ClientCapabilities | None = None,
    available_dataset_refs: Sequence[str] = (),
    available_action_refs: Sequence[str] = (),
    requested_capabilities: Sequence[PresentationCapability] | None = None,
) -> PresentationEligibility:
    """Deterministically evaluate whether A2UI is allowed and compute component subset."""
    if not a2ui_enabled:
        return PresentationEligibility(
            enabled=False,
            reason="A2UI_DISABLED",
        )
    if preference == "TEXT_ONLY":
        return PresentationEligibility(
            enabled=False,
            reason="TEXT_ONLY_PREFERENCE",
        )

    dataset_refs = [ref for ref in available_dataset_refs if ref]
    action_refs = [ref for ref in available_action_refs if ref]
    if not dataset_refs and not action_refs and preference != "UI_ALLOWED":
        return PresentationEligibility(
            enabled=False,
            reason="NO_TRUSTED_DATA_OR_ACTIONS",
        )

    catalog_components = set(load_catalog().document["components"].keys())
    client_supported = set(
        (client_capabilities.supported_component_types if client_capabilities else []) or []
    )
    effective_catalog = (
        catalog_components & client_supported if client_supported else catalog_components
    )

    if requested_capabilities:
        cap_list: list[PresentationCapability] = list(requested_capabilities)
    elif dataset_refs:
        cap_list = [
            "COLLECTION",
            "COMPARISON",
            "DETAIL",
            "VISUALIZATION",
            "TIMELINE",
            "CUSTOM",
        ]
        if action_refs:
            cap_list.extend(["SELECTION", "FORM"])
    else:
        cap_list = ["SELECTION", "FORM", "CUSTOM"]

    allowed_components: list[str] = []
    seen: set[str] = set()
    for cap in cap_list:
        for comp in CAPABILITY_COMPONENTS.get(cap, ()):
            if comp in effective_catalog and comp not in seen:
                seen.add(comp)
                allowed_components.append(comp)

    # Always allow core layout & visualization primitives when UI is enabled
    for core_comp in ("section", "stack", "grid", "info_card", "stat_card", "markdown"):
        if core_comp in effective_catalog and core_comp not in seen:
            seen.add(core_comp)
            allowed_components.append(core_comp)

    if not allowed_components:
        return PresentationEligibility(
            enabled=False,
            reason="NO_COMPATIBLE_COMPONENTS",
        )

    return PresentationEligibility(
        enabled=True,
        allowedCapabilities=[str(c) for c in cap_list],
        allowedComponents=allowed_components,
        availableDatasetRefs=dataset_refs,
        availableActionRefs=action_refs,
        reason="ELIGIBLE",
    )


__all__ = [
    "PresentationDecision",
    "PresentationEligibility",
    "PresentationMode",
    "decide_presentation_mode",
    "evaluate_presentation_eligibility",
]
