"""HTTP E2E contract with deterministic domain/business adapters (no external writes)."""
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock
from datetime import datetime, timezone

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import agent_api
from app.core.tenant_context import TrustedTenantContext, resolve_direct_agent_context
from app.generative_ui.invocation_context import current_presentation_invocation
from app.generative_ui.interactions.runtime import consume_domain_output
from app.generative_ui.service import GenerativeUiService


def test_http_chat_form_confirm_result_and_replay(monkeypatch):
    service = GenerativeUiService()
    monkeypatch.setattr(agent_api, "get_generative_ui_service", lambda: service)
    monkeypatch.setattr(service, "is_negotiated", lambda _: True)
    runner = SimpleNamespace(app_name="test", session_service=SimpleNamespace(get_session=AsyncMock(return_value=None)))
    monkeypatch.setattr(agent_api, "get_agent_runner", lambda: runner)
    ctx = TrustedTenantContext(tenant_id="tenant-a", user_id="user-a", source="java-verified",
        user_access_token="test", permissions=("LEAD_CREATE",), enabled_features=("marketing-enrollment",))
    inference = []
    async def run(**kwargs):
        inference.append(1)
        invocation = current_presentation_invocation()
        invocation.trusted_context = ctx
        invocation.user_messages = ["Tôi muốn đăng ký học thử"]
        invocation.interaction_scopes["ADMISSION_AGENT"] = ("trial-consultation",)
        raw = json.dumps({"answer": "Bạn hãy điền thông tin đăng ký.", "interactionProposals": [
            {"interactionId": "admission.trial_registration_form"}]})
        return consume_domain_output(raw, "ADMISSION_AGENT", invocation), "tenant-a:session"
    monkeypatch.setattr(agent_api, "_run_agent_once", run)
    writes = []
    async def lead(**kwargs):
        writes.append(kwargs)
        return {"status": "REGISTERED", "message": "Đã ghi nhận Lead"}
    monkeypatch.setattr("app.generative_ui.interactions.admission.register_lead", lead)
    app = FastAPI()
    app.include_router(agent_api.router)
    app.dependency_overrides[resolve_direct_agent_context] = lambda: ctx
    client = TestClient(app)
    response = client.post("/api/v1/agent/chat", json={"message": "Tôi muốn đăng ký học thử", "sessionId": "session"})
    assert response.status_code == 200, response.text
    surface = next(b for b in response.json()["content"] if b["type"] == "a2ui")["messages"][0]["createSurface"]
    form = next(c for c in surface["components"] if c["component"] == "form")
    def request(surface, component, value, event_id):
        return {"sessionId": "session", "eventId": event_id, "action": {
            "name": component["action"]["event"]["name"], "surfaceId": surface["surfaceId"],
            "sourceComponentId": component["id"], "timestamp": datetime.now(timezone.utc).isoformat(),
            "context": {"value": value}}}
    invalid = client.post("/api/v1/agent/actions", json=request(surface, form, {}, "invalid"))
    assert invalid.status_code == 422
    payload = {"fullName": "Test User", "phoneNumber": "0912345678", "birthDate": "2015-01-01"}
    confirm_response = client.post("/api/v1/agent/actions", json=request(surface, form, payload, "prepare"))
    assert confirm_response.status_code == 200, confirm_response.text
    confirmation = next(b for b in confirm_response.json()["content"] if b["type"] == "a2ui")["messages"][0]["createSurface"]
    component = next(c for c in confirmation["components"] if c["component"] == "confirmation")
    body = request(confirmation, component, True, "confirm")
    result = client.post("/api/v1/agent/actions", json=body)
    assert result.status_code == 200, result.text
    assert result.json()["content"][0]["text"] == "Đã ghi nhận Lead"
    replay = client.post("/api/v1/agent/actions", json=body)
    assert replay.json() == result.json()
    assert len(writes) == 1 and len(inference) == 1
    body["eventId"] = "double-click"
    assert client.post("/api/v1/agent/actions", json=body).json() == result.json()
    assert len(writes) == 1
    other = ctx.model_copy(update={"tenant_id": "tenant-b"})
    app.dependency_overrides[resolve_direct_agent_context] = lambda: other
    assert client.post("/api/v1/agent/actions", json=body).status_code == 422
