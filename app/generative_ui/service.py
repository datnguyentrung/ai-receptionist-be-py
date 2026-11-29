"""Deep module interface for response compilation and renderer actions."""

from __future__ import annotations

import json
from functools import lru_cache
from typing import Any

from app.core.config import settings
from app.core.observability import observe_span
from app.generative_ui.catalog import catalog_manifest, load_catalog
from app.generative_ui.compiler import compile_response
from app.generative_ui.models import ClientCapabilities, RendererAction
from app.generative_ui.surface_store import SurfaceRecord, SurfaceStore
from app.generative_ui.presentation_policy import (
    decide_presentation_mode,
    PresentationMode,
)
from app.core.observability import set_span_output
from app.utils.ingestion_logger import write_raw_trace


class GenerativeUiService:
    def __init__(self) -> None:
        self.surfaces = SurfaceStore()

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


@lru_cache(maxsize=1)
def get_generative_ui_service() -> GenerativeUiService:
    return GenerativeUiService()
