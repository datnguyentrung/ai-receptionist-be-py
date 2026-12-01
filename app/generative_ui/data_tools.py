"""ADK adapter that captures renderable business data without coupling tools to UI."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from google.adk.tools import FunctionTool, ToolContext

from app.agent.orchestration.context_optimizer import project_tool_result
from app.generative_ui.invocation_context import current_presentation_invocation


@dataclass(frozen=True, slots=True)
class DataToolSpec:
    entity_type: str
    presentation_exportable: bool = True


class CapturedDataTool(FunctionTool):
    """Store the full result and expose only a compact descriptor to the model."""

    def __init__(self, func: Callable[..., Any], spec: DataToolSpec | None = None):
        super().__init__(func)
        self.data_spec = spec or DataToolSpec(entity_type=func.__name__.upper())

    async def run_async(
        self, *, args: dict[str, Any], tool_context: ToolContext
    ) -> Any:
        result = await super().run_async(args=args, tool_context=tool_context)
        invocation = current_presentation_invocation()
        if (
            invocation is None
            or not self.data_spec.presentation_exportable
            or (isinstance(result, dict) and result.get("error"))
        ):
            return result

        branch_id = str(
            tool_context.state.get("adaptive:branch_scope")
            or getattr(tool_context, "agent_name", "single")
        )
        descriptor = await invocation.register_data(
            source_tool=self.name,
            entity_type=self.data_spec.entity_type,
            branch_id=branch_id,
            full_data=result,
            compact_preview=None,
        )
        if not invocation.a2ui_enabled or invocation.preference == "TEXT_ONLY":
            return result
        tool_context.state["presentation:data_available"] = True
        refs = list(tool_context.state.get("presentation:data_refs") or [])
        if descriptor.data_ref not in refs:
            refs.append(descriptor.data_ref)
        tool_context.state["presentation:data_refs"] = refs
        return descriptor.model_dump(by_alias=True, exclude_none=True)


def capture_data_tool(tool: Any) -> Any:
    if isinstance(tool, CapturedDataTool) or not callable(tool):
        return tool
    return CapturedDataTool(
        tool,
        DataToolSpec(entity_type=getattr(tool, "__name__", "BUSINESS_DATA").upper()),
    )


__all__ = ["CapturedDataTool", "DataToolSpec", "capture_data_tool"]
