import httpx
import pytest
from app.clients.java_lead_client import JavaLeadClient, JavaLeadError
from app.agent.tools import lead_registration_tools as tools
from app.core.tenant_context import TrustedTenantContext


@pytest.mark.anyio
async def test_write_uses_caller_and_service_credentials_and_minimal_receipt():
    requests = []
    def handler(request):
        requests.append(request)
        assert request.headers['Authorization'] == 'Bearer caller'
        assert request.headers['X-Tenant-Id'] == 'tenant'
        assert request.headers['X-Internal-Service-Token'] == 'service'
        return httpx.Response(200, json={'leadId': 'lead', 'intakeChannel': 'TBOT', 'status': 'REGISTERED', 'message': 'Java receipt', 'code': 'LEAD_REGISTERED', 'note': 'private'})
    async with httpx.AsyncClient(base_url='https://java.test', transport=httpx.MockTransport(handler), trust_env=False) as http:
        client = JavaLeadClient('https://java.test', 2, 'caller', 'tenant', 'service', http)
        assert await client.create({'fullName': 'A'}) == {'leadId': 'lead', 'intakeChannel': 'TBOT', 'status': 'REGISTERED', 'message': 'Java receipt', 'code': 'LEAD_REGISTERED'}
    assert len(requests) == 1
    assert requests[0].url.path == '/api/v1/leads/tbot'


@pytest.mark.anyio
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


@pytest.mark.anyio
async def test_confirmation_and_authenticated_context_are_required(monkeypatch):
    monkeypatch.setattr(tools, 'get_current_tenant_context', lambda: None)
    assert (await tools.register_lead('A', '0901234567', '2015-01-01'))['status'] == 'CONFIRMATION_REQUIRED'
    assert (await tools.register_lead('A', '0901234567', '2015-01-01', confirmed=True))['status'] == 'AUTHENTICATION_REQUIRED'


@pytest.mark.anyio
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
            return {'leadId': 'lead', 'intakeChannel': 'TBOT', 'status': 'REGISTERED', 'message': 'Java receipt', 'code': 'LEAD_REGISTERED'}
    monkeypatch.setattr(tools, 'JavaLeadClient', Client)
    result = await tools.register_lead(' A ', '0901234567', '2015-01-01', acquisition_source='FACEBOOK', referral_journey_token='signed', confirmed=True)
    assert result['status'] == 'REGISTERED'
    assert result['message'] == 'Java receipt'
    assert captured['acquisitionSource'] == 'FACEBOOK'
    assert captured['referralJourneyToken'] == 'signed'
    assert 'intakeChannel' not in captured and 'tbotConversationId' not in captured
    assert (await tools.register_lead('A', '0901234567', '2015-01-01', acquisition_source='TBOT', confirmed=True))['status'] == 'INVALID_INPUT'


@pytest.mark.anyio
@pytest.mark.parametrize('status,message', [(422, 'Ngày sinh không hợp lệ'), (403, 'Không thuộc trung tâm')])
async def test_java_business_error_is_preserved(status, message):
    transport = httpx.MockTransport(lambda request: httpx.Response(status, json={'message': message, 'code': 'BUSINESS_ERROR'}))
    async with httpx.AsyncClient(base_url='https://java.test', transport=transport) as http:
        client = JavaLeadClient('https://java.test', 2, 'caller', 'tenant', 'service', http)
        with pytest.raises(JavaLeadError) as exc:
            await client.create({})
        assert exc.value.message == message
        assert exc.value.code == 'BUSINESS_ERROR'


@pytest.mark.anyio
async def test_network_failure_has_no_success_receipt():
    def handler(request):
        raise httpx.ConnectError('private host', request=request)
    async with httpx.AsyncClient(base_url='https://java.test', transport=httpx.MockTransport(handler)) as http:
        with pytest.raises(JavaLeadError) as exc:
            await JavaLeadClient('https://java.test', 2, 'caller', 'tenant', 'service', http).create({})
        assert exc.value.status_code is None
        assert 'private host' not in exc.value.message


@pytest.fixture
def anyio_backend():
    return "asyncio"

@pytest.mark.anyio
async def test_google_identity_cannot_be_used_as_java_caller(monkeypatch):
    ctx = TrustedTenantContext(tenant_id='tenant', user_id='google-user', source='supabase', user_access_token='google-token')
    monkeypatch.setattr(tools, 'get_current_tenant_context', lambda: ctx)
    monkeypatch.setattr(tools, 'JavaLeadClient', lambda *a: pytest.fail('Must not send Google JWT to Java'))
    assert (await tools.register_lead('A', '0901234567', '2015-01-01', confirmed=True))['status'] == 'JAVA_LOGIN_REQUIRED'
