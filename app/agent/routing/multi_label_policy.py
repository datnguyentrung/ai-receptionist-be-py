"""Deterministic selection for complete, validated CLEF scores."""
from dataclasses import dataclass

from app.agent.routing.criteria_registry import AGENTS
from app.agent.routing.multi_label_schema import ClefScores, MultiRoutingResult
from app.core.tenant_context import TrustedTenantContext


@dataclass(frozen=True)
class Thresholds:
    meaningful: float = 0.5
    agent: float = 0.5
    clarification: float = 0.5
    uncertainty_lower: float = 0.4


def is_authorized(agent_id: str, context: TrustedTenantContext | None) -> bool:
    if not AGENTS[agent_id].admin_only:
        return True
    return bool(context and {role.strip().upper() for role in context.roles} & {"ADMIN", "SYSTEM_ADMIN", "OWNER"})


def select_routes(scores: ClefScores, context: TrustedTenantContext | None, thresholds: Thresholds = Thresholds()) -> tuple[MultiRoutingResult, bool, dict[str, str]]:
    selected = []
    rejected = {}
    uncertain = False
    for agent_id, score in scores.scores.items():
        criteria = AGENTS[agent_id]
        threshold = criteria.threshold if criteria.threshold is not None else thresholds.agent
        if score >= threshold:
            if is_authorized(agent_id, context):
                selected.append(agent_id)
            else:
                rejected[agent_id] = "unauthorized"
        elif thresholds.uncertainty_lower <= score < threshold:
            uncertain = True
    # A greeting does not need a second agent when business intent is present.
    if len(selected) > 1 and "CHATCHIT_AGENT" in selected:
        selected.remove("CHATCHIT_AGENT")
        rejected["CHATCHIT_AGENT"] = "business_intent_present"
    conflict = bool(selected and scores.clarification_score >= thresholds.clarification)
    fallback = bool((conflict or not selected) and scores.meaningful >= thresholds.meaningful)
    if not selected and scores.clarification_score >= thresholds.clarification:
        fallback = False
    mode = "MULTI" if len(selected) > 1 else "SINGLE" if selected else "CLARIFICATION" if scores.clarification_score >= thresholds.clarification else "NO_ROUTE"
    result = MultiRoutingResult(targets=selected, primary_target=max(selected, key=scores.scores.get) if selected else None, scores=scores.scores, task_scores=scores.task_scores, meaningful=scores.meaningful, clarification_score=scores.clarification_score, routing_mode=mode, routing_source="CLEF")
    return result, fallback, rejected
