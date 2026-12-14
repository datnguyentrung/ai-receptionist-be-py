"""Deterministic runtime CTA Governance, deduplication, and template resolution."""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from typing import Any, Literal
from uuid import uuid4

from app.generative_ui.action_registry import action_registry
from app.generative_ui.catalog import load_catalog
from app.generative_ui.models import ClientCapabilities
from app.generative_ui.template_registry import template_registry
from app.generative_ui.validator import validate_a2ui_messages

logger = logging.getLogger(__name__)

_REFUSAL_RE = re.compile(
    r"(không\s+(muốn\s+|cần\s+)?đăng\s*ký|chưa\s+(muốn\s+|cần\s+)?đăng\s*ký|"
    r"thôi\s+không\s+tập|để\s+sau|không\s+cần\s+đâu|không\s+muốn\s+tập\s*thử)",
    re.IGNORECASE,
)

_INELIGIBLE_RE = re.compile(
    r"(không\s+đủ\s+điều\s+kiện|chưa\s+đủ\s+tuổi|chưa\s+nhận\s+học\s+viên|"
    r"không\s+nhận\s+bé|quá\s+nhỏ\s+để\s+tập)",
    re.IGNORECASE,
)

_TRIAL_FORM_INTENT_RE = re.compile(
    r"(đăng\s*ký\s+(tập|học)\s*thử|điền\s+thông\s+tin\s+ghi\s+danh|"
    r"mở\s+form\s+đăng\s*ký|tập\s+thử\s+miễn\s+phí)",
    re.IGNORECASE,
)

_ADMISSION_SIGNAL_RE = re.compile(
    r"(độ\s*tuổi|bao\s+nhiêu\s+tuổi|\btuổi\b|điều\s+kiện|nhập\s+học|"
    r"tập\s*thử|học\s*thử|đăng\s*ký|ghi\s+danh|mới\s+bắt\s+đầu)",
    re.IGNORECASE,
)

_NEGATIVE_FREE_RE = re.compile(
    r"(không\s+miễn\s+phí|chưa\s+rõ\s+.*miễn\s+phí|chưa\s+có\s+thông\s+tin\s+.*miễn\s+phí)",
    re.IGNORECASE,
)


@dataclass(frozen=True, slots=True)
class CtaDecision:
    level: Literal["REQUIRED", "DEFAULT_ON", "SUPPRESSED"]
    reason: str
    action_id: str | None = None


@dataclass(frozen=True, slots=True)
class GovernedResponse:
    blocks: list[dict[str, Any]]
    templates: dict[str, dict[str, Any]]
    decision: CtaDecision
    fallback_injected: bool = False
    stripped_count: int = 0


def _collect_markdown_text(blocks: list[dict[str, Any]]) -> str:
    return "\n\n".join(
        str(b.get("text", "")).strip()
        for b in blocks
        if b.get("type") == "markdown" and b.get("text")
    ).strip()


def _is_free_trial_verified(markdown_text: str) -> bool:
    if not markdown_text:
        return False
    if _NEGATIVE_FREE_RE.search(markdown_text):
        return False
    return "miễn phí" in markdown_text.lower()


