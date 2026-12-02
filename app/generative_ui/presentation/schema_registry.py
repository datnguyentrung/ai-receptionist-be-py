"""Schema Family Registry mapping A2UI components to PresentationPlan families."""

from __future__ import annotations

from enum import StrEnum
from typing import Literal, get_args, get_origin

from pydantic import BaseModel

from app.generative_ui.presentation.models import (
    ChartPresentationPlan,
    CollectionPresentationPlan,
    CustomPresentationPlan,
    FormPresentationPlan,
    SummaryPresentationPlan,
    TablePresentationPlan,
)


class SchemaFamily(StrEnum):
    TABLE = "TABLE"
    COLLECTION = "COLLECTION"
    CHART = "CHART"
    SUMMARY = "SUMMARY"
    FORM = "FORM"
    CUSTOM = "CUSTOM"


PLAN_FAMILY_MODELS: dict[SchemaFamily, type[BaseModel]] = {
    SchemaFamily.TABLE: TablePresentationPlan,
    SchemaFamily.COLLECTION: CollectionPresentationPlan,
    SchemaFamily.CHART: ChartPresentationPlan,
    SchemaFamily.SUMMARY: SummaryPresentationPlan,
    SchemaFamily.FORM: FormPresentationPlan,
    SchemaFamily.CUSTOM: CustomPresentationPlan,
}


def _build_component_family_registry() -> dict[str, SchemaFamily]:
    """Trích xuất mapping component -> SchemaFamily trực tiếp từ Pydantic models."""
    registry: dict[str, SchemaFamily] = {}
    for family, model_cls in PLAN_FAMILY_MODELS.items():
        field_info = model_cls.model_fields.get("component")
        if field_info is None:
            continue
        annotation = field_info.annotation
        if get_origin(annotation) is Literal:
            for component in get_args(annotation):
                if isinstance(component, str):
                    registry[component] = family
    return registry


COMPONENT_FAMILY_REGISTRY: dict[str, SchemaFamily] = _build_component_family_registry()


def resolve_family(component: str) -> SchemaFamily:
    """Trả về SchemaFamily tương ứng với component; ném KeyError nếu chưa đăng ký."""
    if component not in COMPONENT_FAMILY_REGISTRY:
        raise KeyError(f"Unregistered presentation component: {component!r}")
    return COMPONENT_FAMILY_REGISTRY[component]


def resolve_model(component: str) -> type[BaseModel]:
    """Trả về Pydantic model class tương ứng với component."""
    return PLAN_FAMILY_MODELS[resolve_family(component)]


def group_components(
    components: tuple[str, ...] | list[str],
) -> dict[SchemaFamily, tuple[str, ...]]:
    """Nhóm các component hợp lệ theo SchemaFamily, giữ thứ tự ổn định và loại trùng."""
    grouped: dict[SchemaFamily, list[str]] = {}
    seen: set[str] = set()
    for comp in components:
        if not comp or comp in seen:
            continue
        seen.add(comp)
        family = resolve_family(comp)
        grouped.setdefault(family, []).append(comp)
    return {family: tuple(items) for family, items in grouped.items()}


__all__ = [
    "COMPONENT_FAMILY_REGISTRY",
    "PLAN_FAMILY_MODELS",
    "SchemaFamily",
    "group_components",
    "resolve_family",
    "resolve_model",
]
