"""End-to-end regression tests for adaptive presentation, schedule grounding, and CTA policy."""

import asyncio
import json
from types import SimpleNamespace

from app.agent.tools import training_tools
from app.generative_ui.compiler import compile_response, constrain_agent_response
from app.generative_ui.data_tools import capture_data_tool
from app.generative_ui.instruction import (
    DOMAIN_COMPONENTS,
    agent_a2ui_instruction,
    clear_instruction_cache,
)
from app.generative_ui.invocation_context import (
    PresentationInvocationContext,
    presentation_invocation_scope,
)
from app.generative_ui.models import ClientCapabilities
from app.generative_ui.presentation.dataset_registry import DatasetRegistry


def _wrapped(components, data_model=None):
    return "<a2ui-json>" + json.dumps({"components": components, "dataModel": data_model or {}}, ensure_ascii=False) + "</a2ui-json>"


def test_schedule_grounding_weekly_dated_status_and_truncation(monkeypatch):
    course_schedules = [
        {
            "courseScheduleId": f"cs-{i}",
            "course": {"courseId": f"c-{i%3}", "name": f"Lớp {(i%3)+1}"},
            "classSchedule": {
                "weekday": ["MONDAY", "TUESDAY", "WEDNESDAY", "THURSDAY", "FRIDAY", "SATURDAY", "SUNDAY"][i % 7],
                "startTime": "18:00:00",
                "endTime": "19:30:00",
                "status": "ACTIVE",
                "branch": {"name": "Cơ sở Văn Quán" if i % 2 == 0 else "Cơ sở Hà Đông"},
            },
            "startDate": "2026-01-01",
            "sessionType": "MAIN",
            "status": ["ACTIVE", "INACTIVE", "SCHEDULED"][i % 3],
        }
        for i in range(50)
    ]
    calendar_sessions = [
        {
            "classSessionId": "sess-1",
            "courseId": "c-0",
            "courseName": "Lớp 1",
            "sessionDate": "2026-12-12",
            "startTime": "18:00:00",
            "endTime": "19:30:00",
            "status": "SCHEDULED",
            "attendanceClosed": False,
            "primaryCoach": {"fullName": "HLV Minh"},
        }
    ]

    async def fake_list(path, params=None):
        if path == "/course-schedules":
            return course_schedules
        if path == "/class-schedules":
            return []
        if path == "/class-sessions/calendar":
            return calendar_sessions
        return []

    monkeypatch.setattr(training_tools, "list_resource", fake_list)

    # 1. Weekly general query (truncated=True at 40, totalCount=50, no phantom fields, distinctValues scoped)
    captured = capture_data_tool(training_tools.search_class_schedule)
    inv = PresentationInvocationContext(
        tenant_id="t-1",
        user_id="u-1",
        session_id="t-1:s-1",
        invocation_id="req-1",
        a2ui_enabled=True,
        capabilities=ClientCapabilities(supportsA2ui=True),
        preference="AUTO",
    )

    async def run_captured():
        async with presentation_invocation_scope(inv):
            ctx = SimpleNamespace(state={}, agent_name="TRAINING_AGENT")
            return await captured.run_async(args={"query": "lịch học các ngày trong tuần"}, tool_context=ctx)

    weekly_view = asyncio.run(run_captured())

    assert weekly_view["totalCount"] == 50
    assert weekly_view["truncated"] is True
    assert len(weekly_view["records"]) == 40
    # No phantom fields from DATED_SESSION
    field_paths = {f["path"] for f in weekly_view["fields"]}
    assert "sessionDate" not in field_paths
    assert "attendanceClosed" not in field_paths
    assert {"courseName", "branchName", "weekday", "startTime", "endTime", "status"} <= field_paths
    # All statuses preserved
    statuses = {r["status"] for r in weekly_view["records"]}
    assert statuses == {"ACTIVE", "INACTIVE", "SCHEDULED"}

    # 2. Filtered weekday query
    monday_res = asyncio.run(training_tools.search_class_schedule("lịch học thứ 2"))
    assert all(r["weekday"] == "MONDAY" for r in monday_res["resources"]["schedules"])

    # 3. Dated session query
    from app.core.tenant_context import TrustedTenantContext, tenant_context_scope
    with tenant_context_scope(TrustedTenantContext(tenant_id="t-1", user_id="u-1", user_access_token="caller")):
        dated_res = asyncio.run(training_tools.search_class_schedule("lịch buổi tập ngày 12/12/2026"))
    assert dated_res["resources"]["schedules"][0]["scheduleKind"] == "DATED_SESSION"
    assert dated_res["resources"]["schedules"][0]["sessionDate"] == "2026-12-12"
    assert dated_res["resources"]["schedules"][0]["coachName"] == "HLV Minh"


