"""Dynamic Structured Output Schema Builder & Gemini Compatibility Layer."""

from __future__ import annotations

import json
from dataclasses import dataclass
from functools import lru_cache
from typing import Any

from app.generative_ui.presentation.schema_registry import (
    COMPONENT_FAMILY_REGISTRY,
    PLAN_FAMILY_MODELS,
    SchemaFamily,
    group_components,
)
from app.generative_ui.presentation_policy import PresentationEligibility

_SCHEMA_VERSION = "1.1"
_CATALOG_VERSION = "1.0"

_PRUNED_KEYWORDS = frozenset(
    {
        "minLength",
        "maxLength",
        "minimum",
        "maximum",
        "minItems",
        "maxItems",
        "pattern",
        "format",
        "default",
        "title",
    }
)


@dataclass(frozen=True, slots=True)
class ComposerSchemaKey:
    schema_version: str
    catalog_version: str
    provider_profile: str
    ui_enabled: bool
    allowed_components: tuple[str, ...]
    allow_additional_plans: bool = False


@dataclass(frozen=True, slots=True)
class SchemaBuildResult:
    schema: dict[str, Any]
    schema_size_before: int
    schema_size_after: int
    union_branches_before: int
    union_branches_after: int
    removed_constraint_count: int
    family_count: int
    allowed_component_count: int
    cache_hit: bool


def _count_anyof(node: Any) -> int:
    if isinstance(node, list):
        return sum(_count_anyof(item) for item in node)
    if isinstance(node, dict):
        count = len(node["anyOf"]) if isinstance(node.get("anyOf"), list) else 0
        return count + sum(_count_anyof(v) for v in node.values())
    return 0


def to_gemini_compatible_schema(node: Any) -> Any:
    """Chuyển đổi đệ quy JSON Schema sang tập con tương thích Gemini Developer API."""
    if isinstance(node, list):
        return [to_gemini_compatible_schema(item) for item in node]
    if not isinstance(node, dict):
        return node

    result: dict[str, Any] = {}
    for key, value in node.items():
        if key == "additionalProperties":
            continue
        if key == "const":
            result["enum"] = [value]
            continue
        if key == "oneOf":
            result["anyOf"] = to_gemini_compatible_schema(value)
            continue
        result[key] = to_gemini_compatible_schema(value)
    return result


def simplify_provider_schema(
    node: Any,
    *,
    is_optional_prop: bool = False,
    stats: dict[str, int] | None = None,
) -> Any:
    """Loại bỏ constraint gây bùng nổ FSM state trên bản schema độc lập (không chạm properties)."""
    if isinstance(node, list):
        return [simplify_provider_schema(item, stats=stats) for item in node]
    if not isinstance(node, dict):
        return node

    # Rút gọn anyOf: [X, {"type": "null"}] chỉ khi field là optional (có thể bỏ qua)
    any_of = node.get("anyOf")
    if is_optional_prop and isinstance(any_of, list) and len(any_of) == 2:
        non_null = [
            item
            for item in any_of
            if not (isinstance(item, dict) and item.get("type") == "null")
        ]
        if len(non_null) == 1:
            if stats is not None:
                stats["removed"] += 1
            return simplify_provider_schema(non_null[0], is_optional_prop=False, stats=stats)

    required_fields = set(node.get("required") or [])
    result: dict[str, Any] = {}
    for key, value in node.items():
        if key in _PRUNED_KEYWORDS:
            if stats is not None:
                stats["removed"] += 1
            continue
        if key == "properties" and isinstance(value, dict):
            # Không xóa field nghiệp vụ tên 'title', 'default', 'format' bên trong properties
            result["properties"] = {
                prop_name: simplify_provider_schema(
                    prop_schema,
                    is_optional_prop=(prop_name not in required_fields),
                    stats=stats,
                )
                for prop_name, prop_schema in value.items()
            }
            continue
        if key == "$defs" and isinstance(value, dict):
            result["$defs"] = {
                def_name: simplify_provider_schema(def_schema, stats=stats)
                for def_name, def_schema in value.items()
            }
            continue
        result[key] = simplify_provider_schema(value, stats=stats)
    return result


def _text_only_schema() -> dict[str, Any]:
    return {
        "type": "object",
        "properties": {
            "presentationMode": {"type": "string", "enum": ["TEXT"]},
            "fullTextAnswer": {"type": "string"},
        },
        "required": ["presentationMode", "fullTextAnswer"],
    }


def _build_family_plan_schema(
    family: SchemaFamily,
    allowed_for_family: tuple[str, ...],
    merged_defs: dict[str, Any],
) -> dict[str, Any]:
    model_cls = PLAN_FAMILY_MODELS[family]
    raw_schema = model_cls.model_json_schema(by_alias=True)

    defs = raw_schema.pop("$defs", None)
    if isinstance(defs, dict):
        for def_name, def_body in defs.items():
            if def_name not in merged_defs:
                merged_defs[def_name] = def_body

    props = raw_schema.get("properties")
    if isinstance(props, dict) and "component" in props:
        props["component"] = {
            "type": "string",
            "enum": list(allowed_for_family),
        }

    return raw_schema


