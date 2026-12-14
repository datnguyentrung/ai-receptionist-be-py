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
    action_lock: asyncio.Lock = field(default_factory=asyncio.Lock)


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

    def commit(
        self, record: SurfaceRecord, event_id: str, response: dict[str, Any]
    ) -> None:
        with self._lock:
            record.processed_events[event_id] = response
            record.touched_at = monotonic()
            while len(record.processed_events) > 100:
                record.processed_events.pop(next(iter(record.processed_events)))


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
