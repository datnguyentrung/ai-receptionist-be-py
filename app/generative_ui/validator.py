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


def validate_a2ui_messages(
    messages: list[dict[str, Any]], *,
    allowed_components: tuple[str, ...] | None = None,
    allowed_actions: tuple[str, ...] | None = None,
) -> None:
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

        from app.generative_ui.action_registry import action_registry
        def inspect(value: Any) -> None:
            if isinstance(value, dict):
                if "@path" in value:
                    pointer = value["@path"]
                    if not isinstance(pointer, str) or not pointer.startswith("/"):
                        raise A2uiValidationFailure("Invalid data binding")
                    current = surface.get("dataModel", {})
                    for token in pointer.split("/")[1:]:
                        token = token.replace("~1", "/").replace("~0", "~")
                        if not isinstance(current, dict) or token not in current:
                            raise A2uiValidationFailure("Unresolved data binding")
                        current = current[token]
                event = value.get("event")
                if isinstance(event, dict):
                    name = event.get("name", "")
                    definition = action_registry.require([name])[0]
                    if allowed_actions is not None and name not in allowed_actions:
                        raise A2uiValidationFailure("Action outside agent/task scope")
                    event_ctx = event.get("context") or {}
                    if not isinstance(event_ctx, dict):
                        raise A2uiValidationFailure("Action context must be an object")
                    forbidden_keys = {"url", "endpoint", "handler", "apiUrl", "method"}
                    if forbidden_keys & set(event_ctx):
                        raise A2uiValidationFailure("Action context contains untrusted execution fields")
                    if name == "conversation.continue" and not event_ctx.get("intent"):
                        raise A2uiValidationFailure("Conversational action requires carried intent")
                    if definition.kind == "UI_LOCAL":
                        from app.generative_ui.template_registry import template_registry
                        tpl_id = event_ctx.get("templateId") or definition.template_id
                        tpl_ver = event_ctx.get("templateVersion") or definition.template_version
                        if not tpl_id or template_registry.get(str(tpl_id), str(tpl_ver) if tpl_ver else None) is None:
                            raise A2uiValidationFailure("UI_LOCAL action references unknown template")
                        if definition.template_id and tpl_id != definition.template_id:
                            raise A2uiValidationFailure("UI_LOCAL action templateId mismatch")
                for nested in value.values():
                    inspect(nested)
            elif isinstance(value, list):
                for nested in value:
                    inspect(nested)
        for component in components:
            if allowed_components is not None and component["component"] not in allowed_components:
                raise A2uiValidationFailure("Component outside agent/task scope")
            schema = loaded.document["components"][component["component"]]
            if set(component) - set(schema.get("properties", {})) - {"id"}:
                raise A2uiValidationFailure("Unknown component properties")
            options = component.get("options", [])
            if options and len({option["value"] for option in options}) != len(options):
                raise A2uiValidationFailure("Duplicate option values")
            inspect(component)
            if component["component"] in {"text_input", "phone_input", "email_input", "date_picker"}:
                binding = component.get("value")
                if binding:
                    current = surface.get("dataModel", {})
                    for token in binding["@path"].split("/")[1:]:
                        current = current[token.replace("~1", "/").replace("~0", "~")]
                    if not isinstance(current, str):
                        raise A2uiValidationFailure("Input binding requires a string")
            action_name = component.get("action", {}).get("event", {}).get("name")
            if action_name == "admission.register_lead":
                if component["component"] != "form":
                    raise A2uiValidationFailure("Registration requires a form")
                from app.agent.tools.lead_registration_tools import TbotLeadInput
                required = set(TbotLeadInput.model_json_schema()["required"])
                fields = [by_id[child] for child in _children(component) if child in by_id]
                bound_names = [field["value"]["@path"].split("/")[-1]
                               for field in fields if field.get("value")]
                if len(bound_names) != len(set(bound_names)):
                    raise A2uiValidationFailure("Registration form has duplicate field bindings")
                if set(bound_names) - set(TbotLeadInput.model_fields):
                    raise A2uiValidationFailure("Registration form contains fields outside its DTO")
                keys = {field.get("value", {}).get("@path", "").split("/")[-1]
                        for field in fields if field.get("required")}
                if not required <= keys:
                    raise A2uiValidationFailure("Registration form missing required DTO fields")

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
                child = component_map.get(child_id)
                if child is not None:
                    parent_schema = loaded.document["components"][component["component"]]
                    if child["component"] not in parent_schema.get("allowedChildren", []):
                        raise A2uiValidationFailure("Child component is not allowed by its parent")
                visit(child_id, depth + 1)
            active.remove(component_id)
            complete.add(component_id)

        visit("root", 1)
        if len(visited) != len(components):
            raise A2uiValidationFailure("Unreachable component")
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