def test_training_agent_allows_data_table_card_list_and_weekly_schedule_list():
    assert {"data_table", "card_list", "schedule_list"} <= set(DOMAIN_COMPONENTS["TRAINING_AGENT"])
    assert "data_table" in DOMAIN_COMPONENTS["ADMISSION_AGENT"]
    assert "data_table" in DOMAIN_COMPONENTS["CENTER_INFO_AGENT"]

    agent = SimpleNamespace(name="TRAINING_AGENT", tools=[])

    # Weekly schedule_list using `day` without `date`
    weekly_schedule_ui = _wrapped([
        {
            "id": "root",
            "component": "schedule_list",
            "title": "Lịch học hàng tuần",
            "items": [
                {"title": "Lớp Thiếu nhi", "day": "Thứ Hai", "startTime": "18:00", "endTime": "19:30", "location": "Cơ sở Văn Quán"},
            ],
        }
    ])
    constrained = constrain_agent_response("Lịch học hàng tuần:" + weekly_schedule_ui, agent)
    assert "<a2ui-json>" in constrained
    assert '"schedule_list"' in constrained

    # data_table + independent cross-domain CTA to Admission
    table_plus_cta = (
        "Tổng quan lịch học:"
        + _wrapped([{
            "id": "root",
            "component": "data_table",
            "columns": [{"key": "day", "label": "Thứ"}, {"key": "time", "label": "Giờ"}],
            "rows": [{"day": "Thứ Hai", "time": "18:00 - 19:30"}],
        }])
        + _wrapped([{
            "id": "root",
            "component": "action_button",
            "label": "Đăng ký tập thử",
            "action": {"event": {"name": "conversation.continue", "context": {"intent": "Tôi muốn đăng ký tập thử lớp Thiếu nhi"}}},
        }])
    )
    constrained_table = constrain_agent_response(table_plus_cta, agent)
    assert constrained_table.count("<a2ui-json>") == 2

    # Out-of-scope form on TRAINING_AGENT is rejected
    form_ui = _wrapped([{"id": "root", "component": "form", "children": []}])
    assert "<a2ui-json>" not in constrain_agent_response(form_ui, agent)


def test_text_plus_independent_cta_and_text_only_mode():
    # Text + independent action_button on CENTER_INFO_AGENT
    center_agent = SimpleNamespace(name="CENTER_INFO_AGENT", tools=[])
    text_and_cta = (
        "Trung tâm mở cửa từ 08:00 đến 21:00 hàng ngày."
        + _wrapped([{
            "id": "root",
            "component": "action_button",
            "label": "Đăng ký tập thử",
            "action": {"event": {"name": "conversation.continue", "context": {"intent": "Tôi muốn đăng ký tập thử tại trung tâm"}}},
        }])
    )
    assert "<a2ui-json>" in constrain_agent_response(text_and_cta, center_agent)

    # TEXT_ONLY mode strips A2UI instructions
    from app.agent.domains.training.agent import create_training_agent
    training_agent = create_training_agent()
    text_only_prompt = asyncio.run(training_agent.instruction(SimpleNamespace(state={"a2ui:enabled": True, "presentation:preference": "TEXT_ONLY"})))
    assert "Answer in Text/Markdown only" in text_only_prompt
    assert "<a2ui-json>" not in text_only_prompt


def test_instruction_cache_invalidation():
    clear_instruction_cache()
    p1 = agent_a2ui_instruction("TRAINING_AGENT", ("search_class_schedule",))
    p2 = agent_a2ui_instruction("TRAINING_AGENT", ("search_class_schedule",))
    assert p1 is p2
    clear_instruction_cache()
    p3 = agent_a2ui_instruction("TRAINING_AGENT", ("search_class_schedule",))
    assert p3 == p1
    assert "schedule_list" in p3 and "data_table" in p3 and "card_list" in p3
