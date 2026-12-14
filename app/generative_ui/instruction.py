"""Agent-scoped prompt assembly; no presentation model or mode registry."""

from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path
from typing import Any

from app.generative_ui.catalog import load_catalog

PROMPT_ROOT = Path(__file__).resolve().parents[1] / "agent" / "domains"
COMMON_PATH = Path(__file__).resolve().parents[1] / "agent" / "a2ui" / "common_rules.md"
# Component exposure only; response modes remain exclusively in Markdown prompts.
DOMAIN_COMPONENTS = {
    "ADMISSION_AGENT": (
        "stack",
        "markdown",
        "data_table",
        "card_list",
        "key_value_list",
        "quick_replies",
        "action_button",
    ),
    "TUITION_AGENT": (
        "stack",
        "markdown",
        "data_table",
        "key_value_list",
        "quick_replies",
        "action_button",
    ),
    "TRAINING_AGENT": (
        "stack",
        "markdown",
        "data_table",
        "card_list",
        "schedule_list",
        "key_value_list",
        "quick_replies",
        "action_button",
    ),
    "CENTER_INFO_AGENT": (
        "stack",
        "markdown",
        "data_table",
        "card_list",
        "key_value_list",
        "quick_replies",
        "link_button",
        "action_button",
    ),
    "CHATCHIT_AGENT": ("quick_replies", "action_button"),
    "INGESTION_AGENT": (),
}


def scoped_components(
    agent_name: str,
    tool_names: tuple[str, ...] = (),
    supported_components: tuple[str, ...] | None = None,
) -> tuple[str, ...]:
    del tool_names  # Form rendering is decoupled from register_lead tool scope.
    names = DOMAIN_COMPONENTS.get(agent_name, ())
    if supported_components:
        supported_set = set(supported_components)
        names = tuple(n for n in names if n in supported_set)
    return names


@lru_cache(maxsize=64)
def _build_agent_a2ui_instruction(
    agent_name: str,
    tool_names: tuple[str, ...],
    common_mtime_ns: int,
    domain_mtime_ns: int,
    catalog_sha256: str,
) -> str:
    del common_mtime_ns, domain_mtime_ns, catalog_sha256
    domain = agent_name.removesuffix("_AGENT").lower()
    domain_path = PROMPT_ROOT / domain / "a2ui_agent.xml"
    body = domain_path.read_text(encoding="utf-8") if domain_path.exists() else ""
    common = COMMON_PATH.read_text(encoding="utf-8")
    catalog = load_catalog().document
    names = scoped_components(agent_name, tool_names)
    # Include only transitively referenced local definitions, never the full catalog.
    schemas = {
        name: {
            key: value
            for key, value in catalog["components"][name].items()
            if key not in {"allowedParents", "allowedChildren"}
        }
        for name in names
    }
    defs = {}
    pending = json.dumps(schemas)
    while True:
        refs = (
            set(re.findall(r'"\$ref":\s*"#/\$defs/([A-Za-z0-9_]+)', pending))
            - defs.keys()
        )
        if not refs:
            break
        for ref in sorted(refs):
            defs[ref] = catalog["$defs"][ref]
        pending = json.dumps(defs)
    schema = {"components": schemas, "$defs": defs}
    from app.generative_ui.action_registry import action_registry

    permitted_actions = action_registry.actions_for_agent(
        agent_name, tool_names, include_business=False
    )
    actions = [a.action_id for a in permitted_actions]
    action_hints = [
        f"{a.action_id} ({a.kind})"
        + (f" -> template {a.template_id}" if a.template_id else "")
        for a in permitted_actions
    ]
    parts = [common]
    if body:
        parts.append(body)
    parts.append(
        "## Runtime scope (authoritative)\n"
        + f"Agent: {agent_name}; tools: {', '.join(tool_names)}; actions: {', '.join(actions)}.\n"
        + f"Action contracts: {'; '.join(action_hints)}.\n"
        + "Only the following component schemas are permitted; examples outside this runtime scope are inactive.\n"
        + json.dumps(schema, ensure_ascii=False, separators=(",", ":"))
    )
    return "\n\n".join(parts)


def agent_a2ui_instruction(agent_name: str, tool_names: tuple[str, ...] = ()) -> str:
    domain = agent_name.removesuffix("_AGENT").lower()
    domain_path = PROMPT_ROOT / domain / "a2ui_agent.xml"
    common_mtime_ns = COMMON_PATH.stat().st_mtime_ns if COMMON_PATH.exists() else 0
    domain_mtime_ns = domain_path.stat().st_mtime_ns if domain_path.exists() else 0
    catalog_sha256 = load_catalog().sha256
    return _build_agent_a2ui_instruction(
        agent_name,
        tuple(tool_names),
        common_mtime_ns,
        domain_mtime_ns,
        catalog_sha256,
    )


def clear_instruction_cache() -> None:
    _build_agent_a2ui_instruction.cache_clear()


def compact_a2ui_instruction(capabilities: tuple[str, ...] | None = None) -> str:
    return COMMON_PATH.read_text(encoding="utf-8")


# Kept for compatibility imports only, never injected as a render-request instruction.
DEFERRED_RENDER_INSTRUCTION = ""


def compose_instruction(
    base_instruction: str,
    *,
    agent_name: str | None = None,
    tool_names: tuple[str, ...] = (),
):
    async def provider(context: Any) -> str:
        enabled = context.state.get("a2ui:enabled", False)
        preference = context.state.get("presentation:preference", "AUTO")
        if not enabled or preference == "TEXT_ONLY" or agent_name is None:
            return (
                base_instruction
                + "\nAnswer in Text/Markdown only. Do not emit UI protocol blocks."
            )
        return (
            base_instruction + "\n\n" + agent_a2ui_instruction(agent_name, tool_names)
        )

    return provider
