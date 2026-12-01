"""Deterministic orchestrator turning Semantic Presentation Plans into validated A2UI."""

from __future__ import annotations

import time
from typing import Any
from uuid import uuid4

from app.core.observability import observe_span, set_span_output
from app.generative_ui.action_registry import action_registry
from app.generative_ui.catalog import load_catalog
from app.generative_ui.contracts import RenderRequest, RenderResult
from app.generative_ui.invocation_context import PresentationInvocationContext
from app.generative_ui.presentation.compiler import (
    A2UICompiler,
    CompilationContext,
)
from app.generative_ui.presentation.dataset_registry import (
    is_internal_or_technical_field,
)
from app.generative_ui.presentation.fallback import simplify_presentation_plan
from app.generative_ui.presentation.models import (
    CollectionPresentationPlan,
    FieldProjection,
    PresentationPlan,
    PresentationResult,
    PresentationStatus,
    TablePresentationPlan,
    ValidationIssue,
)
from app.generative_ui.presentation.validator import PresentationValidator
from app.generative_ui.presentation_policy import (
    PresentationEligibility,
    evaluate_presentation_eligibility,
)
from app.generative_ui.validator import A2uiValidationFailure, validate_a2ui_messages


def is_internal_field(key: str) -> bool:
    """Return True for technical IDs and audit metadata that must not appear on UI."""
    return is_internal_or_technical_field(key)


def sanitize_display_record(record: dict[str, Any]) -> dict[str, Any]:
    """Strip technical IDs and audit fields before rendering."""
    return {k: v for k, v in record.items() if not is_internal_field(k)}


