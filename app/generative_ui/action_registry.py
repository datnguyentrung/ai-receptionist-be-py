"""Allowlisted UI actions; render requests may reference only registered actions."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel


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


action_registry = ActionRegistry()


__all__ = ["ActionDefinition", "ActionRegistry", "action_registry"]
