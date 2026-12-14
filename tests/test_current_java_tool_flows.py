"""Current Java DTO fixtures through the real HTTP adapter and public Tool entry points."""
from datetime import date
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

from app.agent.tools import admission_tools as admission, center_info_tools as center, training_tools as training, tuition_tools as tuition
from app.agent.tools import java_catalog_tools as shared
from app.agent.tools.catalog_contracts import advisory_plan_catalog, JAVA_TOOL_CONTRACTS, public_staff_projection
from app.agent.tools.java_catalog_tools import FunctionCatalogReader
from app.core.tenant_context import TrustedTenantContext, tenant_context_scope
from app.schemas.knowledge.discount import DiscountRuleFormRequest
from app.agent.tools.schedule_query import schedule_date_window

PLAN_ID = "11111111-1111-4111-8111-111111111111"
PLAN = {"trainingPlanId": PLAN_ID, "course": {"courseId": "course-1", "name": "Thiếu nhi", "level": "BASIC"},
        "level": "BASIC", "durationMonths": 3, "includedSessionCount": 36, "basePrice": 1000000,
        "finalPrice": 900000, "requiredSessionsPerWeek": 1, "standardSessionsPerWeek": 2, "status": "ACTIVE"}
COURSE = {"courseId": "course-1", "name": "Thiếu nhi", "level": "BASIC", "capacity": 20, "status": "ACTIVE"}
SLOT = {"scheduleId": "slot-1", "branch": {"branchId": 1, "name": "Văn Quán"}, "weekday": "MONDAY", "startTime": "18:00:00", "endTime": "19:00:00", "status": "ACTIVE"}
ASSIGNMENT = {"courseStaffAssignmentId": "assignment-1", "assignmentType": "PRIMARY", "assignmentStatus": "ACTIVE",
              "staffPerson": {"personId": "coach-1", "fullName": "HLV A", "currentBelt": "BLACK", "birthDate": "1990-01-01", "faceImagePath": "private"},
              "courseSchedule": {"courseScheduleId": "schedule-1"}, "startDate": "2026-01-01"}


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
def boundary(monkeypatch):
    requests = []
    async_client = httpx.AsyncClient
    def handler(req):
        requests.append(req)
        path = req.url.path
        assert "requirements" not in path and "access-rules" not in path
        assert req.headers["X-Tenant-Id"] == "tenant-a"
        if path in ("/api/v1/class-sessions/calendar", "/api/v1/course-staff-assignments"):
            assert req.headers["Authorization"] == "Bearer caller"
            assert "X-Internal-Service-Token" not in req.headers
        else:
            assert req.headers["X-Internal-Service-Token"] == "internal"
            assert "Authorization" not in req.headers
        if path == "/api/v1/training-plans":
            assert req.url.params["status"] == "ACTIVE"
            rows = [dict(PLAN), {**PLAN, "trainingPlanId": "inactive", "status": "INACTIVE"}]
        elif path == "/api/v1/courses":
            rows = [{k: v for k, v in COURSE.items() if k != "level"}]
        elif path == "/api/v1/courses/course-1":
            return httpx.Response(200, json=COURSE)
        elif path == "/api/v1/course-schedules":
            rows = [{"courseScheduleId": "schedule-1", "course": COURSE, "classSchedule": SLOT, "status": "ACTIVE", "sessionType": "STANDARD"}]
        elif path == "/api/v1/class-schedules":
            rows = [SLOT]
        elif path == "/api/v1/class-sessions/calendar":
            return httpx.Response(200, json=[{"classSessionId": "s1", "courseId": "course-1", "courseName": "Thiếu nhi", "sessionDate": "2026-12-14", "startTime": "18:00:00", "endTime": "19:00:00", "status": "SCHEDULED"}])
        elif path == "/api/v1/course-staff-assignments":
            rows = [ASSIGNMENT]
        elif path == "/api/v1/training-plan-addons":
            rows = [{"trainingPlanAddonId": "addon-1", "trainingPlanId": PLAN_ID, "name": "Thêm 1 buổi", "extraSessionsPerWeek": 1, "price": 100000, "status": "ACTIVE"}]
        else:
            raise AssertionError(f"Unexpected Java endpoint {path}")
        return httpx.Response(200, json={"content": rows, "totalPages": 1})
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: async_client(transport=httpx.MockTransport(handler), trust_env=False, **kwargs))
    monkeypatch.setattr(shared.settings, "INTERNAL_GATEWAY_TOKEN", "internal")
    monkeypatch.setattr(shared.settings, "JAVA_AGENT_API_TOKEN", "wrong-tenant-deployment-jwt")
    async def graph(query, scope):
        return {"source": "graphrag", "scopeKey": scope, "facts": [], "passages": [{"text": "Chính sách có nguồn"}]}
    for module in (admission, center, training, tuition):
        monkeypatch.setattr(module, "retrieve_scope_knowledge", graph)
    monkeypatch.setattr(tuition, "published_discount_rules", AsyncMock(return_value=[]))
    with tenant_context_scope(TrustedTenantContext(tenant_id="tenant-a", user_id="user-a", user_access_token="caller")):
        yield requests


