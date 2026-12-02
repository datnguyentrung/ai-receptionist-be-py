"""Deterministic grounding and fail-safe presentation for trusted datasets."""

from __future__ import annotations

import re
from typing import Any

from app.generative_ui.presentation.models import (
    DisplayValueMapping,
    FieldProjection,
    FormatterSpec,
    FormatterType,
    PresentationPlan,
    TablePresentationPlan,
)

_CURRENCY_FIELD_RE = re.compile(
    r"(?:price|fee|cost|amount|total|tuition|salary|revenue)$", re.IGNORECASE
)
_CAMEL_RE = re.compile(r"(?<!^)(?=[A-Z])")
_NUMBER_RE = re.compile(r"(?<![\w])\d[\d.,]*(?![\w])")


def _humanize(path: str) -> str:
    if path.replace("_", "").isupper():
        return path.replace("_", " ").strip().title()
    return _CAMEL_RE.sub(" ", path.replace("_", " ")).strip().title()


def _formatter(path: str, data_type: str) -> FormatterSpec:
    if _CURRENCY_FIELD_RE.search(path):
        return FormatterSpec(type=FormatterType.CURRENCY, currency="VND")
    if data_type == "integer":
        return FormatterSpec(type=FormatterType.INTEGER)
    if data_type == "number":
        return FormatterSpec(type=FormatterType.DECIMAL)
    if data_type == "boolean":
        return FormatterSpec(type=FormatterType.BOOLEAN)
    if data_type == "date":
        return FormatterSpec(type=FormatterType.DATE)
    if data_type == "datetime":
        return FormatterSpec(type=FormatterType.DATETIME)
    return FormatterSpec(type=FormatterType.TEXT)


def _display_value(path: str, value: Any) -> str:
    if value is None:
        return ""
    if _CURRENCY_FIELD_RE.search(path) and isinstance(value, (int, float)):
        return f"{value:,.0f}".replace(",", ".") + " đồng"
    if isinstance(value, bool):
        return "Có" if value else "Không"
    return str(value).replace("|", "\\|").replace("\n", " ")


def _normalized_number(value: Any) -> str | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return str(float(value)).rstrip("0").rstrip(".")


def _narrative_is_grounded(text: str, datasets: list[dict[str, Any]]) -> bool:
    if not text.strip() or "|" in text:
        return False
    allowed: set[str] = set()
    for dataset in datasets:
        for record in dataset.get("records") or []:
            for value in record.values():
                normalized = _normalized_number(value)
                if normalized is not None:
                    allowed.add(normalized)
    for match in _NUMBER_RE.findall(text):
        normalized = match.replace(".", "").replace(",", ".")
        try:
            normalized = str(float(normalized)).rstrip("0").rstrip(".")
        except ValueError:
            continue
        if normalized not in allowed:
            return False
    return True


def build_grounded_markdown(
    datasets: list[dict[str, Any]],
    *,
    narrative: str = "",
    max_rows: int = 20,
    max_columns: int = 20,
) -> str:
    """Materialize safe scalar records so factual values never depend on an LLM."""
    sections: list[str] = []
    if _narrative_is_grounded(narrative, datasets):
        sections.append(narrative.strip())
    elif datasets:
        sections.append("Dưới đây là thông tin hiện tại được lấy trực tiếp từ dữ liệu của trung tâm:")

    for dataset in datasets:
        records = list(dataset.get("records") or [])[:max_rows]
        fields = [
            field
            for field in (dataset.get("fields") or [])
            if field.get("displayable", True) and not field.get("sensitive", False)
        ][:max_columns]
        paths = [str(field.get("path")) for field in fields if field.get("path")]
        if not records or not paths:
            continue
        title = _humanize(str(dataset.get("entityType") or "Thông tin"))
        header = "| " + " | ".join(_humanize(path) for path in paths) + " |"
        divider = "| " + " | ".join("---" for _ in paths) + " |"
        rows = [
            "| "
            + " | ".join(_display_value(path, record.get(path)) for path in paths)
            + " |"
            for record in records
        ]
        note = ""
        if dataset.get("truncated"):
            note = f"\n\n_Đang hiển thị {len(records)} trên {dataset.get('totalCount', len(records))} mục._"
        sections.append(f"### {title}\n\n" + "\n".join([header, divider, *rows]) + note)
    return "\n\n".join(section for section in sections if section).strip()


def build_default_table_plan(
    datasets: list[dict[str, Any]], *, locale: str = "vi-VN"
) -> TablePresentationPlan | None:
    """Create a zero-LLM table plan containing every safe field within catalog limits."""
    dataset = next(
        (
            item
            for item in datasets
            if item.get("records") and item.get("fields") and item.get("datasetRef")
        ),
        None,
    )
    if dataset is None:
        return None
    columns: list[FieldProjection] = []
    for field in (dataset.get("fields") or [])[:20]:
        path = str(field.get("path") or "")
        if not path or field.get("sensitive") or not field.get("displayable", True):
            continue
        mappings = [
            DisplayValueMapping(sourceValue=value, displayLabel=str(value))
            for value in (field.get("distinctValues") or [])
        ]
        columns.append(
            FieldProjection(
                sourcePath=path,
                label=_humanize(path),
                formatter=_formatter(path, str(field.get("dataType") or "string")),
                displayValues=mappings,
                alignment=(
                    "end"
                    if str(field.get("dataType")) in {"integer", "number"}
                    else "start"
                ),
            )
        )
    if not columns:
        return None
    return TablePresentationPlan(
        component="data_table",
        title=_humanize(str(dataset.get("entityType") or "Thông tin")),
        locale=locale,
        datasetRef=str(dataset["datasetRef"]),
        columns=columns,
        maxRows=min(100, max(1, len(dataset.get("records") or []))),
    )


def plan_covers_dataset(
    plan: PresentationPlan | None, datasets: list[dict[str, Any]]
) -> bool:
    if plan is None:
        return False
    payload = plan.model_dump(by_alias=True, exclude_none=True)
    dataset_ref = payload.get("datasetRef")
    dataset = next(
        (item for item in datasets if item.get("datasetRef") == dataset_ref), None
    )
    if dataset is None:
        return False
    displayable = {
        str(field["path"])
        for field in (dataset.get("fields") or [])[:20]
        if field.get("path")
        and field.get("displayable", True)
        and not field.get("sensitive", False)
    }
    quantitative = {
        str(field["path"])
        for field in (dataset.get("fields") or [])[:20]
        if field.get("path")
        and str(field.get("dataType")) in {"integer", "number"}
        and field.get("displayable", True)
        and not field.get("sensitive", False)
    }

    def collect(value: Any) -> set[str]:
        if isinstance(value, dict):
            found = {str(value["sourcePath"])} if value.get("sourcePath") else set()
            for child in value.values():
                found.update(collect(child))
            return found
        if isinstance(value, list):
            found: set[str] = set()
            for child in value:
                found.update(collect(child))
            return found
        return set()

    selected = collect(payload)
    if not selected.intersection(displayable):
        return False
    return not quantitative or bool(selected.intersection(quantitative))


__all__ = [
    "build_default_table_plan",
    "build_grounded_markdown",
    "plan_covers_dataset",
]
