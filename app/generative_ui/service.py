"""Deep module interface for response assembly, A2UI compilation, and renderer actions."""

from __future__ import annotations

import json
import logging
from functools import lru_cache
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from app.agent.orchestration.response_composer import ComposerResult
from app.core.config import settings
from app.core.observability import observe_span, set_span_output
from app.generative_ui.catalog import catalog_manifest, load_catalog
from app.generative_ui.compiler import compile_response
from app.generative_ui.contracts import MarkdownDraft
from app.generative_ui.invocation_context import (
    PresentationInvocationContext,
    current_presentation_invocation,
)
from app.generative_ui.models import ClientCapabilities, RendererAction
from app.generative_ui.orchestrator import presentation_orchestrator
from app.generative_ui.presentation.fallback import resolve_safe_fallback_text
from app.generative_ui.presentation.models import (
    PresentationResult,
    PresentationStatus,
)
from app.generative_ui.presentation_policy import (
    PresentationMode,
    decide_presentation_mode,
)
from app.generative_ui.response_draft import parse_response_draft
from app.generative_ui.surface_store import SurfaceRecord, SurfaceStore
from app.utils.ingestion_logger import write_raw_trace


class GenerativeUiService:
    def __init__(self) -> None:
        self.surfaces = SurfaceStore()

    @property
    def interactions(self):
        from app.generative_ui.interactions.registry import interaction_registry
        from app.generative_ui.interactions.runtime import InteractionRuntime
        return InteractionRuntime(interaction_registry, self.surfaces)

    def is_negotiated(self, capabilities: ClientCapabilities) -> bool:
        loaded = load_catalog()
        return bool(
            settings.A2UI_ENABLED
            and capabilities.supports_a2ui
            and settings.A2UI_PROTOCOL_VERSION
            in capabilities.supported_protocol_versions
            and loaded.catalog_id in capabilities.supported_catalog_ids
        )

    def compile_and_remember(
        self,
        raw_response: str,
        *,
        enabled: bool,
        tenant_id: str,
        user_id: str,
        session_id: str,
        text_requested: bool = False,
        custom_ui_requested: bool = False,
    ) -> tuple[list[dict[str, Any]], bool]:
        with observe_span("presentation.policy", as_type="chain") as span:
            decision = decide_presentation_mode(
                a2ui_enabled=enabled,
                generative_mode_enabled=settings.A2UI_GENERATIVE_MODE_ENABLED,
                custom_ui_requested=custom_ui_requested,
                text_requested=text_requested,
            )
            metadata = {
                "presentation_mode": decision.mode.value,
                "presentation_reason": decision.reason_code,
                "a2ui_supported": enabled,
                "a2ui_schema_injected": decision.mode == PresentationMode.GENERATIVE_UI,
            }
            set_span_output(span, metadata)
            write_raw_trace("[PRESENTATION DECISION]", metadata)
        if not enabled or text_requested:
            return [{"type": "markdown", "text": raw_response.strip()}], False
        with observe_span(
            "a2ui.compile_validate",
            as_type="chain",
            attributes={"a2ui.enabled": True, "catalog.id": load_catalog().catalog_id},
            input_data={"responseLength": len(raw_response)},
        ):
            blocks, fallback = compile_response(raw_response)
        for block in blocks:
            if block["type"] == "a2ui":
                self.surfaces.remember(
                    tenant_id=tenant_id,
                    user_id=user_id,
                    session_id=session_id,
                    messages=block["messages"],
                )
        return blocks, fallback

    async def assemble_composed_response(
        self,
        composer_result: ComposerResult,
        *,
        invocation: PresentationInvocationContext,
        enabled: bool,
        tenant_id: str,
        user_id: str,
        session_id: str,
        text_requested: bool = False,
    ) -> tuple[list[dict[str, Any]], bool]:
        """Assemble final Markdown/A2UI blocks from UnifiedResponseComposer output."""
        with observe_span("response.assemble", as_type="chain") as span:
            if (
                not enabled
                or text_requested
                or not composer_result.should_render_ui()
                or composer_result.presentation_plan is None
            ):
                text = resolve_safe_fallback_text(
                    full_text_answer=composer_result.full_text_answer
                )
                set_span_output(
                    span,
                    {
                        "mode": "TEXT",
                        "fallback_used": False,
                        "status": composer_result.status.value,
                    },
                )
                return [{"type": "markdown", "text": text}], False

            plans = [
                composer_result.presentation_plan,
                *composer_result.additional_plans,
            ]
            compiled_results: list[PresentationResult] = []
            for plan in plans:
                res = await presentation_orchestrator.render_plan(plan, invocation)
                if res.status != PresentationStatus.SUCCESS:
                    compiled_results.append(res)
                    break
                compiled_results.append(res)

            all_valid = bool(compiled_results) and all(
                r.status == PresentationStatus.SUCCESS for r in compiled_results
            )
            if not all_valid:
                failed = next(
                    (r for r in compiled_results if r.status != PresentationStatus.SUCCESS),
                    None,
                )
                failure_code = (
                    failed.issues[0].code
                    if failed and failed.issues
                    else (failed.status.value if failed else "UNKNOWN")
                )
                with observe_span(
                    "fallback.resolve",
                    as_type="chain",
                    attributes={
                        "presentation_status": failed.status.value if failed else "ERROR",
                        "failure_code": failure_code,
                        "fallback_type": "FULL_TEXT_ANSWER",
                    },
                ):
                    text = resolve_safe_fallback_text(
                        full_text_answer=composer_result.full_text_answer
                    )
                set_span_output(
                    span,
                    {
                        "mode": "TEXT_FALLBACK",
                        "fallback_used": True,
                        "failure_code": failure_code,
                    },
                )
                return [{"type": "markdown", "text": text}], True

            all_messages = [
                msg for r in compiled_results for msg in r.messages
            ]
            self.surfaces.remember(
                tenant_id=tenant_id,
                user_id=user_id,
                session_id=session_id,
                messages=all_messages,
            )
            intro = (
                (composer_result.supplementary_text or "").strip()
                or "Anh/chị có thể tham khảo thông tin chi tiết dưới đây."
            )
            blocks: list[dict[str, Any]] = [
                {"type": "markdown", "text": intro},
                {"type": "a2ui", "messages": all_messages},
            ]
            set_span_output(
                span,
                {
                    "mode": "UI",
                    "fallback_used": False,
                    "surface_count": sum(len(r.surface_ids) for r in compiled_results),
                },
            )
            return blocks, False

    async def assemble_response(
        self, raw_response: str, *, enabled: bool, tenant_id: str,
        user_id: str, session_id: str, text_requested: bool = False,
    ) -> tuple[list[dict[str, Any]], bool]:
        invocation = current_presentation_invocation()
        if enabled and not text_requested and invocation is not None and invocation.preference != "TEXT_ONLY" and not invocation.interaction_outputs:
            candidate = raw_response.strip()
            if candidate.startswith("```json") and candidate.endswith("```"):
                candidate = candidate[7:-3].strip()
            if candidate.startswith("{"):
                from app.generative_ui.interactions.contracts import DomainUiOutput
                try:
                    parsed_ui = DomainUiOutput.model_validate_json(candidate)
                    scope = next(iter(invocation.interaction_scopes), "ADMISSION_AGENT")
                    invocation.interaction_outputs[scope] = parsed_ui
                    raw_response = parsed_ui.answer
                except Exception:
                    pass
        blocks, fallback = await self._assemble_presentation(
            raw_response, enabled=enabled, tenant_id=tenant_id, user_id=user_id,
            session_id=session_id, text_requested=text_requested,
        )
        if enabled and not text_requested and invocation is not None and invocation.preference != "TEXT_ONLY":
            from app.core.tenant_context import get_current_tenant_context
            ctx = get_current_tenant_context() or invocation.trusted_context
            if ctx is not None:
                try:
                    blocks.extend(await self.interactions.proposals(invocation, ctx))
                except (ValueError, PermissionError):
                    logging.getLogger(__name__).warning("interaction.assembly rejected; preserving text response")
        return blocks, fallback

    async def _assemble_presentation(
        self,
        raw_response: str,
        *,
        enabled: bool,
        tenant_id: str,
        user_id: str,
        session_id: str,
        text_requested: bool = False,
    ) -> tuple[list[dict[str, Any]], bool]:
        """Materialize ordered Markdown/A2UI blocks; prefers UnifiedResponseComposer state when present."""
        invocation = current_presentation_invocation()
        if invocation is not None and invocation.composer_state is not None:
            from app.agent.orchestration.response_composer import ComposerResult

            if isinstance(invocation.composer_state, ComposerResult):
                return await self.assemble_composed_response(
                    invocation.composer_state,
                    invocation=invocation,
                    enabled=enabled,
                    tenant_id=tenant_id,
                    user_id=user_id,
                    session_id=session_id,
                    text_requested=text_requested,
                )

        if not enabled or text_requested:
            visible = raw_response.split("<render-request>", 1)[0].strip()
            return [
                {"type": "markdown", "text": visible or raw_response.strip()}
            ], False

        if invocation is None:
            return self.compile_and_remember(
                raw_response,
                enabled=enabled,
                tenant_id=tenant_id,
                user_id=user_id,
                session_id=session_id,
            )

        draft, fallback = parse_response_draft(raw_response)
        blocks: list[dict[str, Any]] = []
        with observe_span("response.assembly", as_type="chain") as span:
            for draft_block in draft.blocks:
                if isinstance(draft_block, MarkdownDraft):
                    blocks.append({"type": "markdown", "text": draft_block.text})
                    continue
                result = await presentation_orchestrator.render(
                    draft_block.request, invocation
                )
                if result.status != "RENDERED":
                    fallback = True
                    continue
                blocks.append({"type": "a2ui", "messages": result.messages})
                self.surfaces.remember(
                    tenant_id=tenant_id,
                    user_id=user_id,
                    session_id=session_id,
                    messages=result.messages,
                )
            if not any(block["type"] == "markdown" for block in blocks):
                blocks.insert(
                    0,
                    {
                        "type": "markdown",
                        "text": "Dữ liệu đã được chuẩn bị trong giao diện bên dưới.",
                    },
                )
            set_span_output(
                span,
                {
                    "block_count": len(blocks),
                    "artifact_count": sum(b["type"] == "a2ui" for b in blocks),
                    "fallback_used": fallback,
                },
            )
        return blocks, fallback

    def authorize_action(
        self,
        *,
        tenant_id: str,
        user_id: str,
        session_id: str,
        event_id: str,
        action: RendererAction,
    ) -> tuple[SurfaceRecord, dict[str, Any] | None, str]:
        encoded = json.dumps(action.context, ensure_ascii=False).encode()
        if len(encoded) > settings.A2UI_MAX_ACTION_CONTEXT_BYTES:
            raise ValueError("Action context exceeds configured byte limit")
        record, cached = self.surfaces.authorize(
            tenant_id=tenant_id,
            user_id=user_id,
            session_id=session_id,
            surface_id=action.surface_id,
            component_id=action.source_component_id,
            action_name=action.name,
            event_id=event_id,
        )
        structured = {
            "type": "a2ui_action",
            "name": action.name,
            "surfaceId": action.surface_id,
            "sourceComponentId": action.source_component_id,
            "context": action.context,
            "userMessage": action.user_message,
        }
        return (
            record,
            cached,
            "[A2UI_ACTION]\n" + json.dumps(structured, ensure_ascii=False),
        )

    @property
    def manifest(self):
        return catalog_manifest()

    @property
    def catalog_id(self) -> str:
        return self.manifest.catalog_id

    @property
    def catalog_hash(self) -> str:
        return self.manifest.catalog_hash


@lru_cache(maxsize=1)
def get_generative_ui_service() -> GenerativeUiService:
    return GenerativeUiService()
