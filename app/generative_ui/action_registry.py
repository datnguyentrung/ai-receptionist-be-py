"""Allowlisted UI actions; render requests may reference only registered actions."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel, Field


@dataclass(frozen=True, slots=True)
class ActionDefinition:
    action_id: str
    kind: Literal["UI_LOCAL", "AGENT_EVENT", "BUSINESS_ACTION"]
    payload_schema: type[BaseModel] | None = None
    auth_policy: str = "authenticated"
    confirmation_required: bool = False
    idempotency_required: bool = True
    handler: Callable[..., Any] | None = None


class ActionRegistry:
    def __init__(self, actions: list[ActionDefinition] | None = None) -> None:
        self._actions = {action.action_id: action for action in actions or []}

    def action_ids(self) -> tuple[str, ...]:
        return tuple(self._actions.keys())

    def require(self, action_ids: list[str]) -> list[ActionDefinition]:
        unknown = [
            action_id for action_id in action_ids if action_id not in self._actions
        ]
        if unknown:
            raise ValueError(f"Unknown presentation actions: {', '.join(unknown)}")
        return [self._actions[action_id] for action_id in action_ids]


class ConversationIntent(BaseModel):
    intent: str = Field(min_length=1, max_length=4000)
    entityId: str | None = Field(default=None, max_length=200)


async def _register_lead(payload: BaseModel) -> dict[str, Any]:
    from app.agent.tools.lead_registration_tools import register_lead
    data = payload.model_dump(mode="json", exclude_none=True)
    return await register_lead(
        full_name=data["fullName"], phone_number=data["phoneNumber"],
        birth_date=data["birthDate"], email=data.get("email", ""),
        acquisition_source=data.get("acquisitionSource", ""),
        marketing_content_id=data.get("marketingContentId", ""),
        referral_journey_token=data.get("referralJourneyToken", ""),
        note=data.get("note", ""), confirmed=True,
    )


from app.agent.tools.lead_registration_tools import TbotLeadInput

action_registry = ActionRegistry([
    ActionDefinition("conversation.continue", "AGENT_EVENT", ConversationIntent),
    ActionDefinition("admission.register_lead", "BUSINESS_ACTION", TbotLeadInput,
                     auth_policy="authenticated", confirmation_required=True,
                     handler=_register_lead),
])


__all__ = ["ActionDefinition", "ActionRegistry", "action_registry"]
