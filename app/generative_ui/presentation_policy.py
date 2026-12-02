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


_ACTION_REQUIRED_COMPONENTS = frozenset(
    {
        "form",
        "multi_step_form",
        "quick_replies",
        "action_button",
        "button_group",
        "cta_card",
        "confirmation",
        "feedback",
        "link_button",
    }
)
_CHART_COMPONENTS = frozenset(
    {"bar_chart", "line_chart", "pie_chart", "donut_chart", "area_chart"}
)
_TABLE_COMPONENTS = frozenset({"data_table", "comparison_table"})
_SCHEDULE_COMPONENTS = frozenset({"schedule_list", "calendar", "timeline"})
_PROCESS_COMPONENTS = frozenset({"stepper", "timeline"})
_CUSTOM_RECURSIVE_COMPONENTS = frozenset(
    {
        "section",
        "stack",
        "grid",
        "divider",
        "markdown",
        "code_block",
        "map",
        "image",
        "image_gallery",
        "video",
        "audio",
        "file_card",
        "link_preview",
        "form_field",
    }
)


_KNOWLEDGE_TOOL_PREFIXES = ("search_admission_knowledge", "search_tuition_policy", "search_discount_policy", "search_payment_policy")
_KNOWLEDGE_ENTITY_TYPES = frozenset(
    {
        "SEARCH_ADMISSION_KNOWLEDGE",
        "SEARCH_TUITION_POLICY",
        "SEARCH_DISCOUNT_POLICY",
        "SEARCH_PAYMENT_POLICY",
    }
)


@dataclass(frozen=True, slots=True)
class DatasetRelevanceResult:
    relevant_datasets: tuple[dict[str, object], ...]
    relevant_refs: tuple[str, ...]
    rejected_refs: tuple[str, ...]
    rejection_reasons: dict[str, str]


@dataclass(frozen=True, slots=True)
class PresentationNecessityResult:
    necessity: str  # "TEXT_ONLY" | "UI_CANDIDATE" | "UI_REQUIRED"
    reason: str
    requested_intent: str


@dataclass(frozen=True, slots=True)
class CandidateSelectionResult:
    candidates: tuple[str, ...]
    excluded: tuple[str, ...]
    exclusion_reasons: dict[str, str]


def _dataset_has_meaningful_variation(dataset: dict[str, object]) -> bool:
    records = dataset.get("records") or []
    if not isinstance(records, list) or not records:
        return False
    if len(records) == 1:
        return True
    fields = dataset.get("fields") or []
    has_varied_field = any(
        isinstance(f, dict)
        and f.get("displayable", True)
        and not f.get("sensitive", False)
        and len(f.get("distinctValues") or []) >= 2
        for f in fields
    )
    if has_varied_field:
        return True
    # Fallback check if distinctValues metadata was omitted
    serialized = {repr(sorted(r.items())) for r in records if isinstance(r, dict)}
    return len(serialized) > 1


def filter_relevant_datasets(
    datasets: Sequence[dict[str, object]],
    *,
    user_message: str = "",
) -> DatasetRelevanceResult:
    """Phân biệt dataset dùng cho grounding/reasoning với dataset thực sự phục vụ UI presentation."""
    del user_message
    relevant: list[dict[str, object]] = []
    relevant_refs: list[str] = []
    rejected_refs: list[str] = []
    reasons: dict[str, str] = {}

    for ds in datasets:
        if not isinstance(ds, dict):
            continue
        ref = str(ds.get("datasetRef") or ds.get("dataRef") or "")
        source_tool = str(ds.get("sourceTool") or "")
        entity_type = str(ds.get("entityType") or "")

        if source_tool.startswith(_KNOWLEDGE_TOOL_PREFIXES) or entity_type in _KNOWLEDGE_ENTITY_TYPES:
            if ref:
                rejected_refs.append(ref)
                reasons[ref] = "KNOWLEDGE_RETRIEVAL_DATASET"
            continue

        if not _dataset_has_meaningful_variation(ds):
            if ref:
                rejected_refs.append(ref)
                reasons[ref] = "NO_MEANINGFUL_RECORD_VARIATION"
            continue

        relevant.append(ds)
        if ref:
            relevant_refs.append(ref)

    return DatasetRelevanceResult(
        relevant_datasets=tuple(relevant),
        relevant_refs=tuple(relevant_refs),
        rejected_refs=tuple(rejected_refs),
        rejection_reasons=reasons,
    )


