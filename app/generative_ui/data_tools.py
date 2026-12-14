"""ADK adapter that captures renderable business data without coupling tools to UI."""

from __future__ import annotations

import logging
import json
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from google.adk.tools import FunctionTool, ToolContext
from pydantic import BaseModel, ConfigDict, Field

from app.agent.orchestration.execution_budget import current_execution_budget
from app.core.latency import measure_step
from app.generative_ui.invocation_context import current_presentation_invocation

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class FieldHint:
    label: str | None = None
    semantic_type: str | None = None
    formatter: str | None = None
    answer_priority: int = 0


@dataclass(frozen=True, slots=True)
class DataToolSpec:
    entity_type: str
    presentation_exportable: bool = True
    max_preview_rows: int = 20
    max_preview_bytes: int = 24_000
    field_hints: dict[str, FieldHint] = field(default_factory=dict)


class ToolDataView(BaseModel):
    """Bounded, safe business records visible to the domain model."""

    model_config = ConfigDict(populate_by_name=True, extra="forbid")

    data_ref: str = Field(alias="dataRef")
    source_tool: str = Field(alias="sourceTool")
    entity_type: str = Field(alias="entityType")
    total_count: int = Field(alias="totalCount")
    truncated: bool = False
    fields: list[dict[str, Any]] = Field(default_factory=list)
    records: list[dict[str, Any]] = Field(default_factory=list)
    field_hints: dict[str, dict[str, Any]] = Field(
        default_factory=dict, alias="fieldHints"
    )
    reused: bool = False
    no_new_evidence: bool = Field(default=False, alias="noNewEvidence")
    missing_entities: list[str] = Field(default_factory=list, alias="missingEntities")
    message: str | None = None
    knowledge_context: dict[str, Any] | None = Field(default=None, alias="knowledgeContext")


def _knowledge_context(result: Any, max_bytes: int) -> dict[str, Any] | None:
    """Preserve grounded retrieval evidence separately from displayable entity rows."""
    if not isinstance(result, dict):
        return None
    resources = result.get("resources")
    knowledge = resources.get("graphKnowledge") if isinstance(resources, dict) else result
    if not isinstance(knowledge, dict) or not ("facts" in knowledge or "passages" in knowledge):
        return None
    bounded = {key: knowledge[key] for key in ("status", "scopeKey", "abstentionMessage") if key in knowledge}
    for key in ("facts", "passages"):
        bounded[key] = []
        for item in (knowledge.get(key) or [])[:10]:
            candidate = {**bounded, key: [*bounded[key], item]}
            if len(json.dumps(candidate, ensure_ascii=False, default=str).encode()) > max_bytes:
                break
            bounded = candidate
    return bounded


class CapturedDataTool(FunctionTool):
    """Store full data while exposing a bounded trusted projection to the model."""

    def __init__(self, func: Callable[..., Any], spec: DataToolSpec | None = None):
        super().__init__(func)
        self.data_spec = spec or DataToolSpec(entity_type=func.__name__.upper())

    async def run_async(
        self, *, args: dict[str, Any], tool_context: ToolContext
    ) -> Any:
        with measure_step("tool.execute", tool=self.name, agent=getattr(tool_context, "agent_name", None)):
            result = await super().run_async(args=args, tool_context=tool_context)
        # GraphRAG evidence is not tabular data: keep passages/facts intact.
        if isinstance(result, dict) and (
            "passages" in result
            or "facts" in result
            or (
                isinstance(result.get("resources"), dict)
                and "graphKnowledge" in result["resources"]
            )
        ):
            return result
        # Commands and source limitations must remain visible to the agent even in A2UI mode.
        resources = result.get("resources", {}) if isinstance(result, dict) else {}
        status_keys = ("status", "sourceStatus", "staffSourceStatus")
        statuses = [source.get(key) for source in (result, resources) if isinstance(source, dict) for key in status_keys]
        if any(value and value != "AVAILABLE" for value in statuses):
            return result
        if getattr(self.func, "__java_api_contract__", {}).get("mode") == "confirmed_java_caller_command":
            return result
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
        descriptor, reused, fingerprint = await invocation.register_data_result(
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
        description = invocation.dataset_registry.describe(
            descriptor.data_ref,
            max_preview_rows=self.data_spec.max_preview_rows,
            max_preview_bytes=self.data_spec.max_preview_bytes,
        )
        budget = current_execution_budget.get()
        progressed = True
        if budget is not None:
            progressed = await budget.record_tool_result_fingerprint(
                agent_id=str(
                    getattr(tool_context, "agent_name", None) or branch_id
                ),
                tool_name=self.name,
                fingerprint=fingerprint,
            )
        no_new_evidence = reused or not progressed
        hints = {
            path: {
                key: value
                for key, value in {
                    "label": hint.label,
                    "semanticType": hint.semantic_type,
                    "formatter": hint.formatter,
                    "answerPriority": hint.answer_priority,
                }.items()
                if value is not None
            }
            for path, hint in self.data_spec.field_hints.items()
        }
        resources = result.get("resources") if isinstance(result, dict) else None
        missing_entities = resources.get("missing_entities", []) if isinstance(resources, dict) else []
        knowledge = _knowledge_context(result, self.data_spec.max_preview_bytes)
        if knowledge and (knowledge.get("facts") or knowledge.get("passages")):
            message = "Tri thức có căn cứ nằm trong knowledgeContext; dùng trực tiếp facts/passages để trả lời, không coi thiếu records là thiếu tri thức."
        elif not description["records"]:
            message = "Không tìm thấy bản ghi phù hợp; không suy ra rằng toàn hệ thống không có dữ liệu và không đổi query để thử lại cùng yêu cầu."
        elif no_new_evidence:
            message = "Không có dữ liệu mới; hãy trả lời từ records đã có và không gọi lại công cụ này."
        else:
            message = "Dữ liệu tin cậy đã sẵn sàng trong records; hãy trả lời trực tiếp từ các giá trị này."
        view = ToolDataView(
            dataRef=description["datasetRef"],
            sourceTool=self.name,
            entityType=description["entityType"],
            totalCount=description["totalCount"],
            truncated=description["truncated"],
            fields=description["fields"],
            records=description["records"],
            fieldHints=hints,
            reused=reused,
            noNewEvidence=no_new_evidence,
            missingEntities=missing_entities,
            message=message,
            knowledgeContext=knowledge,
        )
        logger.info(
            "CAPTURED_TOOL_DATA | tool=%s | dataset=%s | fingerprint=%s | records=%s | reused=%s | truncated=%s",
            self.name,
            descriptor.data_ref,
            fingerprint[:12],
            len(view.records),
            no_new_evidence,
            view.truncated,
        )
        return view.model_dump(by_alias=True, exclude_none=True)


def capture_data_tool(tool: Any, spec: DataToolSpec | None = None) -> Any:
    if isinstance(tool, CapturedDataTool) or not callable(tool):
        return tool
    return CapturedDataTool(
        tool,
        spec
        or getattr(tool, "__data_tool_spec__", None)
        or DataToolSpec(entity_type=getattr(tool, "__name__", "BUSINESS_DATA").upper()),
    )


__all__ = [
    "CapturedDataTool",
    "DataToolSpec",
    "FieldHint",
    "ToolDataView",
    "capture_data_tool",
]
