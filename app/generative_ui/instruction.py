"""Cached, compact prompt capability composed into existing agent instructions."""

from __future__ import annotations

from functools import lru_cache
from typing import Any

from app.generative_ui.catalog import load_catalog


@lru_cache(maxsize=1)
def compact_a2ui_instruction() -> str:
    catalog = load_catalog().document
    lines = [
        "\n\n## A2UI 1.0 output capability",
        "Use UI only when interaction or structured visualization improves the answer.",
        (
            "Return normal Markdown plus zero or more blocks exactly as "
            "<a2ui-json>[A2UI messages]</a2ui-json>. Never output HTML, JS or CSS."
        ),
        (
            f"Every createSurface must use catalogId {catalog['catalogId']!r}, a globally "
            "unique surfaceId, a flat components list, and a component with id 'root'."
        ),
        "Use only event actions; never invent functions, endpoints or action side effects.",
        "Available components (required properties are shown):",
    ]
    for name, schema in catalog["components"].items():
        required = [item for item in schema.get("required", []) if item != "component"]
        suffix = f"; required: {', '.join(required)}" if required else ""
        lines.append(f"- {name}: {schema.get('description', '')}{suffix}")
    lines.append(str(catalog.get("instructions", "")))
    return "\n".join(lines)


def compose_instruction(base_instruction: str):
    """Return an ADK instruction provider; A2UI is injected only for opted-in sessions."""

    async def provider(context: Any) -> str:
        enabled = bool(context.state.get("a2ui:enabled", False))
        return base_instruction + (compact_a2ui_instruction() if enabled else "")

    return provider
