"""Strict multi-label inference and routing contracts."""
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.agent.routing.criteria_registry import AGENTS


class ClefScores(BaseModel):
    model_config = ConfigDict(extra="forbid")
    scores: dict[str, float]
    meaningful: float = Field(ge=0, le=1, allow_inf_nan=False, strict=True)
    clarification_score: float = Field(ge=0, le=1, allow_inf_nan=False, strict=True)
    task_scores: dict[str, float] = Field(default_factory=dict)

    @field_validator("scores", mode="before")
    @classmethod
    def valid_scores(cls, scores):
        import math
        if not isinstance(scores, dict) or set(scores) != set(AGENTS):
            raise ValueError("All registered agent scores are required")
        if any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or not 0 <= v <= 1 for v in scores.values()):
            raise ValueError("Invalid agent score")
        return scores


class MultiRoutingResult(BaseModel):
    targets: list[str] = Field(default_factory=list)
    primary_target: str | None = None
    scores: dict[str, float] | None = None
    task_scores: dict[str, float] = Field(default_factory=dict)
    meaningful: float | None = None
    clarification_score: float | None = None
    routing_mode: Literal["SINGLE", "MULTI", "CLARIFICATION", "NO_ROUTE"]
    routing_source: Literal["CLEF", "LLM_FALLBACK"]
    fallback_reason: str | None = None

    @model_validator(mode="after")
    def valid_targets(self):
        if len(set(self.targets)) != len(self.targets) or not set(self.targets) <= set(AGENTS):
            raise ValueError("Invalid or duplicate routing targets")
        if self.primary_target is not None and self.primary_target not in self.targets:
            raise ValueError("Primary target must be selected")
        expected = "MULTI" if len(self.targets) > 1 else "SINGLE" if self.targets else None
        if expected and self.routing_mode != expected or not expected and self.routing_mode not in {"CLARIFICATION", "NO_ROUTE"}:
            raise ValueError("Routing mode does not match targets")
        if self.scores is not None:
            ClefScores(scores=self.scores, meaningful=self.meaningful, clarification_score=self.clarification_score)
        return self


class FallbackSelection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    targets: list[str]
    needs_clarification: bool
    reason: str

    @field_validator("targets")
    @classmethod
    def valid_targets(cls, targets):
        if len(set(targets)) != len(targets) or not set(targets) <= set(AGENTS):
            raise ValueError("Invalid or duplicate targets")
        return targets
