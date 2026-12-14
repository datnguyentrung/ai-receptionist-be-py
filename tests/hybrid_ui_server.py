"""Local E2E harness: real HTTP/UI execution, deterministic model and Lead adapters.

Never mount in the production application. No external business writes are made.
"""
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from app.api import agent_api
from app.core.tenant_context import TrustedTenantContext, resolve_direct_agent_context
from app.generative_ui.service import GenerativeUiService
from app.generative_ui.invocation_context import current_presentation_invocation
from app.generative_ui.interactions.runtime import consume_domain_output
from app.generative_ui.interactions import admission

app = FastAPI()
app.add_middleware(CORSMiddleware, allow_origins=["http://127.0.0.1:4179"], allow_methods=["*"], allow_headers=["*"])
ctx = TrustedTenantContext(tenant_id="test-tenant", user_id="test-user", source="java-verified",
    user_access_token="test", permissions=("LEAD_CREATE",), enabled_features=("marketing-enrollment",))
service = GenerativeUiService()
service.is_negotiated = lambda _: True
agent_api.get_generative_ui_service = lambda: service
runner = SimpleNamespace(app_name="test", session_service=SimpleNamespace(get_session=AsyncMock(return_value=None)))
agent_api.get_agent_runner = lambda: runner
stats = {"inference": 0, "writes": 0}


async def run(**kwargs):
    stats["inference"] += 1
    invocation = current_presentation_invocation()
    invocation.trusted_context = ctx
    invocation.interaction_scopes["ADMISSION_AGENT"] = ("trial-consultation",)
    text = kwargs["user_content"].parts[0].text
    invocation.user_messages = [text]
    output = {"answer": "Bạn hãy điền thông tin đăng ký.", "interactionProposals": [
        {"interactionId": "admission.trial_registration_form"}]}
    if "tư vấn" in text:
        output = {"answer": "Bạn muốn tập khi nào?", "adaptiveInteraction": {
            "component": "quick_replies", "options": [{"label": "Buổi tối", "value": "Buổi tối"}],
            "submitAction": {"actionRef": "conversation.respond", "label": "Chọn"}}}
    return consume_domain_output(json.dumps(output), "ADMISSION_AGENT", invocation), invocation.session_id


async def lead(**kwargs):
    stats["writes"] += 1
    return {"status": "REGISTERED", "message": "Đã ghi nhận Lead kiểm thử; chưa xác nhận lịch học thử."}


agent_api._run_agent_once = run
admission.register_lead = lead
app.include_router(agent_api.router)
app.dependency_overrides[resolve_direct_agent_context] = lambda: ctx


@app.get("/test/stats")
def get_stats():
    return stats


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="127.0.0.1", port=18765, log_level="warning")