@pytest.mark.anyio
@pytest.mark.parametrize("tool,args,key", [
    (admission.recommend_class, {"age": 6}, "registrationCatalog"),
    (admission.search_registration_process, {"query": "đăng ký"}, "registrationCatalog"),
    (training.search_training_curriculum, {"query": "giáo trình"}, "registrationCatalog"),
])
async def test_three_advisory_tools_use_allowed_plan_projection(boundary, tool, args, key):
    result = await tool(**args)
    assert result["resources"][key][0]["trainingPlanId"] == PLAN_ID
    assert len(result["resources"][key]) == 1
    assert [r.url.path for r in boundary] == ["/api/v1/training-plans"]


@pytest.mark.anyio
async def test_weekly_schedule_does_not_depend_on_caller_calendar(boundary):
    with tenant_context_scope(TrustedTenantContext(tenant_id="tenant-a", user_id="guest")):
        result = await training.search_class_schedule("thứ hai buổi tối")
    assert result["resources"]["schedules"][0]["weekday"] == "MONDAY"
    assert all("calendar" not in r.url.path for r in boundary)


@pytest.mark.anyio
async def test_calendar_maps_weekday_and_keeps_requested_date(boundary):
    result = await training.search_class_schedule("lịch ngày 14/12/2026 thứ hai")
    assert result["resources"]["schedules"][0]["sessionDate"] == "2026-12-14"
    assert boundary[0].url.params["fromDate"] == "2026-12-14"
    assert boundary[0].url.params["toDate"] == "2026-12-14"
    assert len(boundary) == 1


@pytest.mark.anyio
async def test_guest_dated_schedule_requires_java_identity_no_weekly_substitution(boundary):
    with tenant_context_scope(TrustedTenantContext(tenant_id="tenant-a", user_id="guest")):
        result = await training.search_class_schedule("hôm nay")
    assert result["resources"]["sourceStatus"] == "AUTHENTICATION_REQUIRED"
    assert result["resources"]["schedules"] == []
    assert boundary == []


@pytest.mark.anyio
async def test_class_details_survive_missing_staff_access(boundary):
    with tenant_context_scope(TrustedTenantContext(tenant_id="tenant-a", user_id="guest")):
        result = await training.search_class_details("Thiếu nhi")
    assert result["resources"]["courses"][0]["level"] == "BASIC"
    assert result["resources"]["staffSourceStatus"] == "AUTHENTICATION_REQUIRED"
    assert all("staff-assignments" not in req.url.path for req in boundary)


@pytest.mark.anyio
async def test_coach_returns_only_active_scoped_public_fields(boundary):
    result = await center.search_coach_information("HLV A")
    person = result["resources"]["persons"][0]
    assert person["fullName"] == "HLV A"
    assert "birthDate" not in str(result) and "faceImagePath" not in str(result)
    assert [r.url.path for r in boundary] == ["/api/v1/course-staff-assignments"]


@pytest.mark.anyio
async def test_guest_coach_uses_knowledge_not_entire_person_directory(boundary):
    with tenant_context_scope(TrustedTenantContext(tenant_id="tenant-a", user_id="guest")):
        result = await center.search_coach_information("huấn luyện viên")
    assert result["resources"]["staffSourceStatus"] == "AUTHENTICATION_REQUIRED"
    assert result["resources"]["graphKnowledge"]["passages"]
    assert boundary == []


@pytest.mark.anyio
async def test_equipment_is_not_a_session_addon(boundary):
    result = await tuition.search_additional_fees("giá võ phục")
    assert result["resources"]["trainingPlanAddons"] == []
    assert result["resources"]["graphKnowledge"]
    assert boundary == []
    result = await tuition.search_additional_fees("bổ sung buổi tập")
    assert result["resources"]["trainingPlanAddons"][0]["extraSessionsPerWeek"] == 1


@pytest.mark.anyio
async def test_whole_plan_price_is_not_multiplied_by_duration(boundary):
    result = await tuition.calculate_tuition("Thiếu nhi", months=3, student_count=2)
    assert result["resources"]["calculation"]["subtotal"] == 1800000
    assert result["resources"]["priceBasis"] == "PLAN"


@pytest.mark.anyio
async def test_no_matching_plan_never_selects_first_or_reads_discount_store(boundary, monkeypatch):
    reader = AsyncMock(side_effect=AssertionError("No discount read before plan selection"))
    monkeypatch.setattr(tuition, "published_discount_rules", reader)
    result = await tuition.calculate_tuition("Không tồn tại", months=3)
    assert result["resources"]["status"] == "PLAN_SELECTION_REQUIRED"
    reader.assert_not_called()


