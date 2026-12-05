"""Multi-label CLEF inference, kept separate from routing policy."""
import requests

from app.agent.routing.clef_router import CLEF_URL
from app.agent.routing.criteria_registry import (
    AGENTS,
    CLARIFICATION,
    COMMON,
    TASK_CRITERIA,
)
from app.agent.routing.multi_label_schema import ClefScores
from app.core.config import settings
from app.core.latency import measure_step
from app.core.observability import observe_span, set_span_output
from app.schemas.agent_schema import NoulClefResponse, RoutingAgentResponse


def infer_scores(message: str, history: list[dict]) -> ClefScores:
    if not settings.CLOUDFLARE_ACCOUNT_ID or not settings.CLOUDFLARE_AUTH_TOKEN:
        raise RuntimeError("Cloudflare credentials unavailable")
    questions = {
        "meaningful": {"type": "noul", "instructions": "Dựa trên tin nhắn và lịch sử, có xác định được ý định hợp lệ không?"},
        **{name: {"type": "noul", "instructions": COMMON + criteria.instructions} for name, criteria in AGENTS.items()},
        **{name: {"type": "noul", "instructions": desc} for name, desc in TASK_CRITERIA.items()},
        "ASK_CLARIFICATION": {"type": "noul", "instructions": CLARIFICATION},
    }
    payload = {"model": "clef", "state": {"system_context": "Trợ lý học viện Taekwondo", "conversation_history": history[-8:], "current_user_message": message}, "questions": questions}
    with observe_span("clef.routing", as_type="chain", attributes={"http_request_count": 1}) as span:
        with measure_step("routing.clef.http") as timing:
            response = requests.post(CLEF_URL.format(account_id=settings.CLOUDFLARE_ACCOUNT_ID), headers={"Authorization": f"Bearer {settings.CLOUDFLARE_AUTH_TOKEN}"}, json=payload, timeout=(2, 6))
            timing["statusCode"] = response.status_code
        response.raise_for_status()
        raw = response.json()
        # Validate before Pydantic can coerce strings, booleans or an omitted type.
        raw_answers = raw.get("result", {}).get("answers", {}) if isinstance(raw, dict) else {}
        if not isinstance(raw_answers, dict):
            raise ValueError("Invalid CLEF answers")
        required_keys = {"meaningful", *AGENTS.keys(), "ASK_CLARIFICATION"}
        for key in required_keys:
            answer = raw_answers.get(key)
            if (not isinstance(answer, dict) or answer.get("type") != "noul"
                    or isinstance(answer.get("noul"), bool)
                    or not isinstance(answer.get("noul"), (int, float))):
                raise ValueError(f"Missing or invalid CLEF answer: {key}")
        parsed = RoutingAgentResponse.model_validate(raw)
        if not parsed.success:
            raise ValueError("Cloudflare API returned failure")
        answers = parsed.result.answers
        if not all(isinstance(answers.get(key), NoulClefResponse) for key in required_keys):
            raise ValueError("Missing or invalid CLEF answer")
        values = {key: answers[key].noul for key in required_keys}
        task_scores = {
            key: answers[key].noul
            for key in TASK_CRITERIA
            if isinstance(answers.get(key), NoulClefResponse)
        }
        result = ClefScores(
            scores={key: values[key] for key in AGENTS},
            meaningful=values["meaningful"],
            clarification_score=values["ASK_CLARIFICATION"],
            task_scores=task_scores,
        )
        set_span_output(span, result.model_dump(), http_status=response.status_code)
        return result
