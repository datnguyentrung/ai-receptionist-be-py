"""Read projections for the current Java course-owned TrainingPlan contract.

Not LLM tools: called by domain tools through their injected CatalogReader.
"""
from typing import Any

from app.agent.tools.java_catalog_tools import CatalogReader, JavaCatalogError, list_resource
from app.core.tenant_context import get_current_tenant_context


async def advisory_plan_catalog(reader: CatalogReader) -> list[dict[str, Any]]:
    plans = await reader.list("/training-plans", {"status": "ACTIVE"})
    result = []
    for plan in plans:
        if not isinstance(plan, dict) or not plan.get("trainingPlanId"):
            raise JavaCatalogError("/training-plans", 502)
        if plan.get("status") != "ACTIVE":
            continue
        # List SimpleResponse already has course, quotas, duration and prices.
        required = ("course", "durationMonths", "includedSessionCount", "basePrice", "finalPrice",
                    "requiredSessionsPerWeek", "standardSessionsPerWeek")
        if any(plan.get(key) is None for key in required):
            plan = await reader.get(f"/training-plans/{plan['trainingPlanId']}")
        if not isinstance(plan, dict) or any(plan.get(key) is None for key in required):
            raise JavaCatalogError("/training-plans", 502)
        course = plan["course"]
        if not isinstance(course, dict) or not course.get("courseId") or not course.get("name"):
            raise JavaCatalogError("/training-plans", 502)
        result.append({key: plan.get(key) for key in (
            "trainingPlanId", "course", "level", "durationMonths", "includedSessionCount",
            "basePrice", "finalPrice", "requiredSessionsPerWeek", "standardSessionsPerWeek", "status"
        )} | {"name": f"{course['name']} · {plan['durationMonths']} tháng"})
    return result


async def optional_caller_records(path: str, params: dict[str, Any] | None = None, *, reader=None) -> dict[str, Any]:
    ctx = get_current_tenant_context()
    if ctx is None or not ctx.user_access_token.strip():
        return {"records": [], "status": "AUTHENTICATION_REQUIRED"}
    try:
        rows = await (reader or list_resource)(path, params) if params is not None else await (reader or list_resource)(path)
        return {"records": rows, "status": "AVAILABLE"}
    except JavaCatalogError as exc:
        state = {401: "AUTHENTICATION_REQUIRED", 403: "FORBIDDEN"}.get(exc.status_code, "UNAVAILABLE")
        return {"records": [], "status": state}


def public_staff_projection(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """No DOB, gender, image path, contacts or unrelated Person records reach the model."""
    result = []
    for row in rows:
        if row.get("assignmentStatus") != "ACTIVE":
            continue
        staff = row.get("staffPerson") or {}
        if not isinstance(staff, dict):
            continue
        result.append({
            "courseStaffAssignmentId": row.get("courseStaffAssignmentId"),
            "staffPerson": {key: staff[key] for key in ("personId", "fullName", "currentBelt") if key in staff},
            "assignmentType": row.get("assignmentType"), "assignmentStatus": row.get("assignmentStatus"),
            "startDate": row.get("startDate"), "endDate": row.get("endDate"),
            "courseScheduleId": (row.get("courseSchedule") or {}).get("courseScheduleId"),
        })
    return result


# Metadata for the existing direct-callable registry, not another tool registration surface.
JAVA_TOOL_CONTRACTS = {
    "search_admission_knowledge": {"mode": "knowledge", "apis": []},
    "recommend_class": {"mode": "tenant_read", "apis": ["GET /api/v1/training-plans"]},
    "search_registration_process": {"mode": "tenant_read", "apis": ["GET /api/v1/training-plans"]},
    "search_training_curriculum": {"mode": "tenant_read", "apis": ["GET /api/v1/training-plans"]},
    "search_class_schedule": {"mode": "weekly_public_dated_caller", "apis": ["GET /api/v1/class-schedules", "GET /api/v1/course-schedules", "GET /api/v1/class-sessions/calendar"]},
    "search_class_details": {"mode": "tenant_read_optional_caller_staff", "apis": ["GET /api/v1/courses", "GET /api/v1/courses/{id}", "GET /api/v1/course-schedules", "GET /api/v1/course-staff-assignments"]},
    "search_coach_information": {"mode": "knowledge_optional_caller_staff", "apis": ["GET /api/v1/course-staff-assignments"]},
    "search_additional_fees": {"mode": "addon_or_knowledge", "apis": ["GET /api/v1/training-plan-addons", "GET /api/v1/training-plan-addons/{id}"]},
    "calculate_tuition": {"mode": "whole_plan_estimate", "apis": ["GET /api/v1/training-plans"]},
    "register_lead": {"mode": "confirmed_java_caller_command", "apis": ["POST /api/v1/leads/tbot"]},
}