def _build_local_cta_surface(
    action_id: str,
    *,
    label: str,
    variant: str = "primary",
    prefill: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    definition = action_registry.get(action_id)
    if definition is None or definition.kind != "UI_LOCAL" or not definition.template_id:
        return None
    context: dict[str, Any] = {
        "actionKind": "UI_LOCAL",
        "templateId": definition.template_id,
        "templateVersion": definition.template_version or "1.0",
    }
    if prefill:
        context["prefill"] = prefill
    surface = {
        "version": "1.0",
        "createSurface": {
            "surfaceId": f"surface_{uuid4().hex}",
            "catalogId": load_catalog().catalog_id,
            "components": [
                {
                    "id": "root",
                    "component": "action_button",
                    "label": label,
                    "variant": variant,
                    "action": {
                        "event": {
                            "name": action_id,
                            "context": context,
                        }
                    },
                }
            ],
            "dataModel": {},
        },
    }
    validate_a2ui_messages([surface])
    return surface


def _sanitize_and_upgrade_surface(
    surface: dict[str, Any],
    *,
    free_verified: bool,
) -> tuple[bool, int]:
    """Mutate surface in place to upgrade legacy CTAs and strip invalid actions.

    Returns (keep_surface, stripped_count).
    """
    cs = surface.get("createSurface")
    if not isinstance(cs, dict):
        return False, 1
    components = cs.get("components")
    if not isinstance(components, list) or not components:
        return False, 1

    stripped = 0
    for comp in list(components):
        if not isinstance(comp, dict):
            continue
        action_obj = comp.get("action")
        if not isinstance(action_obj, dict):
            continue
        event = action_obj.get("event")
        if not isinstance(event, dict):
            continue
        name = str(event.get("name", ""))
        ctx = event.get("context")
        if not isinstance(ctx, dict):
            ctx = {}

        # Upgrade legacy conversation.continue trial-form-open CTA to UI_LOCAL.
        if (
            name == "conversation.continue"
            and comp.get("component") == "action_button"
            and _TRIAL_FORM_INTENT_RE.search(str(ctx.get("intent", "")))
        ):
            name = "admission.open_trial_form"
            event["name"] = name
            ctx = {}

        definition = action_registry.get(name)
        if definition is None:
            logger.warning("CTA_GOVERNANCE_INVALID_ACTION | action=%s", name)
            stripped += 1
            if comp.get("id") == "root" or len(components) == 1:
                return False, stripped
            comp.pop("action", None)
            continue

        if definition.kind == "UI_LOCAL":
            if not definition.template_id or template_registry.get(
                definition.template_id, definition.template_version
            ) is None:
                logger.warning(
                    "CTA_GOVERNANCE_TEMPLATE_UNAVAILABLE | action=%s | templateId=%s",
                    name,
                    definition.template_id,
                )
                stripped += 1
                if comp.get("id") == "root" or len(components) == 1:
                    return False, stripped
                comp.pop("action", None)
                continue
            clean_ctx: dict[str, Any] = {
                "actionKind": "UI_LOCAL",
                "templateId": definition.template_id,
                "templateVersion": definition.template_version or "1.0",
            }
            if isinstance(ctx.get("prefill"), dict) and definition.payload_schema:
                try:
                    validated = definition.payload_schema.model_validate(ctx["prefill"])
                    dumped = validated.model_dump(exclude_none=True)
                    if dumped:
                        clean_ctx["prefill"] = dumped
                except Exception:
                    pass
            event["context"] = clean_ctx
            label = str(comp.get("label", ""))
            if "miễn phí" in label.lower() and not free_verified:
                comp["label"] = definition.default_label or "Đăng ký tập thử"

    return True, stripped


def _extract_surface_actions(surface: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    cs = surface.get("createSurface") or {}
    found: list[tuple[str, dict[str, Any]]] = []
    for comp in cs.get("components") or []:
        if not isinstance(comp, dict):
            continue
        event = (comp.get("action") or {}).get("event")
        if isinstance(event, dict) and isinstance(event.get("name"), str):
            found.append((event["name"], event.get("context") or {}))
    return found


def govern_response_blocks(
    *,
    blocks: list[dict[str, Any]],
    user_message: str,
    routing_targets: list[str] | tuple[str, ...],
    task_scores: dict[str, float] | None,
    capabilities: ClientCapabilities | None,
    a2ui_enabled: bool,
    already_registered: bool = False,
    had_tool_error: bool = False,
) -> GovernedResponse:
    """Apply deterministic CTA policy, deduplication, and template bundling (0 LLM calls)."""
    markdown_text = _collect_markdown_text(blocks)
    free_verified = _is_free_trial_verified(markdown_text)
    targets = list(routing_targets or ())
    scores = task_scores or {}

    suppressed_reason: str | None = None
    if already_registered:
        suppressed_reason = "already_registered"
    elif had_tool_error:
        suppressed_reason = "tool_error"
    elif _REFUSAL_RE.search(user_message or ""):
        suppressed_reason = "user_refused"
    elif _INELIGIBLE_RE.search(markdown_text):
        suppressed_reason = "ineligible"
    elif targets == ["CHATCHIT_AGENT"] or not targets:
        suppressed_reason = "chatchit_or_empty_target"

    stripped_count = 0
    seen_local_actions: set[str] = set()
    seen_intents: set[str] = set()
    governed_blocks: list[dict[str, Any]] = []

    for block in blocks:
        if block.get("type") != "a2ui":
            governed_blocks.append(block)
            continue
        kept_messages: list[dict[str, Any]] = []
        for msg in block.get("messages") or []:
            if not isinstance(msg, dict) or "createSurface" not in msg:
                continue
            keep, block_stripped = _sanitize_and_upgrade_surface(
                msg, free_verified=free_verified
            )
            stripped_count += block_stripped
            if not keep:
                continue

            actions = _extract_surface_actions(msg)
            # Suppress trial CTA when suppressed_reason applies.
            if suppressed_reason and any(
                (action_registry.get(name) and action_registry.get(name).kind == "UI_LOCAL")  # type: ignore[union-attr]
                for name, _ in actions
            ):
                logger.info("CTA_GOVERNANCE_SUPPRESSED | reason=%s", suppressed_reason)
                stripped_count += 1
                continue

            # Deduplicate identical UI_LOCAL or conversation.continue CTAs across multi-agent blocks.
            is_duplicate = False
            for name, ctx in actions:
                defn = action_registry.get(name)
                if defn and defn.kind == "UI_LOCAL":
                    if name in seen_local_actions:
                        is_duplicate = True
                        break
                    seen_local_actions.add(name)
                elif name == "conversation.continue":
                    norm_intent = " ".join(str(ctx.get("intent", "")).lower().split())
                    if norm_intent and norm_intent in seen_intents:
                        is_duplicate = True
                        break
                    if norm_intent:
                        seen_intents.add(norm_intent)
            if is_duplicate:
                stripped_count += 1
                continue

            try:
                validate_a2ui_messages([msg])
            except Exception as exc:
                logger.warning("CTA_GOVERNANCE_VALIDATION_DROPPED | reason=%s", exc)
                stripped_count += 1
                continue
            kept_messages.append(msg)

        if kept_messages:
            governed_blocks.append({"type": "a2ui", "messages": kept_messages})

    # Determine CTA requirement & inject deterministic fallback if REQUIRED CTA is missing.
    fallback_injected = False
    is_admission_required = (
        suppressed_reason is None
        and "ADMISSION_AGENT" in targets
        and bool(markdown_text)
        and (
            scores.get("TASK_ADMISSION_TRIAL_REGISTRATION", 0.0) >= 0.5
            or bool(_ADMISSION_SIGNAL_RE.search(user_message or ""))
        )
    )

    if suppressed_reason:
        decision = CtaDecision(level="SUPPRESSED", reason=suppressed_reason)
    elif is_admission_required:
        decision = CtaDecision(
            level="REQUIRED",
            reason="admission_eligibility_or_trial_signal",
            action_id="admission.open_trial_form",
        )
        can_render_button = a2ui_enabled and (
            capabilities is None
            or not capabilities.supported_component_types
            or "action_button" in capabilities.supported_component_types
        )
        if "admission.open_trial_form" not in seen_local_actions and can_render_button:
            cta_surface = _build_local_cta_surface(
                "admission.open_trial_form",
                label="Đăng ký tập thử",
                variant="primary",
            )
            if cta_surface is not None:
                governed_blocks.append({"type": "a2ui", "messages": [cta_surface]})
                seen_local_actions.add("admission.open_trial_form")
                fallback_injected = True
                logger.info("CTA_GOVERNANCE_REQUIRED_FALLBACK | action=admission.open_trial_form")
    else:
        decision = CtaDecision(level="DEFAULT_ON", reason="contextual_consultation")

    # Resolve & bundle templates for all surviving UI_LOCAL actions.
    templates: dict[str, dict[str, Any]] = {}
    final_blocks: list[dict[str, Any]] = []
    for block in governed_blocks:
        if block.get("type") != "a2ui":
            final_blocks.append(block)
            continue
        surviving_messages: list[dict[str, Any]] = []
        for msg in block.get("messages") or []:
            actions = _extract_surface_actions(msg)
            block_ok = True
            for name, ctx in actions:
                defn = action_registry.get(name)
                if defn and defn.kind == "UI_LOCAL" and defn.template_id:
                    bundle = template_registry.resolve_bundle(
                        defn.template_id,
                        version=defn.template_version,
                        prefill=ctx.get("prefill") if isinstance(ctx.get("prefill"), dict) else None,
                        capabilities=capabilities,
                    )
                    if bundle is None:
                        logger.warning(
                            "CTA_GOVERNANCE_TEMPLATE_UNAVAILABLE | action=%s | templateId=%s",
                            name,
                            defn.template_id,
                        )
                        stripped_count += 1
                        block_ok = False
                        break
                    templates[f"{bundle.template_id}@{bundle.version}"] = (
                        bundle.model_dump(by_alias=True)
                    )
            if block_ok:
                surviving_messages.append(msg)
        if surviving_messages:
            final_blocks.append({"type": "a2ui", "messages": surviving_messages})

    return GovernedResponse(
        blocks=final_blocks,
        templates=templates,
        decision=decision,
        fallback_injected=fallback_injected,
        stripped_count=stripped_count,
    )


__all__ = ["CtaDecision", "GovernedResponse", "govern_response_blocks"]
