"""Deep module interface for response assembly, A2UI compilation, and renderer actions."""

from __future__ import annotations

import json
import logging
from functools import lru_cache
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from app.agent.orchestration.response_composer import ComposerResult
from app.core.config import settings
from app.core.observability import observe_span, request_log_metadata, scrub_sensitive_data, set_span_output
from app.generative_ui.catalog import catalog_manifest, load_catalog
from app.generative_ui.compiler import compile_response
from app.generative_ui.invocation_context import (
    PresentationInvocationContext,
)
from app.generative_ui.models import ClientCapabilities, RendererAction
from app.generative_ui.surface_store import ActionIdempotencyStore, SurfaceRecord, SurfaceStore

logger = logging.getLogger(__name__)


def _materialize_grounded_fallback(
    blocks: list[dict[str, Any]],
    invocation: PresentationInvocationContext | None,
) -> list[dict[str, Any]]:
    """Build a plain-text Markdown table from captured tool datasets when A2UI fails."""
    if invocation is None or any(b.get("type") == "a2ui" for b in blocks):
        return blocks
    datasets = invocation.dataset_registry.list_available_datasets()
    if not datasets:
        return blocks
    existing_text = "\n\n".join(
        b["text"] for b in blocks if b.get("type") == "markdown" and b.get("text")
    ).strip()
    if "|" in existing_text:
        return blocks
    from app.generative_ui.grounded_response import build_grounded_markdown

    grounded = build_grounded_markdown(datasets, narrative=existing_text)
    if grounded:
        return [{"type": "markdown", "text": grounded}]
    return blocks

