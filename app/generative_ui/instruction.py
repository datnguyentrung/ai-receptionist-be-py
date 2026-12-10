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
        "card_list",
        "key_value_list",
        "quick_replies",
        "action_button",
        "form",
        "text_input",
        "phone_input",
        "date_picker",
        "email_input",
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
        "schedule_list",
        "key_value_list",
        "quick_replies",
        "action_button",
    ),
    "CENTER_INFO_AGENT": (
        "stack",
        "markdown",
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
    agent_name: str, tool_names: tuple[str, ...] = ()
) -> tuple[str, ...]:
    names = DOMAIN_COMPONENTS.get(agent_name, ())
    if agent_name == "ADMISSION_AGENT" and "register_lead" not in tool_names:
        names = tuple(
            n
            for n in names
            if n
            not in {"form", "text_input", "phone_input", "date_picker", "email_input"}
        )
    return names


@lru_cache(maxsize=32)
def agent_a2ui_instruction(agent_name: str, tool_names: tuple[str, ...] = ()) -> str:
    domain = agent_name.removesuffix("_AGENT").lower()
    body = (PROMPT_ROOT / domain / "a2ui_agent.xml").read_text(encoding="utf-8")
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
    actions = ["conversation.continue"]
    if agent_name == "ADMISSION_AGENT" and "register_lead" in tool_names:
        actions.append("admission.register_lead")
        from app.agent.tools.lead_registration_tools import TbotLeadInput

        schema["businessInput"] = TbotLeadInput.model_json_schema()
    return (
        common
        + "\n\n"
        + body
        + "\n\n## Runtime scope (authoritative)\n"
        + f"Agent: {agent_name}; tools: {', '.join(tool_names)}; actions: {', '.join(actions)}.\n"
        + "Only the following component schemas are permitted; examples outside this runtime scope are inactive.\n"
        + json.dumps(schema, ensure_ascii=False, separators=(",", ":"))
    )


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