class PresentationOrchestrator:
    """Validate PresentationPlan, compile deterministically, and validate against catalog."""

    def __init__(
        self,
        validator: PresentationValidator | None = None,
        compiler: A2UICompiler | None = None,
    ) -> None:
        self.validator = validator or PresentationValidator()
        self.compiler = compiler or A2UICompiler()

    async def render_plan(
        self,
        plan: PresentationPlan,
        invocation: PresentationInvocationContext,
        *,
        eligibility: PresentationEligibility | None = None,
        message_id: str | None = None,
        locale: str = "vi-VN",
    ) -> PresentationResult:
        """Validate, compile, and catalog-check one Semantic Presentation Plan (0 LLM calls)."""
        if not invocation.a2ui_enabled or invocation.preference == "TEXT_ONLY":
            return PresentationResult(
                status=PresentationStatus.DISABLED,
                issues=[
                    ValidationIssue(
                        code="A2UI_DISABLED",
                        message="A2UI is disabled or TEXT_ONLY requested",
                    )
                ],
            )

        resolved_eligibility = eligibility or evaluate_presentation_eligibility(
            a2ui_enabled=invocation.a2ui_enabled,
            preference=invocation.preference,
            client_capabilities=invocation.capabilities,
            available_dataset_refs=[
                d["datasetRef"]
                for d in invocation.dataset_registry.list_available_datasets()
            ],
            available_action_refs=list(action_registry.action_ids()),
        )
        if not resolved_eligibility.enabled:
            return PresentationResult(
                status=PresentationStatus.DISABLED,
                issues=[
                    ValidationIssue(
                        code=resolved_eligibility.reason or "A2UI_DISABLED",
                        message="Presentation policy disabled UI for this request",
                    )
                ],
            )

        with observe_span(
            "presentation.validate",
            as_type="chain",
            attributes={"component": plan.component},
        ) as val_span:
            validation = self.validator.validate(
                plan,
                registry=invocation.dataset_registry,
                eligibility=resolved_eligibility,
                tenant_id=invocation.tenant_id,
                request_id=invocation.invocation_id,
            )
            set_span_output(
                val_span,
                {
                    "valid": validation.valid,
                    "issue_count": len(validation.issues),
                },
            )

        if not validation.valid or validation.validated_plan is None:
            first_code = validation.issues[0].code if validation.issues else ""
            status = (
                PresentationStatus.DATASET_NOT_FOUND
                if first_code in {"DATASET_NOT_FOUND", "DATASET_NOT_ELIGIBLE"}
                else PresentationStatus.UNSUPPORTED_COMPONENT
                if first_code in {"UNSUPPORTED_COMPONENT", "COMPONENT_NOT_ELIGIBLE"}
                else PresentationStatus.INVALID_PLAN
            )
            return PresentationResult(status=status, issues=validation.issues)

        result = await self._compile_and_validate_catalog(
            validation.validated_plan,
            invocation=invocation,
            message_id=message_id or f"msg_{uuid4().hex[:12]}",
            locale=locale,
            simplified=False,
        )
        if result.status == PresentationStatus.SUCCESS:
            return result

        # Try deterministic simplification if safe
        simplified_plan = simplify_presentation_plan(validation.validated_plan)
        if simplified_plan is not None:
            simplified_val = self.validator.validate(
                simplified_plan,
                registry=invocation.dataset_registry,
                eligibility=resolved_eligibility,
                tenant_id=invocation.tenant_id,
                request_id=invocation.invocation_id,
            )
            if simplified_val.valid and simplified_val.validated_plan is not None:
                simplified_res = await self._compile_and_validate_catalog(
                    simplified_val.validated_plan,
                    invocation=invocation,
                    message_id=message_id or f"msg_{uuid4().hex[:12]}",
                    locale=locale,
                    simplified=True,
                )
                if simplified_res.status == PresentationStatus.SUCCESS:
                    return simplified_res

        return result

    async def _compile_and_validate_catalog(
        self,
        plan: PresentationPlan,
        *,
        invocation: PresentationInvocationContext,
        message_id: str,
        locale: str,
        simplified: bool,
    ) -> PresentationResult:
        loaded_catalog = load_catalog()
        comp_ctx = CompilationContext(
            request_id=invocation.invocation_id,
            message_id=message_id,
            tenant_id=invocation.tenant_id,
            locale=locale,
            catalog_id=loaded_catalog.catalog_id,
            wire_version="1.0",
            registry=invocation.dataset_registry,
        )
        compile_started = time.perf_counter()
        with observe_span(
            "a2ui.compile",
            as_type="chain",
            attributes={"component": plan.component, "simplified": simplified},
        ) as comp_span:
            compilation = self.compiler.compile(plan, comp_ctx)
            compile_ms = round((time.perf_counter() - compile_started) * 1000, 2)
            set_span_output(
                comp_span,
                {
                    "component": plan.component,
                    "surface_count": len(compilation.surface_ids),
                    "compile_success": compilation.success,
                    "compilation_latency_ms": compile_ms,
                },
            )

        if not compilation.success:
            return PresentationResult(
                status=PresentationStatus.COMPILATION_ERROR,
                issues=compilation.issues,
                simplified=simplified,
            )

        with observe_span(
            "a2ui.catalog_validate",
            as_type="chain",
            attributes={"catalog_id": loaded_catalog.catalog_id},
        ) as cat_span:
            try:
                validate_a2ui_messages(compilation.messages)
                set_span_output(cat_span, {"valid": True})
            except (A2uiValidationFailure, ValueError, TypeError) as exc:
                set_span_output(cat_span, {"valid": False, "error": str(exc)})
                return PresentationResult(
                    status=PresentationStatus.CATALOG_INVALID,
                    issues=[
                        ValidationIssue(
                            code="CATALOG_VALIDATION_FAILED",
                            message=str(exc),
                        )
                    ],
                    simplified=simplified,
                )

        await invocation.register_artifact(compilation.messages)
        return PresentationResult(
            status=PresentationStatus.SUCCESS,
            messages=compilation.messages,
            surfaceIds=compilation.surface_ids,
            componentTypes=compilation.component_types,
            simplified=simplified,
        )

    async def render(
        self,
        request: RenderRequest,
        invocation: PresentationInvocationContext,
    ) -> RenderResult:
        """Legacy RenderRequest adapter: delegates to deterministic plan compilation when labels exist, never falls back to raw DTO tables."""
        with observe_span(
            "presentation.render_request",
            as_type="chain",
            attributes={"presentation.capability": request.capability},
        ) as span:
            result = await self._render_legacy_request(request, invocation)
            set_span_output(
                span,
                result.model_dump(by_alias=True, exclude={"messages"}),
            )
            return result

    async def _render_legacy_request(
        self,
        request: RenderRequest,
        invocation: PresentationInvocationContext,
    ) -> RenderResult:
        if not invocation.a2ui_enabled or invocation.preference == "TEXT_ONLY":
            return RenderResult(status="SKIPPED", fallbackReason="A2UI_NOT_ALLOWED")
        if not await invocation.claim_render(request.model_dump(mode="json")):
            return RenderResult(
                status="SKIPPED", fallbackReason="DUPLICATE_RENDER_REQUEST"
            )
        try:
            action_registry.require(request.action_ids)
            dataset_ref = request.data_refs[0]
            dataset = invocation.dataset_registry.resolve(
                dataset_ref,
                tenant_id=invocation.tenant_id,
                request_id=invocation.invocation_id,
            )
            allowed_fields = [
                f
                for f in request.fields
                if f in dataset.displayable_field_paths()
            ]
            if not allowed_fields:
                # Never project arbitrary raw DTO scalar fields without semantic selection
                return RenderResult(
                    status="FALLBACK",
                    fallbackReason="SEMANTIC_PLAN_REQUIRED",
                )

            component_name = (
                "comparison_table"
                if request.capability == "COMPARISON"
                else "card_list"
                if request.capability in {"COLLECTION", "SELECTION"}
                else "data_table"
            )
            if component_name in {"data_table", "comparison_table"}:
                plan: PresentationPlan = TablePresentationPlan(
                    component=component_name,  # type: ignore[arg-type]
                    title=request.title,
                    datasetRef=dataset.dataset_id,
                    columns=[
                        FieldProjection(sourcePath=f, label=f)
                        for f in allowed_fields
                    ],
                )
            else:
                plan = CollectionPresentationPlan(
                    component="card_list",
                    title=request.title,
                    datasetRef=dataset.dataset_id,
                    primaryField=FieldProjection(
                        sourcePath=allowed_fields[0], label=allowed_fields[0]
                    ),
                    secondaryFields=[
                        FieldProjection(sourcePath=f, label=f)
                        for f in allowed_fields[1:]
                    ],
                )

            pres = await self.render_plan(plan, invocation)
            if pres.status != PresentationStatus.SUCCESS:
                reason = pres.issues[0].code if pres.issues else pres.status.value
                return RenderResult(status="FALLBACK", fallbackReason=reason)

            return RenderResult(
                status="RENDERED",
                surfaceIds=pres.surface_ids,
                strategy="TEMPLATE",
                componentTypes=pres.component_types,
                messages=pres.messages,
            )
        except (KeyError, ValueError, PermissionError, TypeError) as exc:
            return RenderResult(
                status="FALLBACK",
                fallbackReason=f"{type(exc).__name__}: {exc}",
            )


presentation_orchestrator = PresentationOrchestrator()


__all__ = [
    "PresentationOrchestrator",
    "is_internal_field",
    "presentation_orchestrator",
    "sanitize_display_record",
]
