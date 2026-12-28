"""Process-local surface ownership and idempotency store.

The current ADK runner is also process-local. This adapter deliberately shares that
lifecycle and can later be replaced by Redis without changing API handlers.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from threading import RLock
from time import monotonic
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
    touched_at: float = field(default_factory=monotonic)
    interaction: dict[str, Any] = field(default_factory=dict)
    action_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    completed_response: dict[str, Any] | None = None
    completed_fingerprint: str = ""


class SurfaceStore:
    def __init__(self, *, ttl_seconds: float = 3600, max_records: int = 1000) -> None:
        self._records: dict[tuple[str, str], SurfaceRecord] = {}
        self._ttl_seconds = ttl_seconds
        self._max_records = max_records
        self._lock = RLock()

    def _prune(self) -> None:
        cutoff = monotonic() - self._ttl_seconds
        expired = [
            key for key, record in self._records.items() if record.touched_at < cutoff
        ]
        for key in expired:
            self._records.pop(key, None)
        overflow = len(self._records) - self._max_records
        if overflow > 0:
            oldest = sorted(
                self._records, key=lambda key: self._records[key].touched_at
            )
            for key in oldest[:overflow]:
                self._records.pop(key, None)

    def remember(
        self,
        *,
        tenant_id: str,
        user_id: str,
        session_id: str,
        messages: list[dict[str, Any]],
    ) -> None:
        with self._lock:
            self._prune()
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
            self._prune()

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
        with self._lock:
            self._prune()
            record = self._records.get((tenant_id, surface_id))
            if record is None:
                raise A2uiValidationFailure("Unknown or expired surface")
            if record.user_id != user_id or record.session_id != session_id:
                raise A2uiValidationFailure("Surface does not belong to this session")
            if not declared_action(record.components, component_id, action_name):
                raise A2uiValidationFailure(
                    "Action was not declared by source component"
                )
            record.touched_at = monotonic()
            return record, record.processed_events.get(event_id)

    def has_active_interaction(self, owner: tuple[str, str, str], group: str) -> bool:
        with self._lock:
            self._prune()
            return any(
                (r.tenant_id, r.user_id, r.session_id) == owner
                and r.interaction.get("group") == group
                and r.interaction.get("status") in {"ACTIVE", "SUBMITTING", "FAILED"}
                and r.interaction.get("expires", 0) > monotonic()
                for r in self._records.values()
            )

    def bind_interaction(self, tenant_id: str, surface_id: str, metadata: dict[str, Any]) -> None:
        with self._lock:
            self._records[(tenant_id, surface_id)].interaction = dict(metadata)

    def recently_presented(self, owner: tuple[str, str, str], interaction_id: str, seconds: int) -> bool:
        with self._lock:
            self._prune()
            return any((r.tenant_id, r.user_id, r.session_id) == owner
                and r.interaction.get("id") == interaction_id
                and monotonic() - r.interaction.get("created", 0) < seconds
                for r in self._records.values())

    def dismiss_owned(self, owner: tuple[str, str, str]) -> None:
        with self._lock:
            for record in self._records.values():
                if (record.tenant_id, record.user_id, record.session_id) == owner and record.interaction.get("status") in {"ACTIVE", "FAILED"}:
                    record.interaction["status"] = "DISMISSED"
                    record.interaction.pop("pending", None)

    def interaction_snapshot(self, owner: tuple[str, str, str], catalog_id: str) -> list[dict[str, Any]]:
        """Resume only this owner's live surfaces; never expose pending action payloads."""
        with self._lock:
            self._prune()
            result = []
            for record in self._records.values():
                if (record.tenant_id, record.user_id, record.session_id) != owner or not record.interaction:
                    continue
                metadata = record.interaction
                if metadata["expires"] <= monotonic():
                    metadata["status"] = "EXPIRED"
                    metadata.pop("pending", None)
                result.append({"surfaceId": record.surface_id, "interactionId": metadata["id"],
                    "status": metadata["status"],
                    "messages": [{"version": "1.0", "createSurface": {
                        "surfaceId": record.surface_id, "catalogId": catalog_id,
                        "components": record.components, "dataModel": record.data_model,
                    }}] if metadata["status"] in {"ACTIVE", "FAILED"} else []})
            return result

    def commit(
        self, record: SurfaceRecord, event_id: str, response: dict[str, Any]
    ) -> None:
        with self._lock:
            record.processed_events[event_id] = response
            record.touched_at = monotonic()
            while len(record.processed_events) > 100:
                record.processed_events.pop(next(iter(record.processed_events)))

    def evict_user(self, user_id: str) -> int:
        """Remove all surface records belonging to a deleted/blocked user across all tenants."""
        if not user_id:
            return 0
        with self._lock:
            keys = [k for k, r in self._records.items() if r.user_id == user_id]
            for key in keys:
                self._records.pop(key, None)
            return len(keys)


class ActionIdempotencyStore:
    """Stateless-surface idempotency and concurrency guard for BUSINESS_ACTION."""

    def __init__(self, *, ttl_seconds: float = 3600, max_records: int = 2000) -> None:
        self._entries: dict[tuple[str, str, str], tuple[float, dict[str, Any]]] = {}
        self._locks: dict[tuple[str, str, str], asyncio.Lock] = {}
        self._ttl_seconds = ttl_seconds
        self._max_records = max_records
        self._lock = RLock()

    def _prune(self) -> None:
        cutoff = monotonic() - self._ttl_seconds
        expired = [k for k, (ts, _) in self._entries.items() if ts < cutoff]
        for k in expired:
            self._entries.pop(k, None)
            self._locks.pop(k, None)
        overflow = len(self._entries) - self._max_records
        if overflow > 0:
            oldest = sorted(self._entries, key=lambda k: self._entries[k][0])
            for k in oldest[:overflow]:
                self._entries.pop(k, None)
                self._locks.pop(k, None)

    def get_lock(self, tenant_id: str, user_id: str, event_id: str) -> asyncio.Lock:
        key = (tenant_id, user_id, event_id)
        with self._lock:
            lock = self._locks.get(key)
            if lock is None:
                lock = asyncio.Lock()
                self._locks[key] = lock
            return lock

    def get(self, tenant_id: str, user_id: str, event_id: str) -> dict[str, Any] | None:
        key = (tenant_id, user_id, event_id)
        with self._lock:
            self._prune()
            entry = self._entries.get(key)
            if entry is None:
                return None
            _, result = entry
            self._entries[key] = (monotonic(), result)
            return dict(result)

    def put(self, tenant_id: str, user_id: str, event_id: str, result: dict[str, Any]) -> None:
        key = (tenant_id, user_id, event_id)
        with self._lock:
            self._prune()
            self._entries[key] = (monotonic(), dict(result))
            self._prune()

    def evict_user(self, user_id: str) -> int:
        """Remove all idempotency entries and locks belonging to a deleted/blocked user."""
        if not user_id:
            return 0
        with self._lock:
            keys = [k for k in self._entries if k[1] == user_id]
            lock_keys = [k for k in self._locks if k[1] == user_id]
            for key in keys:
                self._entries.pop(key, None)
            for key in lock_keys:
                self._locks.pop(key, None)
            return len(keys)
