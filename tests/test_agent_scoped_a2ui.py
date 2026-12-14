"""Focused smoke tests at prompt, compiler and HTTP action interfaces (no live LLM)."""
import asyncio
import json
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.generative_ui.compiler import compile_response, constrain_agent_response
from app.generative_ui.instruction import agent_a2ui_instruction
from app.generative_ui.service import GenerativeUiService
from app.core.tenant_context import TrustedTenantContext, resolve_direct_agent_context


def tagged(components):
    return '<a2ui-json>' + json.dumps({"components": components, "dataModel": {"form": {
        "fullName": "", "phoneNumber": "", "birthDate": ""}}}) + '</a2ui-json>'


def form_response():
    return tagged([
        {"id": "root", "component": "form", "children": ["name", "phone", "dob"],
         "submitLabel": "Xác nhận ghi danh", "action": {"event": {"name": "admission.register_lead", "context": {}}}},
        *[{"id": id_, "component": type_, "label": key, "required": True,
           "value": {"@path": "/form/" + key}} for id_, type_, key in [
               ("name", "text_input", "fullName"), ("phone", "phone_input", "phoneNumber"),
               ("dob", "date_picker", "birthDate")]],
    ])


def test_actual_prompt_is_agent_and_task_scoped():
    from app.agent.domains.admission.agent import create_admission_agent
    from app.agent.domains.tuition.agent import create_tuition_agent
    agent = create_admission_agent({"TASK_ADMISSION_RECOMMENDATION"})
    prompt = asyncio.run(agent.instruction(SimpleNamespace(state={"a2ui:enabled": True})))
    assert 'CONSULTATION_MODE' in prompt
    assert 'admission.register_lead' not in prompt.split('## Runtime scope')[1]
    assert '"form":{' not in prompt.split('## Runtime scope')[1]
    assert 'PAYMENT_POLICY_MODE' not in prompt
    tuition = create_tuition_agent()
    fee_prompt = asyncio.run(tuition.instruction(SimpleNamespace(state={"a2ui:enabled": True})))
    assert 'COMPARISON_MODE' in fee_prompt and 'FORM_MODE' not in fee_prompt
    text = asyncio.run(agent.instruction(SimpleNamespace(state={"a2ui:enabled": False})))
    assert '<a2ui-json>' not in text


def test_every_runtime_domain_prompt_loads():
    for name in ['ADMISSION_AGENT', 'TUITION_AGENT', 'TRAINING_AGENT', 'CENTER_INFO_AGENT', 'CHATCHIT_AGENT']:
        prompt = agent_a2ui_instruction(name, ('register_lead',) if name == 'ADMISSION_AGENT' else ())
        for heading in ['Adaptive Presentation Strategy', 'Shared CTA Policy', '<data_scope_and_rendering_policy>', '<domain_specific_rules>', '<adaptive_response_modes>']:
            assert heading in prompt
    ingestion_prompt = agent_a2ui_instruction('INGESTION_AGENT')
    assert '"components":{}' in ingestion_prompt


def test_shorthand_mixed_multiple_blocks_and_unique_identity():
    ui = tagged([{"id": "root", "component": "markdown", "content": "Details"}])
    blocks, failed = compile_response('Intro' + ui + 'Between' + ui + 'End')
    assert not failed
    assert [b['type'] for b in blocks] == ['markdown', 'a2ui', 'markdown', 'a2ui', 'markdown']
    assert blocks[1]['messages'][0]['createSurface']['surfaceId'] != blocks[3]['messages'][0]['createSurface']['surfaceId']


def test_invalid_and_incomplete_ui_preserve_safe_text_and_valid_siblings():
    good = tagged([{"id": "root", "component": "markdown", "content": "Good"}])
    blocks, failed = compile_response('Before<a2ui-json>{bad}</a2ui-json>After' + good + '<a2ui-json>{')
    assert failed and [b['type'] for b in blocks] == ['markdown', 'markdown', 'a2ui']
    assert '{bad}' not in json.dumps(blocks)


def test_unknown_action_missing_binding_and_out_of_scope_form_rejected():
    raw = form_response()
    blocks, failed = compile_response(raw)
    assert not failed
    agent = SimpleNamespace(name='TUITION_AGENT', tools=[])
    safe = constrain_agent_response(raw, agent)
    assert '<a2ui-json>' not in safe
    assert compile_response(raw.replace('admission.register_lead', 'unsafe.write'))[1]
    assert compile_response(raw.replace('/form/fullName', '/missing/fullName'))[1]
    assert compile_response(raw.replace('"required": true', '"required": false'))[1]
    payload = json.loads(raw.split("<a2ui-json>")[1].split("</a2ui-json>")[0])
    payload["components"][0]["children"].append("unexpected")
    payload["components"].append({"id": "unexpected", "component": "text_input", "label": "Unsupported field",
        "value": {"@path": "/form/unsupported"}})
    payload["dataModel"]["form"]["unsupported"] = ""
    assert compile_response('<a2ui-json>' + json.dumps(payload) + '</a2ui-json>')[1]


