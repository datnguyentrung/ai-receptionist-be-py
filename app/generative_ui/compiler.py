"""Compile model text with the official A2UI SDK; no second model call."""

from __future__ import annotations

import json
import logging
from uuid import uuid4
from functools import lru_cache
from typing import Any

from a2ui.core.schema.v1_0 import A2uiRendererCapabilities
from a2ui.inference_formats.direct_json import DirectJsonFormatFactory
from a2ui.parser.response_part import A2uiPart
from a2ui.processor import A2uiGenerator, CatalogConfig

from app.generative_ui.catalog import load_catalog
from app.generative_ui.validator import validate_a2ui_messages

logger = logging.getLogger(__name__)


@lru_cache(maxsize=1)
def _processor():
    loaded = load_catalog()
    generator = A2uiGenerator(
        catalogs=[CatalogConfig(loaded.sdk_catalog)],
        inference_format_factory=DirectJsonFormatFactory(),
    )
    capabilities = A2uiRendererCapabilities.model_validate(
        {"1.0": {"supportedCatalogIds": [loaded.catalog_id]}}
    )
    return generator.create_processor(capabilities)


def compile_response(
    raw_response: str, *, allowed_components: tuple[str, ...] | None = None,
    allowed_actions: tuple[str, ...] | None = None,
) -> tuple[list[dict[str, Any]], bool]:
    """Compile complete tagged blocks independently; malformed UI never becomes text.

    The same function accepts a completed response or a streaming prefix. Only a
    closed block may render. Existing full 1.0 wire messages remain compatible.
    """
    blocks: list[dict[str, Any]] = []
    fallback = False
    cursor = 0
    while cursor < len(raw_response):
        start = raw_response.find("<a2ui-json", cursor)
        if start < 0:
            text = raw_response[cursor:].strip()
            if text:
                blocks.append({"type": "markdown", "text": text})
            break
        text = raw_response[cursor:start].strip()
        if text:
            blocks.append({"type": "markdown", "text": text})
        opening = raw_response.find(">", start)
        end = raw_response.find("</a2ui-json>", opening + 1)
        if opening < 0 or end < 0:
            fallback = True
            break
        cursor = end + len("</a2ui-json>")
        try:
            payload = json.loads(raw_response[opening + 1:end])
            if isinstance(payload, dict) and "components" in payload:
                if set(payload) - {"components", "dataModel"}:
                    raise ValueError("Unknown shorthand property")
                payload = [{"version": "1.0", "createSurface": {
                    "catalogId": load_catalog().catalog_id,
                    "surfaceId": "surface_" + uuid4().hex,
                    **payload,
                }}]
            if not isinstance(payload, list) or not payload:
                raise ValueError("Expected shorthand object or wire message list")
            # Give every surface server-owned identity, including compatibility wire.
            for message in payload:
                if set(message) != {"version", "createSurface"}:
                    raise ValueError("Only complete createSurface messages are supported")
                message["createSurface"]["surfaceId"] = "surface_" + uuid4().hex
            parts = _processor().parse_response(
                "<a2ui-json>" + json.dumps(payload) + "</a2ui-json>", wrapped=True
            )
            messages = [message.model_dump(by_alias=True, exclude_none=True)
                        for part in parts if isinstance(part, A2uiPart) for message in part.a2ui]
            if not messages:
                raise ValueError("SDK produced no valid surface")
            validate_a2ui_messages(messages, allowed_components=allowed_components,
                                   allowed_actions=allowed_actions)
            blocks.append({"type": "a2ui", "messages": messages})
        except Exception as exc:  # fail closed on untrusted model output
            logger.warning("A2UI block rejected (%s)", type(exc).__name__)
            fallback = True
    try:
        validate_a2ui_messages([message for block in blocks if block["type"] == "a2ui"
                               for message in block["messages"]])
    except ValueError:
        blocks = [block for block in blocks if block["type"] == "markdown"]
        fallback = True
    if not blocks or (fallback and not any(block["type"] == "a2ui" for block in blocks)):
        blocks.append({"type": "markdown", "text": "TBot chưa thể hiển thị nội dung tương tác. Vui lòng thử lại."})
    return blocks, fallback


def constrain_agent_response(raw_response: str, agent: Any) -> str:
    """Apply actual agent/tool scope before parallel branches are joined."""
    if "<a2ui-json" not in raw_response:
        return raw_response
    from app.generative_ui.action_registry import action_registry
    from app.generative_ui.instruction import scoped_components
    tools = tuple(getattr(tool, "name", getattr(tool, "__name__", ""))
                  for tool in getattr(agent, "tools", ()))
    actions = action_registry.action_ids_for_agent(agent.name, tools, include_business=True)
    blocks, failed = compile_response(raw_response,
        allowed_components=scoped_components(agent.name, tools), allowed_actions=actions)
    if failed:
        from app.generative_ui.invocation_context import current_presentation_invocation
        invocation = current_presentation_invocation()
        if invocation is not None:
            invocation.ui_validation_failed = True
    return "\n\n".join(block["text"] if block["type"] == "markdown" else
        "<a2ui-json>" + json.dumps(block["messages"], ensure_ascii=False) + "</a2ui-json>"
        for block in blocks)
