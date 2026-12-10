"""Read-only live-model evaluation against synthetic tool evidence, never real Lead writes.

Run from the repository root with the normal application Python environment.
Prints only interaction IDs, counters and timings; no API keys or user data.
"""
import argparse
import asyncio
import json
import time
from pathlib import Path

from google.adk.runners import Runner
from google.adk.sessions import InMemorySessionService
from google.genai import types

from app.agent.domains.admission.agent import create_admission_agent
from app.core.tenant_context import TrustedTenantContext, tenant_context_scope
from app.generative_ui.data_tools import capture_data_tool
from app.generative_ui.invocation_context import PresentationInvocationContext, presentation_invocation_scope
from app.generative_ui.interactions.runtime import consume_domain_output
from app.generative_ui.models import ClientCapabilities

CASES = [
    ("direct_registration", "Tôi muốn đăng ký học thử", "form"),
    ("policy_question", "Học thử có miễn phí không?", "no_form"),
    ("clarify_age", "Tôi muốn được gợi ý lớp phù hợp cho con, cần cung cấp thông tin gì?", "adaptive"),
    ("cancel", "Thôi, tôi không muốn đăng ký nữa", "dismiss"),
    ("registration_fee_question", "Đăng ký học thử có mất phí không?", "no_form"),
    ("policy_only", "Chỉ giải thích chính sách học thử, chưa mở biểu mẫu giúp tôi", "no_form"),
]


async def search_trial_policy(query: str) -> dict:
    """Synthetic trial policy for a test tenant; not production center information."""
    return {"source": "graphrag", "status": "SUCCESS", "facts": [{"text": "Tenant kiểm thử có một buổi học thử miễn phí và đang nhận đăng ký."}], "passages": []}


async def search_class_knowledge(query: str) -> dict:
    """Synthetic class evidence for evaluation; age and goal are needed for a recommendation."""
    return {"courses": [{"name": "Lớp thiếu nhi kiểm thử", "minimumAge": 6, "maximumAge": 12}]}


async def search_admission_knowledge(query: str) -> dict:
    """Synthetic admission evidence for evaluation."""
    return {"facts": [{"text": "Cần biết tuổi và mục tiêu để tư vấn lớp phù hợp."}]}


async def main(limit: int) -> None:
    ctx = TrustedTenantContext(tenant_id="synthetic-eval", user_id="test-user", source="java-verified",
        user_access_token="test-not-used", permissions=("LEAD_CREATE",), enabled_features=("marketing-enrollment",))
    for case_id, message, expected in CASES[:limit]:
        agent = create_admission_agent()
        agent.tools = [capture_data_tool(tool) for tool in (search_trial_policy, search_class_knowledge, search_admission_knowledge)]
        sessions = InMemorySessionService()
        await sessions.create_session(app_name="hybrid_eval", user_id=ctx.user_id, session_id=case_id)
        runner = Runner(agent=agent, app_name="hybrid_eval", session_service=sessions)
        invocation = PresentationInvocationContext(ctx.tenant_id, ctx.user_id, case_id, case_id, True, ClientCapabilities())
        invocation.user_messages = [message]
        started = time.perf_counter()
        input_tokens = output_tokens = llm_calls = 0
        raw = ""
        try:
            with tenant_context_scope(ctx):
                async with presentation_invocation_scope(invocation):
                    async with asyncio.timeout(60):
                        async for event in runner.run_async(user_id=ctx.user_id, session_id=case_id,
                            new_message=types.Content(role="user", parts=[types.Part(text=message)])):
                            usage = event.usage_metadata
                            if usage:
                                llm_calls += 1
                                input_tokens += usage.prompt_token_count or 0
                                output_tokens += usage.candidates_token_count or 0
                            if event.content:
                                text = "".join(p.text for p in event.content.parts or [] if p.text and not p.thought)
                                if text:
                                    raw = text
                    consume_domain_output(raw, "ADMISSION_AGENT", invocation)
                    result = invocation.interaction_outputs.get("ADMISSION_AGENT")
                    Path(".venv/hybrid-live-debug.json").write_text(json.dumps({
                        "case": case_id, "raw": raw, "scopes": invocation.interaction_scopes,
                    }, ensure_ascii=True), encoding="utf-8")
                    ids = [p.interaction_id for p in result.interaction_proposals] if result else []
                    adaptive = bool(result and result.adaptive_interaction)
                    passed = bool(result) and {
                        "form": "admission.trial_registration_form" in ids,
                        "no_form": "admission.trial_registration_form" not in ids,
                        "adaptive": adaptive,
                        "dismiss": bool(result and result.dismiss_interactions),
                    }[expected]
                    print(json.dumps({"case": case_id, "passed": passed, "interactionIds": ids,
                        "adaptive": adaptive, "llmCalls": llm_calls, "inputTokens": input_tokens,
                        "outputTokens": output_tokens, "latencyMs": round((time.perf_counter()-started)*1000)}, ensure_ascii=True), flush=True)
        except Exception as exc:
            print(json.dumps({"case": case_id, "passed": False, "errorType": type(exc).__name__}), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--limit", type=int, default=len(CASES))
    asyncio.run(main(parser.parse_args().limit))
