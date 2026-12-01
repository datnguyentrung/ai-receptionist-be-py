"""Application security limits layered on top of the official A2UI compiler."""

from __future__ import annotations

import json
from collections.abc import Iterable
from typing import Any
from urllib.parse import urlparse

from app.core.config import settings
from app.generative_ui.catalog import load_catalog


class A2uiValidationFailure(ValueError):
    pass


def _child_property_names(component_type: str) -> set[str]:
    schema = load_catalog().document["components"].get(component_type, {})
    result: set[str] = set()
    for name, prop in schema.get("properties", {}).items():
        serialized = json.dumps(prop, separators=(",", ":"))
        if "ChildList" in serialized or '"Child"' in serialized:
            result.add(name)
    return result


def _children(component: dict[str, Any]) -> Iterable[str]:
    for prop in _child_property_names(str(component.get("component", ""))):
        value = component.get(prop)
        if isinstance(value, str):
            yield value
        elif isinstance(value, list):
            yield from (item for item in value if isinstance(item, str))


def _validate_urls(value: Any, path: str = "") -> None:
    if isinstance(value, dict):
        for key, nested in value.items():
            next_path = f"{path}/{key}"
            if (
                key.lower() in {"url", "src", "href", "thumbnailurl", "downloadurl"}
                and isinstance(nested, str)
                and nested
            ):
                parsed = urlparse(nested)
                if parsed.scheme not in {"http", "https"} or not parsed.netloc:
                    raise A2uiValidationFailure(f"Unsafe URL at {next_path}")
            _validate_urls(nested, next_path)
    elif isinstance(value, list):
        for index, nested in enumerate(value):
            _validate_urls(nested, f"{path}/{index}")


def validate_a2ui_messages(messages: list[dict[str, Any]]) -> None:
    encoded = json.dumps(messages, ensure_ascii=False).encode()
    if len(encoded) > settings.A2UI_MAX_PAYLOAD_BYTES:
        raise A2uiValidationFailure("A2UI payload exceeds configured byte limit")

    creates = [m["createSurface"] for m in messages if "createSurface" in m]
    if len(creates) > settings.A2UI_MAX_SURFACES_PER_RESPONSE:
        raise A2uiValidationFailure("Too many A2UI surfaces")

    loaded = load_catalog()
    for surface in creates:
        if surface.get("catalogId") != loaded.catalog_id:
            raise A2uiValidationFailure("Unsupported catalogId")
        components = surface.get("components") or []
        if len(components) > settings.A2UI_MAX_COMPONENTS_PER_SURFACE:
            raise A2uiValidationFailure("Too many components in surface")
        by_id = {str(item.get("id")): item for item in components}
        if len(by_id) != len(components):
            raise A2uiValidationFailure("Duplicate component id")
        if "root" not in by_id:
            raise A2uiValidationFailure("Surface has no root component")
        unknown_types = sorted(
            {
                str(item.get("component"))
                for item in components
                if str(item.get("component")) not in loaded.document["components"]
            }
        )
        if unknown_types:
            raise A2uiValidationFailure(
                f"Unsupported component types: {', '.join(unknown_types)}"
            )

        visiting: set[str] = set()
        visited: set[str] = set()

        def visit(
            component_id: str,
            depth: int,
            *,
            component_map: dict[str, dict[str, Any]] = by_id,
            active: set[str] = visiting,
            complete: set[str] = visited,
        ) -> None:
            if depth > settings.A2UI_MAX_COMPONENT_DEPTH:
                raise A2uiValidationFailure("Component tree exceeds depth limit")
            if component_id in active:
                raise A2uiValidationFailure("Component tree contains a cycle")
            component = component_map.get(component_id)
            if component is None:
                raise A2uiValidationFailure(f"Unknown child component: {component_id}")
            if component_id in complete:
                return
            active.add(component_id)
            for child_id in _children(component):
                visit(child_id, depth + 1)
            active.remove(component_id)
            complete.add(component_id)

        visit("root", 1)
        _validate_urls(surface)


def declared_action(
    components: list[dict[str, Any]], component_id: str, action_name: str
) -> bool:
    component = next(
        (item for item in components if item.get("id") == component_id), None
    )
    if component is None:
        return False

    def inspect(value: Any) -> bool:
        if isinstance(value, dict):
            event = value.get("event")
            if isinstance(event, dict) and event.get("name") == action_name:
                return True
            return any(inspect(nested) for nested in value.values())
        if isinstance(value, list):
            return any(inspect(nested) for nested in value)
        return False

    return inspect(component)