class GenerativeUiService:
    def __init__(self) -> None:
        self.surfaces = SurfaceStore()
        self.business_idempotency = ActionIdempotencyStore()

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
        from app.generative_ui.invocation_context import current_presentation_invocation
        invocation = current_presentation_invocation()
        if not enabled or text_requested:
            blocks, fallback = compile_response(raw_response)
            effective_fallback = fallback or bool(invocation and invocation.ui_validation_failed)
            if effective_fallback and not any(b["type"] == "a2ui" for b in blocks):
                blocks = _materialize_grounded_fallback(blocks, invocation)
            text = "\n\n".join(b["text"] for b in blocks if b["type"] == "markdown")
            return [{"type": "markdown", "text": text or "Vui lòng tiếp tục bằng tin nhắn."}], effective_fallback
        with observe_span(
            "a2ui.compile_validate",
            as_type="chain",
            attributes={"a2ui.enabled": True, "catalog.id": load_catalog().catalog_id},
            input_data={"responseLength": len(raw_response)},
        ):
            blocks, fallback = compile_response(raw_response)
        effective_fallback = fallback or bool(invocation and invocation.ui_validation_failed)
        if effective_fallback and not any(b["type"] == "a2ui" for b in blocks):
            blocks = _materialize_grounded_fallback(blocks, invocation)
        for block in blocks:
            if block["type"] == "a2ui":
                self.surfaces.remember(
                    tenant_id=tenant_id,
                    user_id=user_id,
                    session_id=session_id,
                    messages=block["messages"],
                )
        return blocks, effective_fallback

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
        """Compatibility adapter for legacy ComposerResult callers; never used by chat runtime."""
        from app.generative_ui.orchestrator import presentation_orchestrator
        from app.generative_ui.presentation.fallback import resolve_safe_fallback_text
        from app.generative_ui.presentation.models import (
            PresentationResult,
            PresentationStatus,
        )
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
        """Compile the domain agent final answer without a presentation inference."""
        return self.compile_and_remember(
            raw_response, enabled=enabled, tenant_id=tenant_id,
            user_id=user_id, session_id=session_id, text_requested=text_requested,
        )

    def compile_govern_and_remember(
        self,
        raw_response: str,
        *,
        enabled: bool,
        tenant_id: str,
        user_id: str,
        session_id: str,
        user_message: str = "",
        routing_targets: list[str] | tuple[str, ...] = (),
        task_scores: dict[str, float] | None = None,
        capabilities: ClientCapabilities | None = None,
        text_requested: bool = False,
        already_registered: bool = False,
        had_tool_error: bool = False,
    ) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]], bool]:
        """Compile, apply deterministic CTA Governance, attach templates, and remember surfaces."""
        from app.generative_ui.invocation_context import current_presentation_invocation
        invocation = current_presentation_invocation()
        if not enabled or text_requested:
            blocks, fallback = compile_response(raw_response)
            effective_fallback = fallback or bool(invocation and invocation.ui_validation_failed)
            if effective_fallback and not any(b["type"] == "a2ui" for b in blocks):
                blocks = _materialize_grounded_fallback(blocks, invocation)
            text = "\n\n".join(b["text"] for b in blocks if b["type"] == "markdown")
            return [{"type": "markdown", "text": text or "Vui lòng tiếp tục bằng tin nhắn."}], {}, effective_fallback

        with observe_span(
            "a2ui.compile_validate",
            as_type="chain",
            attributes={"a2ui.enabled": True, "catalog.id": load_catalog().catalog_id},
            input_data={"responseLength": len(raw_response)},
        ):
            blocks, fallback = compile_response(raw_response)

        effective_fallback = fallback or bool(invocation and invocation.ui_validation_failed)
        if effective_fallback and not any(b["type"] == "a2ui" for b in blocks):
            blocks = _materialize_grounded_fallback(blocks, invocation)

        from app.generative_ui.cta_governance import govern_response_blocks
        governed = govern_response_blocks(
            blocks=blocks,
            user_message=user_message,
            routing_targets=routing_targets,
            task_scores=task_scores,
            capabilities=capabilities,
            a2ui_enabled=enabled,
            already_registered=already_registered,
            had_tool_error=had_tool_error,
        )
        for block in governed.blocks:
            if block["type"] == "a2ui":
                self.surfaces.remember(
                    tenant_id=tenant_id,
                    user_id=user_id,
                    session_id=session_id,
                    messages=block["messages"],
                )
        return (
            governed.blocks,
            governed.templates,
            effective_fallback,
        )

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
        from app.generative_ui.action_registry import action_registry
        definition = action_registry.require([action.name])[0]
        if definition.auth_policy == "authenticated":
            from fastapi import HTTPException
            from app.core.tenant_context import get_current_tenant_context
            tenant = get_current_tenant_context()
            if tenant is None or not tenant.user_access_token.strip():
                raise HTTPException(status_code=401, detail="Cần đăng nhập để thực hiện thao tác này.")
        if definition.payload_schema is None:
            raise ValueError("Action payload schema is required")
        component = next(c for c in record.components if c["id"] == action.source_component_id)
        declared = component.get("action", {}).get("event", {})
        # Trust the stored intent, never a replacement intent supplied by the client.
        context = dict(declared.get("context", {}))
        if definition.kind == "AGENT_EVENT":
            if component["component"] == "quick_replies":
                selected = action.context.get("value")
                values = {option["value"] for option in component.get("options", [])}
                if selected not in values:
                    raise ValueError("Selection was not declared by this component")
                context["intent"] = selected
            payload = definition.payload_schema.model_validate(context)
            data = payload.model_dump()
            intent = data["intent"].strip()
            if not intent:
                raise ValueError("Carried intent must not be empty")
            if data.get("entityId"):
                intent += "\nĐối tượng: " + data["entityId"]
            return record, cached, intent
        return record, cached, ""

    async def execute_business_action(
        self,
        action: RendererAction,
        *,
        event_id: str | None = None,
    ) -> dict:
        """Validate a registered DTO, enforce auth/idempotency, and forward caller JWT/tenant."""
        from fastapi import HTTPException
        from pydantic import ValidationError
        from app.core.tenant_context import get_current_tenant_context
        from app.generative_ui.action_registry import action_registry
        definition = action_registry.require([action.name])[0]
        if definition.kind != "BUSINESS_ACTION" or definition.handler is None or definition.payload_schema is None:
            raise ValueError("Business handler is not registered")
        tenant = get_current_tenant_context()
        if tenant is None or not tenant.tenant_id.strip():
            raise HTTPException(status_code=403, detail="Thiếu tenant để ghi danh.")
        if definition.auth_policy == "authenticated" and not tenant.user_access_token.strip():
            raise HTTPException(status_code=401, detail="Cần đăng nhập để ghi danh.")
        if len(json.dumps(action.context, ensure_ascii=False).encode()) > settings.A2UI_MAX_ACTION_CONTEXT_BYTES:
            raise HTTPException(status_code=422, detail="Action context exceeds configured byte limit")
        # Browser role/permission headers are not authorization evidence. Java verifies
        # the caller JWT and tenant before the write occurs (no CRM create permission).
        if definition.confirmation_required and action.context.get("eventType") != "submit":
            raise HTTPException(status_code=422, detail="Ghi danh cần xác nhận bằng form submit.")
        try:
            value = action.context.get("value")
            if not isinstance(value, dict):
                raise ValueError("Form value must be an object")
            if set(value) - set(definition.payload_schema.model_fields):
                raise ValueError("Unknown form fields")
            payload = definition.payload_schema.model_validate(value)
        except ValidationError as exc:
            logger.warning("A2UI_ACTION_PAYLOAD_INVALID | errors=%s | context=%s",
                           scrub_sensitive_data(exc.errors(include_input=False, include_context=False, include_url=False)),
                           request_log_metadata())
            raise HTTPException(status_code=422, detail={
                "message": "Kiểm tra lại thông tin ghi danh.",
                "fieldErrors": {str(error["loc"][0]): "Giá trị không hợp lệ." for error in exc.errors()},
            }) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

        if definition.idempotency_required and event_id:
            lock = self.business_idempotency.get_lock(tenant.tenant_id, tenant.user_id, event_id)
            async with lock:
                cached = self.business_idempotency.get(tenant.tenant_id, tenant.user_id, event_id)
                if cached is not None:
                    return cached
                result = await definition.handler(payload)
                if result.get("status") != "REGISTERED":
                    code = result.get("statusCode")
                    logger.warning("A2UI_ACTION_BUSINESS_FAILED | businessStatus=%s | javaStatus=%s | reason=%s | context=%s",
                                   result.get("status"), code, scrub_sensitive_data(result.get("message")),
                                   request_log_metadata())
                    raise HTTPException(status_code=code if isinstance(code, int) and 400 <= code <= 599 else 422,
                                        detail={"message": result.get("message", "Không ghi danh được. Vui lòng thử lại."), "code": result.get("code"), "fieldErrors": {}})
                response_dict = {
                    "kind": "BUSINESS_ACTION",
                    "status": result["status"],
                    "message": result["message"],
                    "code": result.get("code") or "",
                    "completed": True,
                }
                self.business_idempotency.put(tenant.tenant_id, tenant.user_id, event_id, response_dict)
                return response_dict

        result = await definition.handler(payload)
        if result.get("status") != "REGISTERED":
            code = result.get("statusCode")
            logger.warning("A2UI_ACTION_BUSINESS_FAILED | businessStatus=%s | javaStatus=%s | reason=%s | context=%s",
                           result.get("status"), code, scrub_sensitive_data(result.get("message")),
                           request_log_metadata())
            raise HTTPException(status_code=code if isinstance(code, int) and 400 <= code <= 599 else 422,
                                detail={"message": result.get("message", "Không ghi danh được. Vui lòng thử lại."), "code": result.get("code"), "fieldErrors": {}})
        return {"kind": "BUSINESS_ACTION", "status": result["status"], "message": result["message"],
                "code": result.get("code") or "", "completed": True}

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
