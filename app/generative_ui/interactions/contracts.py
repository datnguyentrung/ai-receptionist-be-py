"""Small, validated interface between domain inference and UI execution."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

from pydantic import BaseModel, ConfigDict, Field

from app.generative_ui.presentation.models import FormPresentationPlan


class InteractionProposal(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)
    interaction_id: str = Field(alias="interactionId", max_length=120)
    context: dict[str, Any] = Field(default_factory=dict)


class DomainUiOutput(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)
    answer: str = Field(max_length=32000)
    interaction_proposals: list[InteractionProposal] = Field(
        default_factory=list, alias="interactionProposals", max_length=3
    )
    adaptive_interaction: FormPresentationPlan | None = Field(
        default=None, alias="adaptiveInteraction"
    )
    dismiss_interactions: bool = Field(default=False, alias="dismissInteractions")


class TenantInteractionConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool = True
    disabledInteractions: list[str] = Field(default_factory=list, max_length=100)


@dataclass(frozen=True)
class InteractionDefinition:
    interaction_id: str
    domain: str
    skills: tuple[str, ...]
    description: str
    build_plan: Callable[[dict[str, Any]], FormPresentationPlan]
    version: int = 1
    permission: str | None = None
    authenticated: bool = False
    feature: str | None = None
    evidence_tool: str | None = None
    ttl_seconds: int = 1800
    exclusive_group: str = "business_form"
    input_schema: type[BaseModel] | None = None
    open_target: str | None = None
    allowed_roles: tuple[str, ...] = ()
    cooldown_seconds: int = 0
    usage_check: Callable[[list[str]], bool] | None = None


class InteractionRegistry:
    def __init__(self, definitions: tuple[InteractionDefinition, ...] = ()) -> None:
        self._definitions: dict[str, InteractionDefinition] = {}
        for definition in definitions:
            self.register(definition)

    def register(self, definition: InteractionDefinition) -> None:
        if definition.interaction_id in self._definitions:
            raise ValueError("Duplicate interaction ID")
        self._definitions[definition.interaction_id] = definition

    def require(self, interaction_id: str) -> InteractionDefinition:
        try:
            return self._definitions[interaction_id]
        except KeyError as exc:
            raise ValueError("Unknown interaction ID") from exc

    def scoped(self, domain: str, skills: tuple[str, ...]) -> tuple[InteractionDefinition, ...]:
        return tuple(d for d in self._definitions.values()
                     if d.domain == domain and set(d.skills).intersection(skills))