@pytest.mark.anyio
async def test_published_discount_is_applied_to_whole_plan(boundary, monkeypatch):
    rule = DiscountRuleFormRequest(tenant_id="tenant-a", rule_code="SALE", name="Sale", discount_type="PERCENTAGE", discount_value=10, promo_code="SALE", applicable_plan_ids=[PLAN_ID], min_months=3)
    reader = AsyncMock(return_value=[rule])
    monkeypatch.setattr(tuition, "published_discount_rules", reader)
    result = await tuition.calculate_tuition("Thiếu nhi", months=3, discount_code="SALE")
    assert result["resources"]["calculation"]["final_total"] == 810000
    reader.assert_awaited_once_with("tenant-a")


@pytest.mark.anyio
async def test_unknown_discount_and_branch_only_rule_do_not_claim_discount(boundary, monkeypatch):
    result = await tuition.calculate_tuition("Thiếu nhi", discount_code="UNKNOWN")
    assert result["resources"]["status"] == "DISCOUNT_NOT_VERIFIED"
    rule = DiscountRuleFormRequest(tenant_id="tenant-a", rule_code="B", name="Branch", discount_type="PERCENTAGE", discount_value=10, promo_code="B", branch_ids=[1])
    monkeypatch.setattr(tuition, "published_discount_rules", AsyncMock(return_value=[rule]))
    result = await tuition.calculate_tuition("Thiếu nhi", discount_code="B")
    assert result["resources"]["status"] == "DISCOUNT_NOT_APPLICABLE"


@pytest.mark.anyio
async def test_invalid_date_does_not_hit_java(boundary):
    result = await training.search_class_schedule("lịch ngày 31/02/2026")
    assert result["resources"]["status"] == "INVALID_DATE"
    assert boundary == []


@pytest.mark.parametrize("query,start,end", [("hôm qua", "2026-12-13", "2026-12-13"), ("tuần tới", "2026-12-21", "2026-12-27"), ("tháng này", "2026-12-01", "2026-12-31"), ("14/12 đến 16/12", "2026-12-14", "2026-12-16")])
def test_date_windows(query, start, end):
    assert schedule_date_window(query, today=date(2026, 12, 14)) == {"fromDate": start, "toDate": end}


def test_registry_contract_names_are_existing_public_callables():
    modules = (admission, training, center, tuition)
    names = {name for module in modules for name in module.__all__} | {"register_lead"}
    assert set(JAVA_TOOL_CONTRACTS) <= names
    assert not any("requirements" in path or "access-rules" in path for c in JAVA_TOOL_CONTRACTS.values() for path in c["apis"])
    assert public_staff_projection([{**ASSIGNMENT, "assignmentStatus": "CANCELLED"}]) == []

@pytest.mark.anyio
@pytest.mark.parametrize('status', [401, 403])
async def test_catalog_auth_failures_do_not_retry_with_other_identity(status):
    from app.clients.java_catalog_client import JavaCatalogClient, JavaCatalogError
    seen = []
    def handler(request):
        seen.append(request)
        return httpx.Response(status)
    async with httpx.AsyncClient(base_url='https://java.test', transport=httpx.MockTransport(handler)) as http:
        with pytest.raises(JavaCatalogError) as exc:
            await JavaCatalogClient('https://java.test', 2, client=http).get('/api/v1/class-sessions/calendar')
    assert exc.value.status_code == status
    assert len(seen) == 1


@pytest.mark.anyio
@pytest.mark.parametrize('payload', [{}, {'content': [1]}, {'content': [], 'totalPages': 1001}])
async def test_catalog_rejects_invalid_page_contract(payload):
    from app.clients.java_catalog_client import JavaCatalogClient, JavaCatalogError
    async with httpx.AsyncClient(base_url='https://java.test', transport=httpx.MockTransport(lambda r: httpx.Response(200, json=payload))) as http:
        with pytest.raises(JavaCatalogError):
            await JavaCatalogClient('https://java.test', 2, client=http).get_page('/api/v1/training-plans')

@pytest.mark.anyio
@pytest.mark.parametrize('payload', [
    {'resources': {'schedules': [], 'sourceStatus': 'FORBIDDEN'}},
    {'status': 'JAVA_LOGIN_REQUIRED', 'message': 'Đăng nhập Java'},
    {'status': 'REGISTERED', 'leadId': 'lead'},
])
async def test_a2ui_adapter_preserves_command_and_authorization_status(monkeypatch, payload):
    from google.adk.tools import FunctionTool
    from app.generative_ui import data_tools
    async def business_tool():
        return payload
    monkeypatch.setattr(FunctionTool, 'run_async', AsyncMock(return_value=payload))
    monkeypatch.setattr(data_tools, 'current_presentation_invocation', lambda: pytest.fail('Status must bypass tabular capture'))
    result = await data_tools.capture_data_tool(business_tool).run_async(args={}, tool_context=SimpleNamespace())
    assert result == payload
