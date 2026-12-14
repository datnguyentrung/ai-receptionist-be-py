"""Deterministic A2UI 1.0 compiler turning validated PresentationPlans into wire messages."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol
from uuid import uuid4

from app.generative_ui.catalog import load_catalog
from app.generative_ui.presentation.dataset_registry import (
    DatasetRegistry,
    TrustedDataset,
    resolve_record_field,
)
from app.generative_ui.presentation.formatters import project_value, safe_display_value
from app.generative_ui.presentation.models import (
    ActionReference,
    ChartPresentationPlan,
    CollectionPresentationPlan,
    ComponentIntent,
    CustomPresentationPlan,
    DEFAULT_RESOURCE_LIMITS,
    FieldProjection,
    FormPresentationPlan,
    PresentationPlan,
    PresentationResourceLimits,
    SummaryPresentationPlan,
    TablePresentationPlan,
    ValidationIssue,
)


@dataclass(slots=True)
class CompilationContext:
    request_id: str
    message_id: str
    tenant_id: str
    locale: str = "vi-VN"
    catalog_id: str = ""
    wire_version: str = "1.0"
    registry: DatasetRegistry | None = None
    limits: PresentationResourceLimits = field(
        default_factory=lambda: DEFAULT_RESOURCE_LIMITS
    )
    _id_counter: int = 0

    def next_component_id(self, prefix: str = "comp") -> str:
        self._id_counter += 1
        return f"{prefix}_{self._id_counter:03d}"


@dataclass(slots=True)
class CompilationResult:
    success: bool
    messages: list[dict[str, Any]] = field(default_factory=list)
    surface_ids: list[str] = field(default_factory=list)
    component_types: list[str] = field(default_factory=list)
    issues: list[ValidationIssue] = field(default_factory=list)


class PresentationPlanHandler(Protocol):
    def compile(
        self,
        plan: Any,
        context: CompilationContext,
    ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        """Return (flat_components, data_model) for one surface."""
        ...


_ALIGN_MAP = {
    "start": "left",
    "center": "center",
    "end": "right",
}


def _to_event_action(action: ActionReference) -> dict[str, Any]:
    return {"event": {"name": action.action_ref, "context": {}}}


def _wrap_with_header(
    plan: PresentationPlan,
    core_component: dict[str, Any],
    context: CompilationContext,
) -> list[dict[str, Any]]:
    """Wrap core component in a section when title/description are supplied."""
    if not plan.title and not plan.description:
        return [{"id": "root", **core_component}]
    core_id = context.next_component_id(core_component["component"])
    section: dict[str, Any] = {
        "id": "root",
        "component": "section",
        "children": [core_id],
    }
    if plan.title:
        section["title"] = plan.title
    if plan.description:
        section["description"] = plan.description
    return [section, {"id": core_id, **core_component}]


def _resolve_dataset(
    dataset_ref: str,
    context: CompilationContext,
) -> TrustedDataset:
    if context.registry is None:
        raise ValueError("CompilationContext.registry is required")
    return context.registry.resolve(
        dataset_ref,
        tenant_id=context.tenant_id,
        request_id=context.request_id,
    )


def _project_field(
    record: dict[str, Any],
    projection: FieldProjection,
    locale: str,
) -> tuple[Any, str | int | float | bool]:
    found, raw_value = resolve_record_field(record, projection.source_path)
    if not found:
        return None, "—"
    display = project_value(
        raw_value,
        mapping=projection.display_values,
        formatter=projection.formatter,
        locale=locale,
    )
    return raw_value, display


class TablePlanHandler:
    def compile(
        self,
        plan: TablePresentationPlan,
        context: CompilationContext,
    ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        dataset = _resolve_dataset(plan.dataset_ref, context)
        max_rows = min(
            plan.max_rows or context.limits.max_table_rows,
            context.limits.max_table_rows,
        )
        columns = []
        for col in plan.columns:
            col_spec: dict[str, Any] = {"key": col.source_path, "label": col.label}
            if col.alignment and col.alignment in _ALIGN_MAP:
                col_spec["align"] = _ALIGN_MAP[col.alignment]
            columns.append(col_spec)

        rows: list[dict[str, Any]] = []
        raw_rows: list[dict[str, Any]] = []
        for record in dataset.records[:max_rows]:
            display_row: dict[str, Any] = {}
            raw_row: dict[str, Any] = {}
            for col in plan.columns:
                raw_val, disp_val = _project_field(record, col, context.locale)
                display_row[col.source_path] = disp_val
                raw_row[col.source_path] = raw_val
            rows.append(display_row)
            raw_rows.append(raw_row)

        table_comp = {
            "component": plan.component,
            "columns": columns,
            "rows": rows,
        }
        components = _wrap_with_header(plan, table_comp, context)
        data_model = {
            "datasetRef": dataset.dataset_id,
            "dataRefs": [dataset.dataset_id],
            "totalCount": dataset.total_count,
            "truncated": dataset.truncated or len(dataset.records) > max_rows,
            "rawRows": raw_rows,
        }
        return components, data_model


class CollectionPlanHandler:
    def compile(
        self,
        plan: CollectionPresentationPlan,
        context: CompilationContext,
    ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        dataset = _resolve_dataset(plan.dataset_ref, context)
        max_items = min(
            plan.max_items or context.limits.max_collection_items,
            context.limits.max_collection_items,
        )
        records = dataset.records[:max_items]
        comp_name = plan.component

        if comp_name == "key_value_list":
            record = records[0]
            items = []
            for proj in [plan.primary_field, *plan.secondary_fields]:
                _, disp_val = _project_field(record, proj, context.locale)
                items.append(
                    {
                        "key": proj.source_path,
                        "label": proj.label,
                        "value": disp_val,
                    }
                )
            core: dict[str, Any] = {"component": "key_value_list", "items": items}

        elif comp_name in {"card_list", "card_grid", "carousel"}:
            items = []
            for record in records:
                _, primary_disp = _project_field(
                    record, plan.primary_field, context.locale
                )
                desc_parts = []
                for sec in plan.secondary_fields:
                    _, sec_disp = _project_field(record, sec, context.locale)
                    if sec_disp != "—":
                        desc_parts.append(f"{sec.label}: {sec_disp}")
                card: dict[str, Any] = {
                    "title": str(primary_disp),
                    "description": " • ".join(desc_parts),
                }
                if plan.image_field:
                    found_img, img_val = resolve_record_field(record, plan.image_field)
                    if found_img and isinstance(img_val, str) and img_val.startswith("http"):
                        card["imageUrl"] = img_val
                items.append(card)
            core = {"component": comp_name, "items": items}
            if comp_name == "card_list" and plan.orientation:
                core["orientation"] = plan.orientation
            if comp_name == "card_grid" and plan.grid_columns:
                core["columns"] = plan.grid_columns

        elif comp_name == "schedule_list":
            items = []
            for record in records:
                _, title_disp = _project_field(
                    record, plan.primary_field, context.locale
                )
                item: dict[str, Any] = {"title": str(title_disp)}
                if plan.date_field:
                    _, d = _project_field(record, plan.date_field, context.locale)
                    item["date"] = str(d)
                if plan.time_field:
                    _, t = _project_field(record, plan.time_field, context.locale)
                    item["startTime"] = str(t)
                if plan.end_time_field:
                    _, et = _project_field(record, plan.end_time_field, context.locale)
                    item["endTime"] = str(et)
                if plan.location_field:
                    _, loc = _project_field(record, plan.location_field, context.locale)
                    item["location"] = str(loc)
                desc_parts = [
                    f"{sec.label}: {_project_field(record, sec, context.locale)[1]}"
                    for sec in plan.secondary_fields
                ]
                if desc_parts:
                    item["description"] = " • ".join(desc_parts)
                items.append(item)
            core = {"component": "schedule_list", "items": items}
            if plan.title:
                core["title"] = plan.title

        elif comp_name == "timeline":
            items = []
            for record in records:
                _, title_disp = _project_field(
                    record, plan.primary_field, context.locale
                )
                item = {"title": str(title_disp)}
                if plan.date_field:
                    item["date"] = str(
                        _project_field(record, plan.date_field, context.locale)[1]
                    )
                if plan.time_field:
                    item["time"] = str(
                        _project_field(record, plan.time_field, context.locale)[1]
                    )
                if plan.status_field:
                    item["status"] = str(
                        _project_field(record, plan.status_field, context.locale)[1]
                    )
                desc_parts = [
                    f"{sec.label}: {_project_field(record, sec, context.locale)[1]}"
                    for sec in plan.secondary_fields
                ]
                if desc_parts:
                    item["description"] = " • ".join(desc_parts)
                items.append(item)
            core = {"component": "timeline", "items": items}

        elif comp_name == "calendar":
            events = []
            for record in records:
                _, title_disp = _project_field(
                    record, plan.primary_field, context.locale
                )
                ev: dict[str, Any] = {"title": str(title_disp)}
                if plan.date_field:
                    ev["date"] = str(
                        _project_field(record, plan.date_field, context.locale)[1]
                    )
                if plan.time_field:
                    ev["start"] = str(
                        _project_field(record, plan.time_field, context.locale)[1]
                    )
                if plan.end_time_field:
                    ev["end"] = str(
                        _project_field(record, plan.end_time_field, context.locale)[1]
                    )
                events.append(ev)
            core = {"component": "calendar", "events": events}
            if plan.title:
                core["title"] = plan.title

        elif comp_name == "stepper":
            items = []
            for record in records:
                _, title_disp = _project_field(
                    record, plan.primary_field, context.locale
                )
                step: dict[str, Any] = {"title": str(title_disp)}
                if plan.status_field:
                    step["status"] = str(
                        _project_field(record, plan.status_field, context.locale)[1]
                    )
                desc_parts = [
                    f"{sec.label}: {_project_field(record, sec, context.locale)[1]}"
                    for sec in plan.secondary_fields
                ]
                if desc_parts:
                    step["description"] = " • ".join(desc_parts)
                items.append(step)
            core = {"component": "stepper", "items": items}
            if plan.title:
                core["title"] = plan.title

        else:  # accordion, tabs
            items = []
            for record in records:
                _, title_disp = _project_field(
                    record, plan.primary_field, context.locale
                )
                content_parts = [
                    f"- **{sec.label}**: {_project_field(record, sec, context.locale)[1]}"
                    for sec in plan.secondary_fields
                ]
                items.append(
                    {
                        "title": str(title_disp),
                        "content": "\n".join(content_parts) or str(title_disp),
                    }
                )
            core = {"component": comp_name, "items": items}

        components = _wrap_with_header(plan, core, context)
        data_model = {
            "datasetRef": dataset.dataset_id,
            "totalCount": dataset.total_count,
            "truncated": dataset.truncated or len(dataset.records) > max_items,
        }
        return components, data_model


class ChartPlanHandler:
    def compile(
        self,
        plan: ChartPresentationPlan,
        context: CompilationContext,
    ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        dataset = _resolve_dataset(plan.dataset_ref, context)
        max_points = min(
            plan.max_points or context.limits.max_chart_points,
            context.limits.max_chart_points,
        )
        primary_series = plan.series[0]
        x_key = plan.category_field.source_path
        y_key = primary_series.source_path

        data_rows: list[dict[str, Any]] = []
        for record in dataset.records[:max_points]:
            _, cat_disp = _project_field(record, plan.category_field, context.locale)
            found_y, raw_y = resolve_record_field(record, y_key)
            if not found_y or raw_y is None or isinstance(raw_y, bool):
                continue
            if not isinstance(raw_y, (int, float)):
                continue
            row: dict[str, Any] = {x_key: str(cat_disp), y_key: raw_y}
            for extra_series in plan.series[1:]:
                found_ex, raw_ex = resolve_record_field(record, extra_series.source_path)
                if found_ex and isinstance(raw_ex, (int, float)) and not isinstance(raw_ex, bool):
                    row[extra_series.source_path] = raw_ex
            data_rows.append(row)

        if not data_rows:
            raise ValueError("No valid numeric chart points in dataset")

        chart_comp: dict[str, Any] = {
            "component": plan.component,
            "data": data_rows,
            "xKey": x_key,
            "yKey": y_key,
        }
        if plan.title:
            chart_comp["title"] = plan.title

        components = (
            _wrap_with_header(plan, chart_comp, context)
            if plan.description
            else [{"id": "root", **chart_comp}]
        )
        data_model = {
            "datasetRef": dataset.dataset_id,
            "seriesLabels": {s.source_path: s.label for s in plan.series},
        }
        return components, data_model


class SummaryPlanHandler:
    def compile(
        self,
        plan: SummaryPresentationPlan,
        context: CompilationContext,
    ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        data_model: dict[str, Any] = {}
        resolved_val: Any = None
        if plan.value_field is not None and plan.dataset_ref is not None:
            dataset = _resolve_dataset(plan.dataset_ref, context)
            raw_val, disp_val = _project_field(
                dataset.records[0], plan.value_field, context.locale
            )
            resolved_val = raw_val
            data_model["datasetRef"] = dataset.dataset_id
            data_model["formattedValue"] = disp_val

        comp: dict[str, Any] = {"component": plan.component}
        if plan.component == "info_card":
            comp["title"] = plan.title or plan.label or "Thông tin"
            if plan.description:
                comp["description"] = plan.description
        elif plan.component == "stat_card":
            if plan.title:
                comp["title"] = plan.title
            if plan.label:
                comp["label"] = plan.label
            comp["value"] = (
                float(resolved_val)
                if isinstance(resolved_val, (int, float)) and not isinstance(resolved_val, bool)
                else 0
            )
            if plan.unit:
                comp["unit"] = plan.unit
            if plan.trend:
                comp["trend"] = plan.trend
        elif plan.component == "alert":
            if plan.title:
                comp["title"] = plan.title
            comp["description"] = plan.description or plan.title or ""
            if plan.tone:
                comp["tone"] = plan.tone
        elif plan.component == "badge":
            comp["label"] = plan.label or plan.title or ""
            if plan.tone:
                comp["tone"] = plan.tone
        elif plan.component == "progress_bar":
            if plan.title:
                comp["title"] = plan.title
            if plan.label:
                comp["label"] = plan.label
            numeric = (
                float(resolved_val)
                if isinstance(resolved_val, (int, float)) and not isinstance(resolved_val, bool)
                else 0.0
            )
            comp["value"] = max(0.0, min(100.0, numeric))

        return [{"id": "root", **comp}], data_model


class FormPlanHandler:
    def compile(
        self,
        plan: FormPresentationPlan,
        context: CompilationContext,
    ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        data_model: dict[str, Any] = {"form": {}}
        if plan.component in {"form", "multi_step_form"}:
            child_ids: list[str] = []
            components: list[dict[str, Any]] = []
            for field_spec in plan.fields:
                field_id = context.next_component_id(field_spec.component)
                binding_path = f"/form/{field_spec.field_key}"
                data_model["form"][field_spec.field_key] = field_spec.default_value
                field_comp: dict[str, Any] = {
                    "id": field_id,
                    "component": field_spec.component,
                    "value": {"@path": binding_path},
                }
                if field_spec.component in {
                    "radio_group",
                    "checkbox_group",
                    "dropdown",
                    "multi_select",
                    "segmented_control",
                    "selectable_card_group",
                }:
                    field_comp["title"] = field_spec.label
                    field_comp["options"] = [
                        opt.model_dump(exclude_none=True) for opt in field_spec.options
                    ]
                elif field_spec.component in {"toggle_switch", "slider", "range_slider", "rating"}:
                    field_comp["title"] = field_spec.label
                else:
                    field_comp["label"] = field_spec.label
                if field_spec.placeholder:
                    field_comp["placeholder"] = field_spec.placeholder
                if field_spec.helper_text:
                    field_comp["helperText"] = field_spec.helper_text
                if field_spec.required:
                    field_comp["required"] = True
                if field_spec.min_value is not None:
                    field_comp["min"] = field_spec.min_value
                if field_spec.max_value is not None:
                    field_comp["max"] = field_spec.max_value
                if field_spec.step is not None:
                    field_comp["step"] = field_spec.step
                if field_spec.unit:
                    field_comp["unit"] = field_spec.unit

                if field_spec.use_field_wrapper:
                    wrapper_id = context.next_component_id("form_field")
                    wrapper: dict[str, Any] = {
                        "id": wrapper_id,
                        "component": "form_field",
                        "label": field_spec.label,
                        "required": field_spec.required,
                        "child": field_id,
                    }
                    components.append(wrapper)
                    components.append(field_comp)
                    child_ids.append(wrapper_id)
                else:
                    components.append(field_comp)
                    child_ids.append(field_id)

            assert plan.submit_action is not None
            root_comp: dict[str, Any] = {
                "id": "root",
                "component": plan.component,
                "children": child_ids,
                "action": _to_event_action(plan.submit_action),
                "submitLabel": plan.submit_action.label,
            }
            if plan.title:
                root_comp["title"] = plan.title
            if plan.description:
                root_comp["description"] = plan.description
            if plan.component == "multi_step_form":
                root_comp["totalSteps"] = plan.total_steps or max(1, len(child_ids))
            if plan.actions:
                root_comp["id"] = context.next_component_id("form")
                buttons = []
                for action in plan.actions:
                    buttons.append({"id": context.next_component_id("action"),
                                    "component": "action_button", "label": action.label,
                                    "action": _to_event_action(action)})
                return [{"id": "root", "component": "stack", "children": [root_comp["id"], *[b["id"] for b in buttons]]}, root_comp, *components, *buttons], data_model
            return [root_comp, *components], data_model

        if plan.component in {
            "quick_replies",
            "radio_group",
            "checkbox_group",
            "dropdown",
            "multi_select",
            "segmented_control",
            "selectable_card_group",
        }:
            core: dict[str, Any] = {
                "component": plan.component,
                "options": [opt.model_dump(exclude_none=True) for opt in plan.options],
            }
            if plan.title:
                core["title"] = plan.title
            if plan.description:
                core["description"] = plan.description
            if plan.submit_action:
                core["action"] = _to_event_action(plan.submit_action)
                core["submitLabel"] = plan.submit_action.label
            return [{"id": "root", **core}], data_model

        if plan.component == "button_group":
            core = {
                "component": "button_group",
                "actions": [
                    {
                        "label": act.label,
                        "action": _to_event_action(act),
                        **({"variant": act.variant} if act.variant else {}),
                    }
                    for act in plan.actions
                ],
            }
            return _wrap_with_header(plan, core, context), data_model

        # action_button, cta_card, confirmation, feedback
        act = plan.submit_action or (plan.actions[0] if plan.actions else None)
        core = {"component": plan.component}
        if plan.component == "action_button" and act is not None:
            core["label"] = act.label
            core["action"] = _to_event_action(act)
            if act.variant:
                core["variant"] = act.variant
        elif plan.component == "cta_card" and act is not None:
            core["title"] = plan.title or act.label
            if plan.description:
                core["description"] = plan.description
            core["submitLabel"] = act.label
            core["action"] = _to_event_action(act)
        elif plan.component == "confirmation" and act is not None:
            core["title"] = plan.title or "Xác nhận thao tác"
            if plan.description:
                core["description"] = plan.description
            core["confirmLabel"] = plan.confirm_label or act.label
            core["cancelLabel"] = plan.cancel_label or "Hủy"
            core["action"] = _to_event_action(act)
        elif plan.component == "feedback":
            core["title"] = plan.title or "Đánh giá câu trả lời"
            if plan.description:
                core["description"] = plan.description
            if act is not None:
                core["action"] = _to_event_action(act)
        if plan.component == "confirmation" and plan.actions:
            core_id = context.next_component_id("confirmation")
            buttons = [{"id": context.next_component_id("action"), "component": "action_button",
                        "label": act.label, "action": _to_event_action(act)} for act in plan.actions]
            return [{"id": "root", "component": "stack", "children": [core_id, *[b["id"] for b in buttons]]},
                    {"id": core_id, **core}, *buttons], data_model
        return [{"id": "root", **core}], data_model


class CustomLayoutPlanHandler:
    def compile(
        self,
        plan: CustomPresentationPlan,
        context: CompilationContext,
    ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        components: list[dict[str, Any]] = []

        def _visit(node: ComponentIntent, *, is_root: bool = False) -> str:
            comp_id = "root" if is_root else context.next_component_id(node.component)
            item: dict[str, Any] = {
                "id": comp_id,
                "component": node.component,
                **node.properties,
            }
            if node.action is not None:
                item["action"] = _to_event_action(node.action)
            components.append(item)
            if node.children:
                item["children"] = [_visit(child) for child in node.children]
            return comp_id

        _visit(plan.root, is_root=True)
        return components, {}


_TABLE_HANDLER = TablePlanHandler()
_COLLECTION_HANDLER = CollectionPlanHandler()
_CHART_HANDLER = ChartPlanHandler()
_SUMMARY_HANDLER = SummaryPlanHandler()
_FORM_HANDLER = FormPlanHandler()
_CUSTOM_HANDLER = CustomLayoutPlanHandler()

PLAN_HANDLERS: dict[str, PresentationPlanHandler] = {
    "data_table": _TABLE_HANDLER,
    "comparison_table": _TABLE_HANDLER,
    "card_list": _COLLECTION_HANDLER,
    "card_grid": _COLLECTION_HANDLER,
    "carousel": _COLLECTION_HANDLER,
    "key_value_list": _COLLECTION_HANDLER,
    "schedule_list": _COLLECTION_HANDLER,
    "timeline": _COLLECTION_HANDLER,
    "stepper": _COLLECTION_HANDLER,
    "calendar": _COLLECTION_HANDLER,
    "accordion": _COLLECTION_HANDLER,
    "tabs": _COLLECTION_HANDLER,
    "bar_chart": _CHART_HANDLER,
    "line_chart": _CHART_HANDLER,
    "pie_chart": _CHART_HANDLER,
    "donut_chart": _CHART_HANDLER,
    "area_chart": _CHART_HANDLER,
    "info_card": _SUMMARY_HANDLER,
    "stat_card": _SUMMARY_HANDLER,
    "alert": _SUMMARY_HANDLER,
    "badge": _SUMMARY_HANDLER,
    "progress_bar": _SUMMARY_HANDLER,
    "form": _FORM_HANDLER,
    "multi_step_form": _FORM_HANDLER,
    "quick_replies": _FORM_HANDLER,
    "action_button": _FORM_HANDLER,
    "button_group": _FORM_HANDLER,
    "cta_card": _FORM_HANDLER,
    "confirmation": _FORM_HANDLER,
    "feedback": _FORM_HANDLER,
    "radio_group": _FORM_HANDLER,
    "checkbox_group": _FORM_HANDLER,
    "dropdown": _FORM_HANDLER,
    "multi_select": _FORM_HANDLER,
    "segmented_control": _FORM_HANDLER,
    "selectable_card_group": _FORM_HANDLER,
    "section": _CUSTOM_HANDLER,
    "stack": _CUSTOM_HANDLER,
    "grid": _CUSTOM_HANDLER,
    "divider": _CUSTOM_HANDLER,
    "markdown": _CUSTOM_HANDLER,
    "code_block": _CUSTOM_HANDLER,
    "link_button": _CUSTOM_HANDLER,
    "map": _CUSTOM_HANDLER,
    "image": _CUSTOM_HANDLER,
    "image_gallery": _CUSTOM_HANDLER,
    "video": _CUSTOM_HANDLER,
    "audio": _CUSTOM_HANDLER,
    "file_card": _CUSTOM_HANDLER,
    "link_preview": _CUSTOM_HANDLER,
    "text_input": _CUSTOM_HANDLER,
    "textarea": _CUSTOM_HANDLER,
    "number_input": _CUSTOM_HANDLER,
    "phone_input": _CUSTOM_HANDLER,
    "email_input": _CUSTOM_HANDLER,
    "date_picker": _CUSTOM_HANDLER,
    "time_picker": _CUSTOM_HANDLER,
    "date_range_picker": _CUSTOM_HANDLER,
    "file_upload": _CUSTOM_HANDLER,
    "image_upload": _CUSTOM_HANDLER,
    "toggle_switch": _CUSTOM_HANDLER,
    "slider": _CUSTOM_HANDLER,
    "range_slider": _CUSTOM_HANDLER,
    "rating": _CUSTOM_HANDLER,
    "search_input": _CUSTOM_HANDLER,
    "form_field": _CUSTOM_HANDLER,
}


class A2UICompiler:
    """Pure deterministic compiler: Validated PresentationPlan -> A2UI 1.0 wire messages."""

    def __init__(
        self, handlers: dict[str, PresentationPlanHandler] | None = None
    ) -> None:
        self._handlers = handlers or PLAN_HANDLERS

    def compile(
        self,
        plan: PresentationPlan,
        context: CompilationContext,
    ) -> CompilationResult:
        handler = self._handlers.get(plan.component)
        if handler is None:
            return CompilationResult(
                success=False,
                issues=[
                    ValidationIssue(
                        code="UNSUPPORTED_COMPONENT",
                        path="component",
                        message=f"No compiler handler registered for '{plan.component}'",
                    )
                ],
            )
        try:
            catalog_id = context.catalog_id or load_catalog().catalog_id
            components, data_model = handler.compile(plan, context)
            surface_id = f"surface_{uuid4().hex[:16]}"
            message = {
                "version": context.wire_version or "1.0",
                "createSurface": {
                    "surfaceId": surface_id,
                    "catalogId": catalog_id,
                    "components": components,
                    "dataModel": data_model,
                },
            }
            comp_types = sorted(
                {str(c["component"]) for c in components if c.get("component")}
            )
            return CompilationResult(
                success=True,
                messages=[message],
                surface_ids=[surface_id],
                component_types=comp_types,
            )
        except Exception as exc:  # noqa: BLE001 - deterministic compiler must fail closed
            return CompilationResult(
                success=False,
                issues=[
                    ValidationIssue(
                        code="COMPILATION_ERROR",
                        path="component",
                        message=f"{type(exc).__name__}: {exc}",
                    )
                ],
            )


__all__ = [
    "A2UICompiler",
    "ChartPlanHandler",
    "CollectionPlanHandler",
    "CompilationContext",
    "CompilationResult",
    "CustomLayoutPlanHandler",
    "FormPlanHandler",
    "PLAN_HANDLERS",
    "PresentationPlanHandler",
    "SummaryPlanHandler",
    "TablePlanHandler",
]