def test_text_only_negotiation_never_exposes_protocol():
    blocks, _ = GenerativeUiService().compile_and_remember('Intro' + form_response(), enabled=False,
        tenant_id='t', user_id='u', session_id='t:s')
    assert blocks == [{"type": "markdown", "text": "Intro"}]


@pytest.fixture
def http_fixture(monkeypatch):
    import importlib.util
    import sys
    from pathlib import Path
    spec = importlib.util.spec_from_file_location("a2ui_smoke_agent_api", Path(__file__).resolve().parents[1] / "app/api/agent_api.py")
    agent_api = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = agent_api
    spec.loader.exec_module(agent_api)
    service = GenerativeUiService()
    monkeypatch.setattr(agent_api, 'get_generative_ui_service', lambda: service)
    calls = []
    async def create(self, payload):
        calls.append(payload)
        return {"leadId": "test-lead", "intakeChannel": "TBOT", "status": "REGISTERED", "message": "Java confirmed", "code": "LEAD_REGISTERED"}
    monkeypatch.setattr('app.clients.java_lead_client.JavaLeadClient.create', create)
    monkeypatch.setattr('app.agent.tools.lead_registration_tools.settings.INTERNAL_GATEWAY_TOKEN', 'test-internal')
    async def no_llm(**kwargs):
        raise AssertionError('Business action must not call the LLM')
    monkeypatch.setattr(agent_api, '_run_agent_once', no_llm)
    tenant = TrustedTenantContext(tenant_id='tenant-a', user_id='user-a', user_access_token='test-caller')
    app = FastAPI()
    app.include_router(agent_api.router)
    app.dependency_overrides[resolve_direct_agent_context] = lambda: tenant
    client = TestClient(app)
    blocks, failed = service.compile_and_remember(form_response(), enabled=True,
        tenant_id='tenant-a', user_id='user-a', session_id='tenant-a:session')
    assert not failed
    surface = blocks[0]['messages'][0]['createSurface']['surfaceId']
    body = {"sessionId": "session", "eventId": "event-1", "capabilities": {
        "supportsA2ui": True, "supportedProtocolVersions": ["1.0"], "supportedCatalogIds": [service.catalog_id]},
        "action": {"name": "admission.register_lead", "surfaceId": surface, "sourceComponentId": "root",
        "timestamp": datetime.now(UTC).isoformat(), "context": {"eventType": "submit", "value": {
        "fullName": "Test User", "phoneNumber": "0912345678", "birthDate": "2015-01-01"}}}}
    return client, body, calls, app, service


def test_http_form_submit_direct_business_result_and_duplicate_click(http_fixture):
    client, body, calls, _, _ = http_fixture
    first = client.post('/api/v1/agent/actions', json=body)
    assert first.status_code == 200, first.text
    assert first.json()['content'] == []
    assert first.json()['actionResult'] == {'kind': 'BUSINESS_ACTION', 'status': 'REGISTERED', 'message': 'Java confirmed', 'code': 'LEAD_REGISTERED', 'completed': True}
    body['eventId'] = 'double-click-new-id'
    second = client.post('/api/v1/agent/actions', json=body)
    assert second.json()['actionResult'] == first.json()['actionResult']
    # Stateless action retries reach Java; identity locking/deduplication belongs there.
    assert len(calls) == 2 and calls[0]['fullName'] == 'Test User'


def test_http_invalid_dto_and_wrong_action_rejected(http_fixture):
    client, body, calls, _, _ = http_fixture
    body['action']['context']['value']['birthDate'] = 'invalid-date'
    response = client.post('/api/v1/agent/actions', json=body)
    assert response.status_code == 422 and 'birthDate' in response.json()['detail']['fieldErrors']
    body['action']['name'] = 'unsafe.write'
    assert client.post('/api/v1/agent/actions', json=body).status_code == 422
    assert not calls


def test_http_stateless_form_does_not_require_previous_surface_owner(http_fixture):
    client, body, calls, _, service = http_fixture
    body['action']['surfaceId'] = 'not-in-ram'
    response = client.post('/api/v1/agent/actions', json=body)
    assert response.status_code == 200
    assert response.json()['actionResult']['completed'] is True
    assert len(calls) == 1


