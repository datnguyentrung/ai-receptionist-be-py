"""Parse ordered Markdown and deferred render requests from one model response."""

from __future__ import annotations

import json
import re

from app.generative_ui.contracts import (
    DeferredRenderRequest,
    MarkdownDraft,
    RenderRequest,
    ResponseDraft,
)

_RENDER_BLOCK = re.compile(
    r"<render-request>\s*(.*?)\s*</render-request>", re.DOTALL | re.IGNORECASE
)


def parse_response_draft(raw_response: str) -> tuple[ResponseDraft, bool]:
    blocks = []
    cursor = 0
    fallback = False
    for match in _RENDER_BLOCK.finditer(raw_response):
        markdown = raw_response[cursor : match.start()].strip()
        if markdown:
            blocks.append(MarkdownDraft(text=markdown))
        try:
            payload = json.loads(match.group(1))
            blocks.append(
                DeferredRenderRequest(request=RenderRequest.model_validate(payload))
            )
        except (ValueError, TypeError, json.JSONDecodeError):
            fallback = True
        cursor = match.end()
    tail = raw_response[cursor:].strip()
    if tail:
        blocks.append(MarkdownDraft(text=tail))
    if not blocks:
        visible = _RENDER_BLOCK.sub("", raw_response).strip()
        blocks.append(
            MarkdownDraft(
                text=visible
                or "TBot chưa thể hiển thị nội dung tương tác. Vui lòng thử lại."
            )
        )
        fallback = True
    return ResponseDraft(blocks=blocks), fallback


__all__ = ["parse_response_draft"]
