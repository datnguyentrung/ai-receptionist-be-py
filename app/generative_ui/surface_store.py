"""Process-local surface ownership and idempotency store.

The current ADK runner is also process-local. This adapter deliberately shares that
lifecycle and can later be replaced by Redis without changing API handlers.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from app.generative_ui.validator import A2uiValidationFailure, declared_action


@dataclass
class SurfaceRecord:
    tenant_id: str
    user_id: str
    session_id: str
    surface_id: str
    components: list[dict[str, Any]]
    data_model: dict[str, Any]
    processed_events: dict[str, dict[str, Any]] = field(default_factory=dict)


class SurfaceStore:
    def __init__(self) -> None:
        self._records: dict[tuple[str, str], SurfaceRecord] = {}

    def remember(
        self, *, tenant_id: str, user_id: str, session_id: str, messages: list[dict[str, Any]]
    ) -> None:
        for message in messages:
            surface = message.get("createSurface")
            if not isinstance(surface, dict):
                continue
            surface_id = str(surface["surfaceId"])
            self._records[(tenant_id, surface_id)] = SurfaceRecord(
                tenant_id=tenant_id,
                user_id=user_id,
                session_id=session_id,
                surface_id=surface_id,
                components=list(surface.get("components") or []),
                data_model=dict(surface.get("dataModel") or {}),
            )

    def authorize(
        self,
        *,
        tenant_id: str,
        user_id: str,
        session_id: str,
        surface_id: str,
        component_id: str,
        action_name: str,
        event_id: str,
    ) -> tuple[SurfaceRecord, dict[str, Any] | None]:
        record = self._records.get((tenant_id, surface_id))
        if record is None:
            raise A2uiValidationFailure("Unknown or expired surface")
        if record.user_id != user_id or record.session_id != session_id:
            raise A2uiValidationFailure("Surface does not belong to this session")
        if not declared_action(record.components, component_id, action_name):
            raise A2uiValidationFailure("Action was not declared by source component")
        return record, record.processed_events.get(event_id)

    def commit(self, record: SurfaceRecord, event_id: str, response: dict[str, Any]) -> None:
        record.processed_events[event_id] = response
