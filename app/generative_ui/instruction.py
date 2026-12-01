"""Inject the small deferred-render interface only after business data exists."""

from __future__ import annotations

from typing import Any

DEFERRED_RENDER_INSTRUCTION = """

## Optional deferred rendering
Answer the user's question first. Use rendering only when it materially improves
comparison, selection, visualization, data exploration, input, or task completion.
Prefer concise Markdown for facts, explanations, and single-value answers. Never
render merely because structured data or multiple rows exist. Never invent data,
identifiers, fields, or actions.

When rendering adds real value, place this block exactly where the interface should
appear. Use only dataRef values returned by business tools:
<render-request>{"capability":"COMPARISON","dataRefs":["dref_..."]}</render-request>

Do NOT duplicate the same table or record list in Markdown when you emit a
<render-request> block — write only a brief intro and any helpful notes/follow-up.

Allowed capabilities: COLLECTION, COMPARISON, DETAIL, SELECTION, FORM,
VISUALIZATION, TIMELINE, CUSTOM. The backend selects and validates components.
Do not output A2UI JSON, HTML, JavaScript, CSS, or component schemas.
""".rstrip()


def compact_a2ui_instruction(
    capabilities: tuple[str, ...] | None = None,
) -> str:
    """Compatibility name for callers; component schemas are intentionally ignored."""
    del capabilities
    return DEFERRED_RENDER_INSTRUCTION


def compose_instruction(base_instruction: str):
    """Return a provider that keeps domain agents focused on grounded data & narrative.

    Presentation planning is owned by UnifiedResponseComposer at the end of the turn.
    """

    async def provider(context: Any) -> str:
        if context.state.get("adaptive:branch_scope"):
            return base_instruction + (
                "\nThis is a parallel domain branch. Return only your grounded narrative; "
                "do not emit render-request or A2UI JSON blocks."
            )
        return base_instruction

    return provider


__all__ = [
    "DEFERRED_RENDER_INSTRUCTION",
    "compact_a2ui_instruction",
    "compose_instruction",
]
