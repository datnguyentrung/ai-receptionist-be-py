"""Contract tests for Java-backed ADK FunctionTools."""

import asyncio

from app.agent.tools import admission_tools, center_info_tools, training_tools, tuition_tools


def test_tuition_packages_loads_list_then_details(monkeypatch):
    async def list_res(path):
        return [{"trainingPlanId": "plan-1", "name": "Thiếu nhi"}]

    async def get_res(path):
        return {"id": "plan-1", "name": "Thiếu nhi", "price": 500000}

    monkeypatch.setattr(tuition_tools, "list_resource", list_res)
    monkeypatch.setattr(tuition_tools, "get_resource", get_res)

    result = asyncio.run(tuition_tools.search_tuition_packages("thiếu nhi"))

    assert result["source"] == "java-api"
    assert result["resources"]["trainingPlans"] == [{"id": "plan-1", "name": "Thiếu nhi", "price": 500000}]


def test_training_schedule_combines_all_schedule_sources(monkeypatch):
    async def list_resource(path, params=None):
        assert path in {"/class-schedules", "/course-schedules", "/class-sessions/calendar"}
        if path == "/course-schedules":
            return [{
                "courseScheduleId": "cs-1",
                "course": {"courseId": "c-1", "name": "Lớp Thiếu nhi"},
                "classSchedule": {
                    "weekday": "MONDAY",
                    "startTime": "18:00:00",
                    "endTime": "19:30:00",
                    "branch": {"name": "Cơ sở Văn Quán"},
                },
                "status": "ACTIVE",
            }]
        return [{"name": path, "startTime": "18:00:00"}]

    monkeypatch.setattr(training_tools, "list_resource", list_resource)

    result = asyncio.run(training_tools.search_class_schedule("tối"))

    assert set(result["resources"]) == {"schedules", "sourceStatus"}
    assert result["resources"]["schedules"][0]["courseName"] == "Lớp Thiếu nhi"
    assert result["resources"]["schedules"][0]["branchName"] == "Cơ sở Văn Quán"
    assert result["resources"]["schedules"][0]["scheduleKind"] == "WEEKLY_COURSE_SCHEDULE"


def test_admission_recommendation_uses_current_plan_api(monkeypatch):
    requested = []
    async def plans(path, params=None):
        requested.append((path, params))
        return [{"trainingPlanId": "p1", "course": {"courseId": "c1", "name": "Thiếu nhi"}, "status": "ACTIVE", "durationMonths": 3,
                 "includedSessionCount": 30, "basePrice": 500000, "finalPrice": 500000, "requiredSessionsPerWeek": 0, "standardSessionsPerWeek": 2}]
    async def graph(query, scope):
        return {"passages": [], "facts": []}
    monkeypatch.setattr(admission_tools, "list_resource", plans)
    monkeypatch.setattr(admission_tools, "retrieve_scope_knowledge", graph)
    result = asyncio.run(admission_tools.recommend_class(age=8))
    assert result["resources"]["studentAge"] == 8
    assert result["resources"]["registrationCatalog"][0]["course"]["courseId"] == "c1"
    assert requested == [("/training-plans", {"status": "ACTIVE"})]


def test_registration_and_curriculum_use_advisory_projection(monkeypatch):
    async def plans(path, params=None):
        assert path == "/training-plans"
        return [{"trainingPlanId": "p1", "course": {"courseId": "c1", "name": "Thiếu nhi"}, "status": "ACTIVE", "durationMonths": 3,
                 "includedSessionCount": 30, "basePrice": 500000, "finalPrice": 500000, "requiredSessionsPerWeek": 0, "standardSessionsPerWeek": 2}]
    async def graph(q, scope):
        return {"passages": [{"text": "Giáo trình có nguồn"}], "facts": []}
    for module in (admission_tools, training_tools):
        monkeypatch.setattr(module, "list_resource", plans)
        monkeypatch.setattr(module, "retrieve_scope_knowledge", graph)
    for tool in (admission_tools.search_registration_process, training_tools.search_training_curriculum):
        result = asyncio.run(tool("thiếu nhi"))
        assert result["resources"]["registrationCatalog"][0]["trainingPlanId"] == "p1"


def test_contact_information_uses_branch_directory(monkeypatch):
    async def list_res(path):
        return [{"branchId": 1, "name": "Cơ sở A"}]

    async def get_res(path):
        return {"branchId": 1, "hotline": "0900"}

    monkeypatch.setattr(center_info_tools, "list_resource", list_res)
    monkeypatch.setattr(center_info_tools, "get_resource", get_res)

    result = asyncio.run(center_info_tools.search_contact_information("cơ sở a"))

    assert result["resources"]["branches"] == [{"branchId": 1, "hotline": "0900"}]


def test_public_coach_lookup_does_not_read_person_directory(monkeypatch):
    async def forbidden(*args, **kwargs):
        raise AssertionError("No caller JWT: do not read scoped assignments or unfiltered persons")
    async def graph(query, scope):
        return {"passages": [{"text": "HLV có nguồn"}], "facts": []}
    monkeypatch.setattr(center_info_tools, "list_resource", forbidden)
    monkeypatch.setattr(center_info_tools, "retrieve_scope_knowledge", graph)
    result = asyncio.run(center_info_tools.search_coach_information("huấn luyện viên"))
    assert result["resources"]["staffSourceStatus"] == "AUTHENTICATION_REQUIRED"
    assert result["resources"]["persons"] == []


def test_admission_conditions_never_read_retired_requirements(monkeypatch):
    async def forbidden(*args, **kwargs):
        raise AssertionError("Retired Java API")
    async def graph(query, scope):
        return {"passages": [], "facts": [{"statement": "Cần sát hạch nếu dưới 6 tuổi"}]}
    monkeypatch.setattr(admission_tools, "list_resource", forbidden)
    monkeypatch.setattr(admission_tools, "retrieve_scope_knowledge", graph)
    result = asyncio.run(admission_tools.search_admission_knowledge("dưới 6 tuổi"))
    assert result["resources"]["graphKnowledge"]["facts"]
    assert "trainingPlanRequirements" not in result["resources"]
