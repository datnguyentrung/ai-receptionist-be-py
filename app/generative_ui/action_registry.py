"""Allowlisted UI actions; Single Source of Truth for UI_LOCAL, AGENT_EVENT, and BUSINESS_ACTION."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


@dataclass(frozen=True, slots=True)
class ActionDefinition:
    action_id: str
    kind: Literal["UI_LOCAL", "AGENT_EVENT", "BUSINESS_ACTION"]
    payload_schema: type[BaseModel] | None = None
    auth_policy: Literal["public", "authenticated"] = "authenticated"
    domain: str = "COMMON"
    allowed_agents: tuple[str, ...] = ()
    required_tools: tuple[str, ...] = ()
    template_id: str | None = None
    template_version: str | None = None
    default_label: str | None = None
    default_variant: str = "primary"
    confirmation_required: bool = False
    idempotency_required: bool = True
    handler: Callable[..., Any] | None = None


class ConversationIntent(BaseModel):
    intent: str = Field(min_length=1, max_length=4000)
    entityId: str | None = Field(default=None, max_length=200)


class OpenTrialFormPayload(BaseModel):
    fullName: str | None = Field(default=None, max_length=100)
    phoneNumber: str | None = Field(default=None, max_length=20)
    birthDate: str | None = Field(default=None, max_length=20)
    email: str | None = Field(default=None, max_length=100)
    note: str | None = Field(default=None, max_length=1000)

    model_config = ConfigDict(extra="ignore")


class ActionRegistry:
    def __init__(self, actions: list[ActionDefinition] | None = None) -> None:
        self._actions: dict[str, ActionDefinition] = {}
        for action in actions or []:
            if action.action_id in self._actions:
                raise ValueError(f"Duplicate action_id: {action.action_id}")
            self._actions[action.action_id] = action

    def get(self, action_id: str) -> ActionDefinition | None:
        return self._actions.get(action_id)

    def list_all(self) -> tuple[ActionDefinition, ...]:
        return tuple(self._actions.values())

    def action_ids(self) -> tuple[str, ...]:
        return tuple(self._actions.keys())

    def register(self, action: ActionDefinition) -> None:
        if action.action_id in self._actions:
            raise ValueError("Duplicate action ID")
        self._actions[action.action_id] = action

    def require(self, action_ids: list[str]) -> list[ActionDefinition]:
        unknown = [
            action_id for action_id in action_ids if action_id not in self._actions
        ]
        if unknown:
            raise ValueError(f"Unknown presentation actions: {', '.join(unknown)}")
        return [self._actions[action_id] for action_id in action_ids]

    def actions_for_agent(
        self,
        agent_name: str,
        tool_names: tuple[str, ...] = (),
        *,
        include_business: bool = False,
    ) -> tuple[ActionDefinition, ...]:
        tool_set = set(tool_names)
        result: list[ActionDefinition] = []
        for action in self._actions.values():
            if action.kind == "BUSINESS_ACTION" and not include_business:
                continue
            if action.allowed_agents and agent_name not in action.allowed_agents:
                continue
            if action.required_tools and not set(action.required_tools).issubset(tool_set):
                continue
            result.append(action)
        return tuple(result)

    def action_ids_for_agent(
        self,
        agent_name: str,
        tool_names: tuple[str, ...] = (),
        *,
        include_business: bool = False,
    ) -> tuple[str, ...]:
        return tuple(
            a.action_id
            for a in self.actions_for_agent(
                agent_name, tool_names, include_business=include_business
            )
        )

    def validate_links(self, template_registry: Any) -> None:
        for action in self._actions.values():
            if action.kind == "UI_LOCAL":
                if not action.template_id:
                    raise ValueError(
                        f"UI_LOCAL action '{action.action_id}' must declare template_id"
                    )
                template = template_registry.get(
                    action.template_id, action.template_version
                )
                if template is None:
                    raise ValueError(
                        f"UI_LOCAL action '{action.action_id}' references unknown template "
                        f"'{action.template_id}@{action.template_version or 'latest'}'"
                    )
                submit_def = self.get(template.submit_action)
                if submit_def is None or submit_def.kind != "BUSINESS_ACTION":
                    raise ValueError(
                        f"Template '{template.template_id}' submit_action "
                        f"'{template.submit_action}' must be a registered BUSINESS_ACTION"
                    )
            elif action.kind == "BUSINESS_ACTION":
                if action.handler is None or action.payload_schema is None:
                    raise ValueError(
                        f"BUSINESS_ACTION '{action.action_id}' must declare handler and payload_schema"
                    )


action_registry = ActionRegistry([
    ActionDefinition("interaction.dismiss", "UI_LOCAL", auth_policy="public"),
    ActionDefinition("interaction.edit", "UI_LOCAL"),
    ActionDefinition("conversation.respond", "AGENT_EVENT", auth_policy="public"),
])


async def _register_lead(payload: BaseModel) -> dict[str, Any]:
    from app.agent.tools.lead_registration_tools import register_lead

    data = payload.model_dump(mode="json", exclude_none=True)
    return await register_lead(
        full_name=data["fullName"],
        phone_number=data["phoneNumber"],
        birth_date=data["birthDate"],
        email=data.get("email", ""),
        acquisition_source=data.get("acquisitionSource", ""),
        marketing_content_id=data.get("marketingContentId", ""),
        referral_journey_token=data.get("referralJourneyToken", ""),
        note=data.get("note", ""),
        confirmed=True,
    )


from app.agent.tools.lead_registration_tools import TbotLeadInput

action_registry = ActionRegistry(
    [
        ActionDefinition(
            action_id="conversation.continue",
            kind="AGENT_EVENT",
            payload_schema=ConversationIntent,
            auth_policy="public",
            domain="COMMON",
            allowed_agents=(),
            confirmation_required=False,
            idempotency_required=True,
        ),
        ActionDefinition(
            action_id="admission.open_trial_form",
            kind="UI_LOCAL",
            payload_schema=OpenTrialFormPayload,
            auth_policy="public",
            domain="ADMISSION",
            allowed_agents=(
                "ADMISSION_AGENT",
                "TUITION_AGENT",
                "TRAINING_AGENT",
                "CENTER_INFO_AGENT",
            ),
            required_tools=(),
            template_id="admission.trial_registration_form",
            template_version="1.0",
            default_label="Đăng ký tập thử",
            default_variant="primary",
            confirmation_required=False,
            idempotency_required=False,
        ),
        ActionDefinition(
            action_id="admission.register_lead",
            kind="BUSINESS_ACTION",
            payload_schema=TbotLeadInput,
            auth_policy="authenticated",
            domain="ADMISSION",
            allowed_agents=("ADMISSION_AGENT",),
            required_tools=(),
            confirmation_required=True,
            idempotency_required=True,
            handler=_register_lead,
        ),
    ]
)


__all__ = [
    "ActionDefinition",
    "ActionRegistry",
    "ConversationIntent",
    "OpenTrialFormPayload",
    "action_registry",
]