def _compile_schema_payload(key: ComposerSchemaKey) -> tuple[str, dict[str, int]]:
    if not key.ui_enabled or not key.allowed_components:
        raw = to_gemini_compatible_schema(_text_only_schema())
        raw_json = json.dumps(raw, ensure_ascii=False)
        return raw_json, {
            "size_before": len(raw_json),
            "size_after": len(raw_json),
            "branches_before": 0,
            "branches_after": 0,
            "removed": 0,
            "family_count": 0,
        }

    grouped = group_components(key.allowed_components)
    if not grouped:
        raw = to_gemini_compatible_schema(_text_only_schema())
        raw_json = json.dumps(raw, ensure_ascii=False)
        return raw_json, {
            "size_before": len(raw_json),
            "size_after": len(raw_json),
            "branches_before": 0,
            "branches_after": 0,
            "removed": 0,
            "family_count": 0,
        }

    merged_defs: dict[str, Any] = {}
    family_schemas: list[dict[str, Any]] = []

    for family, comps in grouped.items():
        def_name = f"{family.value}_Plan"
        family_schema = _build_family_plan_schema(family, comps, merged_defs)
        merged_defs[def_name] = family_schema
        family_schemas.append({"$ref": f"#/$defs/{def_name}"})

    if len(family_schemas) == 1:
        plan_schema: dict[str, Any] = {
            "anyOf": [family_schemas[0], {"type": "null"}]
        }
        additional_item_schema: dict[str, Any] = family_schemas[0]
    else:
        plan_schema = {"anyOf": [*family_schemas, {"type": "null"}]}
        additional_item_schema = {"anyOf": family_schemas}

    properties: dict[str, Any] = {
        "presentationMode": {"type": "string", "enum": ["TEXT", "UI"]},
        "fullTextAnswer": {"type": "string"},
        "supplementaryText": {
            "anyOf": [{"type": "string"}, {"type": "null"}]
        },
        "presentationPlan": plan_schema,
    }
    if key.allow_additional_plans:
        properties["additionalPlans"] = {
            "type": "array",
            "items": additional_item_schema,
        }

    envelope: dict[str, Any] = {
        "type": "object",
        "properties": properties,
        "required": ["presentationMode", "fullTextAnswer"],
    }
    if merged_defs:
        envelope["$defs"] = merged_defs

    compatible = to_gemini_compatible_schema(envelope)
    size_before = len(json.dumps(compatible, ensure_ascii=False))
    branches_before = _count_anyof(compatible)

    stats = {"removed": 0}
    simplified = simplify_provider_schema(compatible, stats=stats)
    simplified_json = json.dumps(simplified, ensure_ascii=False)

    return simplified_json, {
        "size_before": size_before,
        "size_after": len(simplified_json),
        "branches_before": branches_before,
        "branches_after": _count_anyof(simplified),
        "removed": stats["removed"],
        "family_count": len(grouped),
    }


@lru_cache(maxsize=128)
def _get_cached_schema_entry(key: ComposerSchemaKey) -> tuple[str, dict[str, int]]:
    return _compile_schema_payload(key)


def build_composer_schema_with_metrics(
    eligibility: PresentationEligibility,
    *,
    model_name: str,
    allow_additional_plans: bool = False,
) -> SchemaBuildResult:
    """Trả về JSON Schema đã tối giản cho Gemini kèm metrics observability."""
    valid_components = tuple(
        sorted(
            {
                comp
                for comp in eligibility.allowed_components
                if comp in COMPONENT_FAMILY_REGISTRY
            }
        )
    )
    key = ComposerSchemaKey(
        schema_version=_SCHEMA_VERSION,
        catalog_version=_CATALOG_VERSION,
        provider_profile=f"gemini_dev:{model_name}",
        ui_enabled=bool(eligibility.enabled and valid_components),
        allowed_components=valid_components,
        allow_additional_plans=allow_additional_plans,
    )
    hits_before = _get_cached_schema_entry.cache_info().hits
    schema_json, meta = _get_cached_schema_entry(key)
    cache_hit = _get_cached_schema_entry.cache_info().hits > hits_before

    return SchemaBuildResult(
        schema=json.loads(schema_json),
        schema_size_before=meta["size_before"],
        schema_size_after=meta["size_after"],
        union_branches_before=meta["branches_before"],
        union_branches_after=meta["branches_after"],
        removed_constraint_count=meta["removed"],
        family_count=meta["family_count"],
        allowed_component_count=len(valid_components),
        cache_hit=cache_hit,
    )


def build_composer_schema(
    eligibility: PresentationEligibility,
    *,
    model_name: str,
    allow_additional_plans: bool = False,
) -> dict[str, Any]:
    return build_composer_schema_with_metrics(
        eligibility,
        model_name=model_name,
        allow_additional_plans=allow_additional_plans,
    ).schema


__all__ = [
    "ComposerSchemaKey",
    "SchemaBuildResult",
    "build_composer_schema",
    "build_composer_schema_with_metrics",
    "simplify_provider_schema",
    "to_gemini_compatible_schema",
]
