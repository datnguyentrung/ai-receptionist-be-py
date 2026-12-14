"""Application envelopes around the standard A2UI 1.0 wire messages."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class ClientCapabilities(BaseModel):
    supports_a2ui: bool = Field(default=False, alias="supportsA2ui")
    supported_protocol_versions: list[str] = Field(
        default_factory=list, alias="supportedProtocolVersions"
    )
    supported_catalog_ids: list[str] = Field(
        default_factory=list, alias="supportedCatalogIds"
    )
    supported_component_types: list[str] = Field(
        default_factory=list, alias="supportedComponentTypes"
    )

    model_config = ConfigDict(populate_by_name=True)


class A2uiChatRequest(BaseModel):
    referral_journey_token: str | None = Field(default=None, alias="referralJourneyToken", max_length=2048)
    message: str = Field(min_length=1, max_length=32_000)
    session_id: str | None = Field(default=None, alias="sessionId", max_length=200)
    conversation_id: str | None = Field(
        default=None, alias="conversationId", max_length=200
    )
    request_id: str | None = Field(default=None, alias="requestId", max_length=200)
    client_message_id: str | None = Field(
        default=None, alias="clientMessageId", max_length=200
    )
    capabilities: ClientCapabilities = Field(default_factory=ClientCapabilities)
    presentation_preference: Literal["AUTO", "TEXT_ONLY", "UI_ALLOWED"] = Field(
        default="AUTO", alias="presentationPreference"
    )

    model_config = ConfigDict(populate_by_name=True)


class MarkdownContentBlock(BaseModel):
    type: Literal["markdown"] = "markdown"
    text: str


class A2uiContentBlock(BaseModel):
    type: Literal["a2ui"] = "a2ui"
    messages: list[dict[str, Any]]


class ActionResult(BaseModel):
    kind: Literal["BUSINESS_ACTION"]
    status: str
    message: str
    code: str
    completed: bool


class A2uiChatResponse(BaseModel):
    message_id: str = Field(alias="messageId")
    conversation_id: str = Field(alias="conversationId")
    session_id: str = Field(alias="sessionId")
    request_id: str = Field(alias="requestId")
    role: Literal["assistant"] = "assistant"
    schema_version: Literal["1.0"] = Field(default="1.0", alias="schemaVersion")
    catalog_id: str | None = Field(default=None, alias="catalogId")
    catalog_hash: str | None = Field(default=None, alias="catalogHash")
    content: list[MarkdownContentBlock | A2uiContentBlock]
    fallback_used: bool = Field(default=False, alias="fallbackUsed")
    action_result: ActionResult | None = Field(default=None, alias="actionResult")
    templates: dict[str, dict[str, Any]] | None = None

    model_config = ConfigDict(populate_by_name=True)


class RendererAction(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    user_message: str | None = Field(default=None, alias="userMessage", max_length=4000)
    surface_id: str = Field(alias="surfaceId", min_length=1, max_length=200)
    source_component_id: str = Field(
        alias="sourceComponentId", min_length=1, max_length=200
    )
    timestamp: datetime
    context: dict[str, Any] = Field(default_factory=dict)

    model_config = ConfigDict(extra="forbid", populate_by_name=True)


class A2uiActionRequest(BaseModel):
    version: Literal["1.0"] = "1.0"
    action: RendererAction
    session_id: str = Field(alias="sessionId", min_length=1, max_length=200)
    conversation_id: str | None = Field(
        default=None, alias="conversationId", max_length=200
    )
    event_id: str = Field(alias="eventId", min_length=1, max_length=200)
    capabilities: ClientCapabilities = Field(default_factory=ClientCapabilities)

    model_config = ConfigDict(extra="forbid", populate_by_name=True)


class CatalogManifest(BaseModel):
    catalog_id: str = Field(alias="catalogId")
    protocol_version: str = Field(alias="protocolVersion")
    catalog_hash: str = Field(alias="catalogHash")
    component_types: list[str] = Field(alias="componentTypes")

    model_config = ConfigDict(populate_by_name=True)
