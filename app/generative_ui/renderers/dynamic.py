"""Deprecated dynamic LLM renderer.

Semantic presentation planning now runs inside UnifiedResponseComposer
(single final LLM call) and compiles deterministically via A2UICompiler.
This module is retained only as a safe no-op stub for backward imports.
"""

from __future__ import annotations

from typing import Any

from app.generative_ui.contracts import RenderRequest


async def build_dynamic_messages(
    request: RenderRequest, records: list[dict[str, Any]]
) -> list[dict[str, Any]] | None:
    """Disabled in the unified pipeline; never invokes a separate LLM call."""
    del request, records
    return None


__all__ = ["build_dynamic_messages"]
