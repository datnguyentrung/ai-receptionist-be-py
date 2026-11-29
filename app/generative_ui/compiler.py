"""Compile model text with the official A2UI SDK; no second model call."""

from __future__ import annotations

import logging
from functools import lru_cache
from typing import Any

from a2ui.core.schema.v1_0 import A2uiRendererCapabilities
from a2ui.inference_formats.direct_json import DirectJsonFormatFactory
from a2ui.parser.response_part import A2uiPart, TextPart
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


def compile_response(raw_response: str) -> tuple[list[dict[str, Any]], bool]:
    """Return ordered application content blocks and whether fallback was required."""
    try:
        parts = _processor().parse_response(raw_response, wrapped=True)
        blocks: list[dict[str, Any]] = []
        for part in parts:
            if isinstance(part, TextPart) and part.text.strip():
                blocks.append({"type": "markdown", "text": part.text.strip()})
            elif isinstance(part, A2uiPart):
                messages = [
                    message.model_dump(by_alias=True, exclude_none=True)
                    for message in part.a2ui
                ]
                validate_a2ui_messages(messages)
                blocks.append({"type": "a2ui", "messages": messages})
        if blocks:
            return blocks, False
    except Exception as exc:  # noqa: BLE001 - malformed model output must fail closed
        logger.warning("A2UI compilation rejected; using Markdown fallback: %s", exc)

    # Never expose malformed protocol fragments to end users.
    visible = raw_response.split("<a2ui-json>", 1)[0].strip()
    if not visible:
        visible = "TBot chưa thể hiển thị nội dung tương tác. Vui lòng thử lại."
    return [{"type": "markdown", "text": visible}], True
