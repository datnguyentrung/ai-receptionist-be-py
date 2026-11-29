"""Cached, compact prompt capability composed into existing agent instructions."""

from __future__ import annotations

from functools import lru_cache
from typing import Any

from app.generative_ui.catalog import load_catalog


@lru_cache(maxsize=16)
def compact_a2ui_instruction(capabilities: tuple[str, ...] | None = None) -> str:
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
        if capabilities and name not in capabilities:
            continue
        required = [item for item in schema.get("required", []) if item != "component"]
        suffix = f"; required: {', '.join(required)}" if required else ""
        lines.append(f"- {name}: {schema.get('description', '')}{suffix}")
    lines.append(str(catalog.get("instructions", "")))
    return "\n".join(lines)


def compose_instruction(base_instruction: str):
    """Return an ADK instruction provider; A2UI is injected only when GENERATIVE_UI is active."""

    async def provider(context: Any) -> str:
        enabled = bool(context.state.get("a2ui:enabled", False))
        mode = str(context.state.get("a2ui:presentation_mode", "TEXT"))
        if not enabled or mode != "GENERATIVE_UI":
            return base_instruction
        capabilities = tuple(
            context.state.get("a2ui:capabilities")
            or ("markdown", "section", "stack", "comparison_table")
        )
        return base_instruction + compact_a2ui_instruction(capabilities)

    return provider
