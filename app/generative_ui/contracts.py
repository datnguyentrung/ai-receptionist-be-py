"""Small public contracts for deferred, data-backed presentation."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import BaseModel, Field

PresentationPreference = Literal["AUTO", "TEXT_ONLY", "UI_ALLOWED"]
PresentationCapability = Literal[
    "COLLECTION",
    "COMPARISON",
    "DETAIL",
    "SELECTION",
    "FORM",
    "VISUALIZATION",
    "TIMELINE",
    "CUSTOM",
]


class ProvenanceRef(BaseModel):
    source: str
    locator: str | None = None


class BusinessDataDescriptor(BaseModel):
    data_ref: str = Field(alias="dataRef")
    entity_type: str = Field(alias="entityType")
    schema_version: str = Field(default="1", alias="schemaVersion")
    source_tool: str = Field(alias="sourceTool")
    branch_id: str = Field(alias="branchId")
    item_count: int | None = Field(default=None, alias="itemCount")
    available_fields: list[str] = Field(default_factory=list, alias="availableFields")
    comparable_fields: list[str] = Field(default_factory=list, alias="comparableFields")
    provenance: list[ProvenanceRef] = Field(default_factory=list)
    compact_preview: Any = Field(default=None, alias="compactPreview")

    model_config = {"populate_by_name": True}


class RenderRequest(BaseModel):
    capability: PresentationCapability
    data_refs: list[str] = Field(min_length=1, alias="dataRefs")
    entity_ids: list[str] = Field(default_factory=list, alias="entityIds")
    fields: list[str] = Field(default_factory=list)
    title: str | None = Field(default=None, max_length=240)
    user_goal: str | None = Field(default=None, alias="userGoal", max_length=1000)
    layout_hint: str | None = Field(default=None, alias="layoutHint", max_length=120)
    interaction_required: bool = Field(default=False, alias="interactionRequired")
    action_ids: list[str] = Field(default_factory=list, alias="actionIds")

    model_config = {"populate_by_name": True, "extra": "forbid"}


class RenderResult(BaseModel):
    status: Literal["RENDERED", "SKIPPED", "FALLBACK"]
    artifact_id: str | None = Field(default=None, alias="artifactId")
    surface_ids: list[str] = Field(default_factory=list, alias="surfaceIds")
    strategy: Literal["TEMPLATE", "COMPOSABLE", "DYNAMIC"] | None = None
    component_types: list[str] = Field(default_factory=list, alias="componentTypes")
    fallback_reason: str | None = Field(default=None, alias="fallbackReason")
    messages: list[dict[str, Any]] = Field(default_factory=list, exclude=True)

    model_config = {"populate_by_name": True}


class MarkdownDraft(BaseModel):
    type: Literal["markdown"] = "markdown"
    text: str


class DeferredRenderRequest(BaseModel):
    type: Literal["render_request"] = "render_request"
    request: RenderRequest


DraftBlock = MarkdownDraft | DeferredRenderRequest


class ResponseDraft(BaseModel):
    blocks: list[DraftBlock] = Field(default_factory=list)


class DataRegistryEntry(BaseModel):
    descriptor: BusinessDataDescriptor
    full_data: Any
    tenant_id: str
    user_id: str
    session_id: str
    invocation_id: str
    fingerprint: str
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
