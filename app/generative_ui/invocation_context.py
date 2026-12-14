"""Invocation-scoped data and artifact registry shared by parallel ADK tasks."""

from __future__ import annotations

import asyncio
import hashlib
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from contextvars import ContextVar, Token
from dataclasses import dataclass, field
from typing import Any
from uuid import uuid4

from app.generative_ui.contracts import (
    BusinessDataDescriptor,
    DataRegistryEntry,
    PresentationPreference,
    ProvenanceRef,
)
from app.generative_ui.models import ClientCapabilities
from app.generative_ui.presentation.dataset_registry import (
    DatasetRegistry,
    extract_records_from_payload,
    is_internal_or_technical_field,
)


def _json_fingerprint(value: Any) -> str:
    encoded = json.dumps(
        value, ensure_ascii=False, sort_keys=True, default=str
    ).encode()
    return hashlib.sha256(encoded).hexdigest()


def _records(value: Any) -> list[dict[str, Any]]:
    return extract_records_from_payload(value)


def _fields(records: list[dict[str, Any]]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for record in records[:25]:
        for key, item in record.items():
            if (
                key not in seen
                and not is_internal_or_technical_field(key)
                and isinstance(item, (str, int, float, bool, type(None)))
            ):
                seen.add(key)
                result.append(key)
    return result[:20]


@dataclass(slots=True)
class PresentationInvocationContext:
    tenant_id: str
    user_id: str
    session_id: str
    invocation_id: str
    a2ui_enabled: bool
    capabilities: ClientCapabilities
    preference: PresentationPreference = "AUTO"
    data: dict[str, DataRegistryEntry] = field(default_factory=dict)
    artifacts: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    fingerprints: dict[str, str] = field(default_factory=dict)
    render_fingerprints: set[str] = field(default_factory=set)
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    dataset_registry: DatasetRegistry = field(init=False)
    composer_state: Any = field(default=None)
    interaction_outputs: dict[str, Any] = field(default_factory=dict)
    interaction_scopes: dict[str, tuple[str, ...]] = field(default_factory=dict)
    trusted_context: Any = field(default=None, repr=False)
    referral_journey_token: str | None = field(default=None, repr=False)
    user_messages: list[str] = field(default_factory=list, repr=False)
    ui_validation_failed: bool = False

    def __post_init__(self) -> None:
        self.dataset_registry = DatasetRegistry(
            request_id=self.invocation_id,
            tenant_id=self.tenant_id,
            user_id=self.user_id,
            session_id=self.session_id,
        )

    async def register_data(
        self,
        *,
        source_tool: str,
        entity_type: str,
        branch_id: str,
        full_data: Any,
        compact_preview: Any,
        provenance: list[ProvenanceRef] | None = None,
    ) -> BusinessDataDescriptor:
        descriptor, _, _ = await self.register_data_result(
            source_tool=source_tool,
            entity_type=entity_type,
            branch_id=branch_id,
            full_data=full_data,
            compact_preview=compact_preview,
            provenance=provenance,
        )
        return descriptor

    async def register_data_result(
        self,
        *,
        source_tool: str,
        entity_type: str,
        branch_id: str,
        full_data: Any,
        compact_preview: Any,
        provenance: list[ProvenanceRef] | None = None,
    ) -> tuple[BusinessDataDescriptor, bool, str]:
        """Register trusted data and report whether canonical business records were reused."""
        records = _records(full_data)
        fingerprint = _json_fingerprint(
            {
                "sourceTool": source_tool,
                "entityType": entity_type,
                "records": records,
            }
        )
        async with self.lock:
            existing_ref = self.fingerprints.get(fingerprint)
            if existing_ref:
                return self.data[existing_ref].descriptor, True, fingerprint
            dataset_index = len(self.data) + 1
            dataset_id = f"dataset_{dataset_index:02d}"
            while dataset_id in self.data:
                dataset_index += 1
                dataset_id = f"dataset_{dataset_index:02d}"
            legacy_alias = f"dref_{uuid4().hex[:16]}"
            self.dataset_registry.register(
                source=source_tool,
                records=records,
                entity_type=entity_type,
                branch_id=branch_id,
                dataset_id=dataset_id,
                alias_ref=legacy_alias,
                metadata={"provenance": [p.model_dump() for p in (provenance or [])]},
            )
            available = _fields(records)
            descriptor = BusinessDataDescriptor(
                dataRef=dataset_id,
                entityType=entity_type,
                sourceTool=source_tool,
                branchId=branch_id,
                itemCount=len(records) if records else None,
                availableFields=available,
                comparableFields=available if len(records) > 1 else [],
                provenance=provenance or [ProvenanceRef(source=source_tool)],
                compactPreview=compact_preview,
            )
            entry = DataRegistryEntry(
                descriptor=descriptor,
                full_data=full_data,
                tenant_id=self.tenant_id,
                user_id=self.user_id,
                session_id=self.session_id,
                invocation_id=self.invocation_id,
                fingerprint=fingerprint,
            )
            self.data[dataset_id] = entry
            self.fingerprints[fingerprint] = dataset_id
            return descriptor, False, fingerprint

    async def resolve(self, data_refs: list[str]) -> list[DataRegistryEntry]:
        async with self.lock:
            entries: list[DataRegistryEntry] = []
            for data_ref in data_refs:
                entry = self.data.get(data_ref)
                if entry is None:
                    raise ValueError(f"Unknown or expired dataRef: {data_ref}")
                if (
                    entry.tenant_id != self.tenant_id
                    or entry.user_id != self.user_id
                    or entry.session_id != self.session_id
                    or entry.invocation_id != self.invocation_id
                ):
                    raise PermissionError("dataRef does not belong to this invocation")
                entries.append(entry)
            return entries

    async def register_artifact(self, messages: list[dict[str, Any]]) -> str:
        async with self.lock:
            artifact_id = f"artifact_{uuid4().hex[:16]}"
            self.artifacts[artifact_id] = messages
            return artifact_id

    async def claim_render(self, value: Any) -> bool:
        fingerprint = _json_fingerprint(value)
        async with self.lock:
            if fingerprint in self.render_fingerprints:
                return False
            self.render_fingerprints.add(fingerprint)
            return True


_CURRENT: ContextVar[PresentationInvocationContext | None] = ContextVar(
    "presentation_invocation", default=None
)


def current_presentation_invocation() -> PresentationInvocationContext | None:
    return _CURRENT.get()


@asynccontextmanager
async def presentation_invocation_scope(
    context: PresentationInvocationContext,
) -> AsyncIterator[PresentationInvocationContext]:
    token: Token[PresentationInvocationContext | None] = _CURRENT.set(context)
    try:
        yield context
    finally:
        _CURRENT.reset(token)
        context.data.clear()
        context.dataset_registry.clear()
        context.composer_state = None
        context.artifacts.clear()
        context.fingerprints.clear()
        context.render_fingerprints.clear()
        context.interaction_outputs.clear()
        context.interaction_scopes.clear()