def evaluate_presentation_necessity(
    eligibility: PresentationEligibility,
    *,
    user_message: str = "",
    relevant_datasets: Sequence[dict[str, object]] = (),
) -> PresentationNecessityResult:
    """Đánh giá có thực sự cần Generative UI hay chỉ cần trả lời TEXT."""
    if not eligibility.enabled:
        return PresentationNecessityResult("TEXT_ONLY", "ELIGIBILITY_DISABLED", "text")

    msg = (user_message or "").lower()
    explicit_ui = any(
        kw in msg
        for kw in ("bảng", "table", "so sánh", "biểu đồ", "chart", "đồ thị", "lịch", "thời khóa biểu", "quy trình", "đăng ký", "form")
    )
    if explicit_ui:
        return PresentationNecessityResult("UI_REQUIRED", "EXPLICIT_UI_INTENT", "ui_explicit")

    is_consultation_question = any(
        kw in msg
        for kw in ("có ", "được không", "tại sao", "vì sao", "như thế nào", "là gì", "giải thích")
    )
    if is_consultation_question:
        return PresentationNecessityResult("TEXT_ONLY", "CONVERSATIONAL_CONSULTATION", "consultation")

    if not relevant_datasets and not eligibility.available_action_refs:
        return PresentationNecessityResult("TEXT_ONLY", "NO_RELEVANT_PRESENTATION_DATA", "consultation")

    if relevant_datasets:
        return PresentationNecessityResult("UI_CANDIDATE", "RELEVANT_PRESENTATION_DATASET", "auto")

    return PresentationNecessityResult("UI_CANDIDATE", "ACTION_AVAILABLE", "action")


def select_candidate_components(
    eligibility: PresentationEligibility,
    *,
    user_message: str = "",
    datasets: Sequence[dict[str, object]] = (),
) -> CandidateSelectionResult:
    """Thu hẹp allowed_components theo action, dataset capability và explicit user intent."""
    if not eligibility.enabled or not eligibility.allowed_components:
        return CandidateSelectionResult(candidates=(), excluded=(), exclusion_reasons={})

    candidates = list(dict.fromkeys(eligibility.allowed_components))
    excluded: list[str] = []
    reasons: dict[str, str] = {}

    def _drop(comp: str, reason: str) -> None:
        if comp in candidates:
            candidates.remove(comp)
            excluded.append(comp)
            reasons[comp] = reason

    # 1. Action Capability Filtering
    if not eligibility.available_action_refs:
        for comp in list(candidates):
            if comp in _ACTION_REQUIRED_COMPONENTS:
                _drop(comp, "NO_ACTION_REFS")

    # 2. Dataset Capability Filtering
    has_records = any(bool(ds.get("records")) for ds in datasets)
    has_numeric = any(
        str(f.get("dataType")) in {"integer", "number"}
        for ds in datasets
        for f in (ds.get("fields") or [])
        if isinstance(f, dict)
    )
    has_varied_numeric = any(
        str(f.get("dataType")) in {"integer", "number"}
        and len(f.get("distinctValues") or []) >= 2
        for ds in datasets
        for f in (ds.get("fields") or [])
        if isinstance(f, dict)
    )
    record_count = sum(len(ds.get("records") or []) for ds in datasets)

    if datasets:
        if not has_numeric or not has_varied_numeric or record_count < 2:
            for comp in list(candidates):
                if comp in _CHART_COMPONENTS:
                    _drop(comp, "DATASET_NOT_CHART_ELIGIBLE")
        if has_records:
            for comp in list(candidates):
                if comp in _CUSTOM_RECURSIVE_COMPONENTS:
                    _drop(comp, "STRUCTURED_DATASET_PREFERS_TYPED_FAMILY")

    # 3. Explicit Intent Filtering
    msg = (user_message or "").lower()
    if any(kw in msg for kw in ("bảng", "table", "so sánh")):
        table_hits = [c for c in candidates if c in _TABLE_COMPONENTS]
        if table_hits:
            for comp in list(candidates):
                if comp not in _TABLE_COMPONENTS:
                    _drop(comp, "EXPLICIT_TABLE_INTENT")
    elif any(kw in msg for kw in ("biểu đồ", "chart", "đồ thị")):
        chart_hits = [c for c in candidates if c in _CHART_COMPONENTS]
        if chart_hits:
            for comp in list(candidates):
                if comp not in _CHART_COMPONENTS:
                    _drop(comp, "EXPLICIT_CHART_INTENT")
    elif any(kw in msg for kw in ("lịch", "thời khóa biểu", "calendar")):
        sched_hits = [c for c in candidates if c in _SCHEDULE_COMPONENTS]
        if sched_hits:
            for comp in list(candidates):
                if comp not in _SCHEDULE_COMPONENTS:
                    _drop(comp, "EXPLICIT_SCHEDULE_INTENT")
    elif any(kw in msg for kw in ("quy trình", "các bước", "stepper")):
        proc_hits = [c for c in candidates if c in _PROCESS_COMPONENTS]
        if proc_hits:
            for comp in list(candidates):
                if comp not in _PROCESS_COMPONENTS:
                    _drop(comp, "EXPLICIT_PROCESS_INTENT")

    return CandidateSelectionResult(
        candidates=tuple(candidates),
        excluded=tuple(excluded),
        exclusion_reasons=reasons,
    )


__all__ = [
    "CandidateSelectionResult",
    "DatasetRelevanceResult",
    "PresentationDecision",
    "PresentationEligibility",
    "PresentationMode",
    "PresentationNecessityResult",
    "decide_presentation_mode",
    "evaluate_presentation_eligibility",
    "evaluate_presentation_necessity",
    "filter_relevant_datasets",
    "select_candidate_components",
]
