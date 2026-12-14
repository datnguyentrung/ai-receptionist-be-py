"""Resolve proposals and dispatch owned actions without extra UI inference.

Storage deliberately shares the process-local ADK/surface lifecycle. Definitions
are injectable; no domain-specific routing belongs in this module.
"""
from __future__ import annotations

import json
import logging
from time import monotonic
from typing import Any

from pydantic import ValidationError

from app.core.tenant_context import TrustedTenantContext, tenant_context_scope
from app.core.config import settings
from app.generative_ui.action_registry import action_registry
from app.generative_ui.invocation_context import PresentationInvocationContext
from app.generative_ui.models import RendererAction
from app.generative_ui.orchestrator import presentation_orchestrator
from app.generative_ui.presentation.models import FormPresentationPlan
from app.generative_ui.surface_store import SurfaceRecord, SurfaceStore
from .contracts import DomainUiOutput, InteractionRegistry, TenantInteractionConfig, InteractionDefinition

logger = logging.getLogger(__name__)
ADAPTIVE_ACTION = "conversation.respond"
ADAPTIVE_COMPONENTS = {"form", "quick_replies", "radio_group", "checkbox_group", "dropdown", "multi_select", "segmented_control"}
ADAPTIVE_FIELDS = {"text_input", "textarea", "number_input", "radio_group", "checkbox_group", "dropdown", "multi_select", "segmented_control", "slider"}


def consume_domain_output(raw: str, domain: str, invocation: PresentationInvocationContext | None) -> str:
    """Accept a structured final answer; old plain-text agents remain compatible."""
    if invocation is None or domain not in invocation.interaction_scopes:
        return raw
    candidate = raw.strip()
    if candidate.startswith("```json") and candidate.endswith("```"):
        candidate = candidate[7:-3].strip()
    try:
        output = DomainUiOutput.model_validate_json(candidate)
    except (ValidationError, ValueError):
        # Preserve a valid answer if optional UI is malformed, never display UI metadata.
        try:
            decoded = json.loads(candidate)
            if isinstance(decoded, dict) and isinstance(decoded.get("answer"), str):
                return decoded["answer"]
        except (ValueError, TypeError):
            pass
        return raw if not candidate.startswith('{"answer"') else "Bạn vui lòng thử lại yêu cầu này."
    invocation.interaction_outputs[domain] = output
    return output.answer