def test_http_anonymous_write_rejected(http_fixture):
    client, body, calls, app, _ = http_fixture
    app.dependency_overrides[resolve_direct_agent_context] = lambda: TrustedTenantContext(tenant_id='tenant-a', user_id='user-a')
    assert client.post('/api/v1/agent/actions', json=body).status_code == 401
    assert not calls


def test_registration_requires_authentication_without_crm_permission():
    from app.generative_ui.action_registry import action_registry
    action = action_registry.require(["admission.register_lead"])[0]
    assert action.auth_policy == "authenticated"
    from app.agent.routing.multi_label_policy import is_authorized
    assert is_authorized("ADMISSION_AGENT", TrustedTenantContext(tenant_id="t", user_id="google-user"))


def test_http_java_permission_denial_is_not_success(http_fixture, monkeypatch):
    from app.clients.java_lead_client import JavaLeadError
    client, body, calls, _, _ = http_fixture
    async def denied(self, payload):
        raise JavaLeadError(403)
    monkeypatch.setattr('app.clients.java_lead_client.JavaLeadClient.create', denied)
    assert client.post('/api/v1/agent/actions', json=body).status_code == 403
    assert not calls


def test_carried_intent_uses_stored_value_not_client_replacement():
    service = GenerativeUiService()
    ui = tagged([{"id": "root", "component": "quick_replies", "options": [{"label": "Xem lịch", "value": "Xem lịch lớp class-1"}],
        "action": {"event": {"name": "conversation.continue", "context": {"intent": "Xem lịch", "entityId": "class-1"}}}}])
    blocks, failed = service.compile_and_remember(ui, enabled=True, tenant_id='t', user_id='u', session_id='t:s')
    assert not failed
    from app.generative_ui.models import RendererAction
    action = RendererAction(name='conversation.continue', surfaceId=blocks[0]['messages'][0]['createSurface']['surfaceId'],
        sourceComponentId='root', timestamp=datetime.now(UTC), context={"intent": "tampered", "value": "Xem lịch lớp class-1"})
    _, _, message = service.authorize_action(tenant_id='t', user_id='u', session_id='t:s', event_id='e', action=action)
    assert 'class-1' in message and 'tampered' not in message
    action.context['value'] = 'unknown'
    with pytest.raises(ValueError):
        service.authorize_action(tenant_id='t', user_id='u', session_id='t:s', event_id='e', action=action)


def test_sse_streams_complete_validated_blocks_before_atomic_final(http_fixture, monkeypatch):
    import sys
    from google.adk.sessions import InMemorySessionService
    from google.adk.events import Event
    from google.genai import types
    client, body, _, _, _ = http_fixture
    api = sys.modules["a2ui_smoke_agent_api"]
    class Runner:
        app_name = "smoke"
        session_service = InMemorySessionService()
        async def run_async(self, **kwargs):
            yield Event(author="ADMISSION_AGENT", content=types.Content(role="model", parts=[
                types.Part(text='Intro' + form_response() + 'End')]))
    monkeypatch.setattr(api, 'get_agent_runner', lambda: Runner())
    response = client.post('/api/v1/agent/chat/stream', json={
        'message': 'ghi danh', 'session_id': 'session', 'stream_tokens': True,
        'capabilities': body['capabilities']})
    assert response.status_code == 200
    frames = []
    for chunk in response.text.strip().split('\n\n'):
        lines = chunk.splitlines()
        name = next(line[7:] for line in lines if line.startswith('event: '))
        payload = json.loads(next(line[6:] for line in lines if line.startswith('data: ')))
        frames.append((name, payload))
    blocks = [payload for name, payload in frames if name == 'content_block']
    assert [block['block']['type'] for block in blocks] == ['markdown', 'a2ui', 'markdown']
    final = next(payload for name, payload in frames if name == 'final')
    assert all(block['messageId'] == final['messageId'] for block in blocks)
    assert [block['block'] for block in blocks] == final['contentBlocks']
    assert '<a2ui-json>' not in final['content']


def test_http_java_connection_failure_is_service_error(http_fixture, monkeypatch):
    from app.clients.java_lead_client import JavaLeadError
    client, body, _, _, _ = http_fixture
    async def disconnected(self, payload):
        raise JavaLeadError()
    monkeypatch.setattr('app.clients.java_lead_client.JavaLeadClient.create', disconnected)
    response = client.post('/api/v1/agent/actions', json=body)
    assert response.status_code == 503
    assert 'actionResult' not in response.json()
