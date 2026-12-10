import httpx
import pytest
from app.clients.java_lead_client import JavaLeadClient, JavaLeadError
from app.agent.tools import lead_registration_tools as tools
from app.core.tenant_context import TrustedTenantContext


@pytest.mark.asyncio
async def test_write_uses_caller_and_service_credentials_and_minimal_receipt():
    requests = []
    def handler(request):
        requests.append(request)
        assert request.headers['Authorization'] == 'Bearer caller'
        assert request.headers['X-Tenant-Id'] == 'tenant'
        assert request.headers['X-Internal-Service-Token'] == 'service'
        return httpx.Response(200, json={'leadId': 'lead', 'intakeChannel': 'TBOT', 'note': 'private'})
    async with httpx.AsyncClient(base_url='https://java.test', transport=httpx.MockTransport(handler), trust_env=False) as http:
        client = JavaLeadClient('https://java.test', 2, 'caller', 'tenant', 'service', http)
        assert await client.create({'fullName': 'A'}) == {'leadId': 'lead', 'intakeChannel': 'TBOT'}
    assert len(requests) == 1
    assert requests[0].url.path == '/api/v1/leads/tbot'


@pytest.mark.asyncio
async def test_authorization_failure_never_retries_with_service_account():
    requests = []
    def handler(request):
        requests.append(request)
        return httpx.Response(403)
    async with httpx.AsyncClient(base_url='https://java.test', transport=httpx.MockTransport(handler), trust_env=False) as http:
        client = JavaLeadClient('https://java.test', 2, 'caller', 'tenant', 'service', http)
        with pytest.raises(JavaLeadError) as exc:
            await client.create({})
        assert exc.value.status_code == 403
    assert len(requests) == 1


@pytest.mark.asyncio
async def test_confirmation_and_authenticated_context_are_required(monkeypatch):
    monkeypatch.setattr(tools, 'get_current_tenant_context', lambda: None)
    assert (await tools.register_lead('A', '0901234567', '2015-01-01'))['status'] == 'CONFIRMATION_REQUIRED'
    assert (await tools.register_lead('A', '0901234567', '2015-01-01', confirmed=True))['status'] == 'AUTHENTICATION_REQUIRED'


@pytest.mark.asyncio
async def test_tool_preserves_advertising_attribution_and_has_no_conversation_input(monkeypatch):
    captured = {}
    ctx = TrustedTenantContext(tenant_id='tenant', user_id='user', user_access_token='caller')
    monkeypatch.setattr(tools, 'get_current_tenant_context', lambda: ctx)
    monkeypatch.setattr(tools.settings, 'INTERNAL_GATEWAY_TOKEN', 'service')
    class Client:
        def __init__(self, *args):
            assert args[2:] == ('caller', 'tenant', 'service')
        async def __aenter__(self):
            return self
        async def __aexit__(self, *args):
            pass
        async def create(self, payload):
            captured.update(payload)
            return {'leadId': 'lead', 'intakeChannel': 'TBOT'}
    monkeypatch.setattr(tools, 'JavaLeadClient', Client)
    result = await tools.register_lead(' A ', '0901234567', '2015-01-01', acquisition_source='FACEBOOK', referral_journey_token='signed', confirmed=True)
    assert result['status'] == 'REGISTERED'
    assert captured['acquisitionSource'] == 'FACEBOOK'
    assert captured['referralJourneyToken'] == 'signed'
    assert 'intakeChannel' not in captured and 'tbotConversationId' not in captured
    assert (await tools.register_lead('A', '0901234567', '2015-01-01', acquisition_source='TBOT', confirmed=True))['status'] == 'INVALID_INPUT'