class InteractionRuntime:
    def __init__(self, registry: InteractionRegistry, surfaces: SurfaceStore) -> None:
        self.registry = registry
        self.surfaces = surfaces

    @staticmethod
    def authorize_definition(definition: InteractionDefinition, ctx: TrustedTenantContext) -> None:
        if not settings.A2UI_INTERACTIONS_ENABLED:
            raise PermissionError("Interactions disabled")
        config = TenantInteractionConfig.model_validate(settings.A2UI_INTERACTION_TENANT_CONFIG.get(ctx.tenant_id, {}))
        if not config.enabled or definition.interaction_id in config.disabledInteractions:
            raise PermissionError("Interaction disabled for tenant")
        if definition.allowed_roles and not set(definition.allowed_roles).intersection(ctx.roles):
            raise PermissionError("Role not allowed")
        if definition.feature and definition.feature not in ctx.enabled_features:
            raise PermissionError("Feature unavailable")
        if definition.authenticated and (not ctx.user_access_token or ctx.source not in {"java-verified", "java-gateway"}):
            raise PermissionError("Cần đăng nhập để thực hiện thao tác này.")
        if definition.permission and not ctx.has_permission(definition.permission):
            raise PermissionError("Tài khoản chưa có quyền thực hiện thao tác này.")

    async def render(self, interaction_id: str, invocation: PresentationInvocationContext,
                     ctx: TrustedTenantContext, *, context: dict[str, Any] | None = None,
                     domain: str | None = None, skills: tuple[str, ...] = ()) -> list[dict[str, Any]]:
        definition = self.registry.require(interaction_id)
        if domain is not None and definition not in self.registry.scoped(domain, skills):
            raise PermissionError("Interaction outside domain/task scope")
        if domain is not None and definition.usage_check and not definition.usage_check(invocation.user_messages):
            raise PermissionError("Interaction usage condition not met")
        if domain is not None and context:
            # Prefill is an assertion by the model; keep only verbatim user-provided values.
            known = "\n".join(invocation.user_messages).casefold()
            prefill = context.get("prefill", {})
            context = {"prefill": {key: value for key, value in prefill.items()
                if isinstance(value, str) and value and value.casefold() in known}} if isinstance(prefill, dict) else {}
        self.authorize_definition(definition, ctx)
        if definition.evidence_tool and not any(
            entry.descriptor.source_tool == definition.evidence_tool
            and isinstance(entry.full_data, dict)
            and bool(entry.full_data.get("passages") or entry.full_data.get("facts"))
            for entry in invocation.data.values()
        ):
            raise PermissionError("Interaction requires policy evidence")
        owner = (ctx.tenant_id, ctx.user_id, invocation.session_id)
        if definition.cooldown_seconds and self.surfaces.recently_presented(owner, interaction_id, definition.cooldown_seconds):
            return []
        if self.surfaces.has_active_interaction(owner, definition.exclusive_group):
            return []
        plan = definition.build_plan(context or {})
        return await self._materialize(plan, invocation, {
            "id": interaction_id, "version": definition.version, "status": "ACTIVE",
            "group": definition.exclusive_group, "expires": monotonic() + definition.ttl_seconds,
            "domain": definition.domain,
            "created": monotonic(),
            "open_target": definition.open_target,
            "field_keys": [f.field_key for f in plan.fields],
            "attribution": {"referralJourneyToken": invocation.referral_journey_token} if invocation.referral_journey_token else {},
        })

    async def _materialize(self, plan: FormPresentationPlan, invocation: PresentationInvocationContext,
                           metadata: dict[str, Any]) -> list[dict[str, Any]]:
        result = await presentation_orchestrator.render_plan(plan, invocation)
        if result.status != "SUCCESS":
            logger.info("interaction.compile rejected codes=%s", [i.code for i in result.issues])
            return []
        supported = invocation.capabilities.supported_component_types
        if supported and not set(result.component_types).issubset(supported):
            logger.info("interaction.compile rejected codes=CLIENT_COMPONENT_UNSUPPORTED")
            return []
        self.surfaces.remember(tenant_id=invocation.tenant_id, user_id=invocation.user_id,
                               session_id=invocation.session_id, messages=result.messages)
        for surface_id in result.surface_ids:
            self.surfaces.bind_interaction(invocation.tenant_id, surface_id, metadata)
        logger.info("interaction.render mode=%s id=%s", metadata.get("mode", "BUSINESS_INTERACTION"), metadata["id"])
        return [{"type": "a2ui", "messages": result.messages}]

    async def proposals(self, invocation: PresentationInvocationContext,
                        ctx: TrustedTenantContext) -> list[dict[str, Any]]:
        blocks: list[dict[str, Any]] = []
        config = TenantInteractionConfig.model_validate(settings.A2UI_INTERACTION_TENANT_CONFIG.get(ctx.tenant_id, {}))
        if not settings.A2UI_INTERACTIONS_ENABLED or not config.enabled:
            return blocks
        # Stable order independent of branch completion order; at most one active form.
        for domain, output in sorted(invocation.interaction_outputs.items()):
            if domain not in invocation.interaction_scopes:
                continue
            if output.dismiss_interactions:
                self.surfaces.dismiss_owned((ctx.tenant_id, ctx.user_id, invocation.session_id))
                continue
            for proposal in output.interaction_proposals:
                try:
                    blocks.extend(await self.render(proposal.interaction_id, invocation, ctx,
                        context=proposal.context, domain=domain,
                        skills=invocation.interaction_scopes.get(domain, ())))
                except (ValueError, PermissionError) as exc:
                    logger.info("interaction.proposal rejected domain=%s reason=%s", domain, str(exc).splitlines()[0][:160])
            plan = output.adaptive_interaction
            if plan is not None:
                try:
                    self._validate_adaptive(plan)
                    if not blocks:
                        blocks.extend(await self._materialize(plan, invocation, {
                            "id": "conversation.adaptive", "status": "ACTIVE", "group": "adaptive",
                            "expires": monotonic() + 900, "mode": "ADAPTIVE_INTERACTION",
                            "plan": plan.model_dump(by_alias=True),
                        }))
                except ValueError:
                    logger.info("interaction.adaptive rejected domain=%s", domain)
        return blocks

    @staticmethod
    def _validate_adaptive(plan: FormPresentationPlan) -> None:
        actions = [*plan.actions, *([plan.submit_action] if plan.submit_action else [])]
        if (plan.component not in ADAPTIVE_COMPONENTS or len(plan.fields) > 5
            or plan.submit_action is None
            or any(f.component not in ADAPTIVE_FIELDS for f in plan.fields)
            or any(a.action_ref != ADAPTIVE_ACTION for a in actions)):
            raise ValueError("Adaptive UI only accepts conversation responses")

    async def dispatch(self, record: SurfaceRecord, action: RendererAction,
                       invocation: PresentationInvocationContext, ctx: TrustedTenantContext) -> tuple[list[dict[str, Any]], str | None]:
        """Caller holds record.action_lock from ownership check through response commit."""
        metadata = record.interaction
        if not metadata:
            raise ValueError("Unmanaged interaction")
        if monotonic() >= metadata["expires"]:
            metadata["status"] = "EXPIRED"
            raise ValueError("Interaction expired")
        if metadata["status"] in {"COMPLETED", "DISMISSED"}:
            raise ValueError("Interaction already completed")
        action_definition = action_registry.require([action.name])[0]
        if action.name == "interaction.dismiss":
            metadata["status"] = "DISMISSED"
            metadata.pop("pending", None)
            return [{"type": "markdown", "text": "Đã đóng biểu mẫu. Bạn có thể tiếp tục trò chuyện."}], None
        if action_definition.kind == "AGENT_EVENT":
            self._validate_adaptive_value(record, action.context.get("value"))
            metadata["status"] = "COMPLETED"
            return [], "Người dùng trả lời câu hỏi tương tác: " + json.dumps(action.context.get("value"), ensure_ascii=False)
        # Navigation targets are declared server-side, never supplied by the model/client.
        target = metadata.get("open_target")
        if action.name == "interaction.edit" and "pending" in metadata:
            target = metadata["id"]
        if action_definition.kind == "UI_LOCAL" and target:
            metadata["status"] = "COMPLETED"
            try:
                invocation.referral_journey_token = metadata.get("attribution", {}).get("referralJourneyToken")
                blocks = await self.render(target, invocation, ctx,
                    context={"prefill": metadata.get("pending", {})})
                if not blocks:
                    raise ValueError("Không thể mở biểu mẫu. Bạn vui lòng thử lại.")
            except Exception:
                metadata["status"] = "ACTIVE"
                raise
            return blocks, None
        definition = self.registry.require(metadata["id"])
        self.authorize_definition(definition, ctx)
        if action_definition.kind != "BUSINESS_ACTION" or action_definition.handler is None:
            raise ValueError("No deterministic handler")
        if action_definition.payload_schema is None:
            raise ValueError("Missing business contract")
        value = action.context.get("value")
        if "pending" in metadata:
            if value is False:
                metadata["status"] = "DISMISSED"
                metadata.pop("pending", None)
                return [{"type": "markdown", "text": "Đã hủy gửi đăng ký."}], None
            if value is not True:
                raise ValueError("Explicit confirmation required")
            payload = metadata["pending"]
        else:
            if not isinstance(value, dict):
                raise ValueError("Expected form payload")
            allowed = metadata.get("field_keys", [])
            if any(key not in allowed for key in value):
                raise ValueError("Unknown form field")
            payload = action_definition.payload_schema.model_validate(value).model_dump(mode="json")
            if action_definition.confirmation_required:
                plan = FormPresentationPlan.model_validate({
                    "component": "confirmation", "title": "Xác nhận gửi thông tin",
                    "description": "\n".join(f"{k}: {v}" for k, v in value.items() if v),
                    "submitAction": {"actionRef": action.name, "label": "Xác nhận gửi"},
                    "cancelLabel": "Hủy",
                    "actions": [{"actionRef": "interaction.edit", "label": "Sửa thông tin"}],
                })
                metadata["status"] = "COMPLETED"
                confirmation = {**metadata, "status": "ACTIVE", "pending": payload}
                blocks = await self._materialize(plan, invocation, confirmation)
                if not blocks:
                    metadata["status"] = "ACTIVE"
                    raise ValueError("Không thể hiển thị xác nhận. Vui lòng thử lại.")
                return blocks, None
        # Do not allow client-controlled attribution to replace trusted journey data.
        payload.update(metadata.get("attribution", {}))
        metadata["status"] = "SUBMITTING"
        try:
            with tenant_context_scope(ctx):
                result = await action_definition.handler(payload)
        except Exception:
            metadata["status"] = "FAILED"
            raise
        success = result.get("success") is True
        metadata["status"] = "COMPLETED" if success else "FAILED"
        if success:
            metadata.pop("pending", None)
        logger.info("interaction.action id=%s success=%s", action.name, success)
        if not success:
            # Keep the same client form and its draft editable on recoverable failures.
            raise ValueError(result.get("message", "Không thể hoàn tất thao tác."))
        return [{"type": "markdown", "text": result["message"]}], None

    @staticmethod
    def _validate_adaptive_value(record: SurfaceRecord, value: Any) -> None:
        encoded = json.dumps(value, ensure_ascii=False)
        if len(encoded) > 4000:
            raise ValueError("Conversation response too large")
        plan = FormPresentationPlan.model_validate(record.interaction["plan"])
        if plan.fields:
            if not isinstance(value, dict) or set(value) - {f.field_key for f in plan.fields}:
                raise ValueError("Invalid conversation fields")
            for field in plan.fields:
                item = value.get(field.field_key)
                if field.required and (item is None or item == "" or item == []):
                    raise ValueError("Missing required conversation input")
                if item is None:
                    continue
                if field.component in {"number_input", "slider"}:
                    if isinstance(item, bool) or not isinstance(item, (int, float)):
                        raise ValueError("Expected numeric input")
                    if field.min_value is not None and item < field.min_value or field.max_value is not None and item > field.max_value:
                        raise ValueError("Input outside range")
                elif field.options:
                    allowed = {o.value for o in field.options}
                    choices = item if isinstance(item, list) else [item]
                    if any(not isinstance(c, str) or c not in allowed for c in choices):
                        raise ValueError("Invalid conversation option")
                elif not isinstance(item, str):
                    raise ValueError("Expected text input")
        elif plan.options:
            allowed = {o.value for o in plan.options}
            choices = value if isinstance(value, list) else [value]
            if any(not isinstance(c, str) or c not in allowed for c in choices):
                raise ValueError("Invalid conversation option")
