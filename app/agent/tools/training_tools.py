"""Các công cụ tra cứu lớp học và chương trình đào tạo cho Training Agent."""

from datetime import date
from app.agent.tools.schedule_query import schedule_date_window
from app.agent.tools.catalog_contracts import advisory_plan_catalog, optional_caller_records, public_staff_projection
import asyncio
import re
from typing import Any

from app.agent.tools.graphrag_tools import retrieve_scope_knowledge
from app.agent.tools.java_catalog_tools import (
    CatalogCollectionSpec,
    FunctionCatalogReader,
    JavaCatalogError,
    calendar_window,
    filter_by_query,
    get_resource,
    list_resource,
    resolve_collection,
    tool_error,
    tool_result,
)
from app.generative_ui.data_tools import DataToolSpec
from app.services.ontology.seeds.layer2_core import TOOL_SCOPE_MAP

_COURSE_COLLECTION = CatalogCollectionSpec(
    path="/courses",
    id_field="courseId",
    detail_path="/courses/{id}",
    required_fields=frozenset({"courseId", "name", "level", "capacity", "status"}),
)

_WEEKDAY_ORDER = {
    "MONDAY": 1,
    "TUESDAY": 2,
    "WEDNESDAY": 3,
    "THURSDAY": 4,
    "FRIDAY": 5,
    "SATURDAY": 6,
    "SUNDAY": 7,
}

_WEEKDAY_ALIASES: tuple[tuple[tuple[str, ...], str], ...] = (
    (("thứ 2", "thứ hai", "t2", "monday"), "MONDAY"),
    (("thứ 3", "thứ ba", "t3", "tuesday"), "TUESDAY"),
    (("thứ 4", "thứ tư", "t4", "wednesday"), "WEDNESDAY"),
    (("thứ 5", "thứ năm", "t5", "thursday"), "THURSDAY"),
    (("thứ 6", "thứ sáu", "t6", "friday"), "FRIDAY"),
    (("thứ 7", "thứ bảy", "t7", "saturday"), "SATURDAY"),
    (("chủ nhật", "cn", "sunday"), "SUNDAY"),
)

_DATED_SESSION_HINTS = (
    "hôm nay",
    "ngày mai",
    "hôm qua",
    "tuần này",
    "tuần tới",
    "tuần sau",
    "tháng này",
    "buổi tập",
    "lịch buổi",
    "điểm danh",
)
_ISO_DATE_HINT_RE = re.compile(r"\b\d{4}-\d{2}-\d{2}\b")
_DMY_DATE_HINT_RE = re.compile(r"\b\d{1,2}/\d{1,2}(?:/\d{2,4})?\b")

_GENERIC_SCHEDULE_STOPWORDS = frozenset(
    {
        "lịch",
        "học",
        "tập",
        "tập luyện",
        "các",
        "ngày",
        "trong",
        "tuần",
        "trung",
        "tâm",
        "của",
        "lớp",
        "ca",
        "khung",
        "giờ",
        "buổi",
        "nào",
        "có",
        "xem",
        "cho",
        "tôi",
        "biết",
        "với",
        "tại",
        "ở",
        "hiện",
        "nay",
        "mới",
        "nhất",
        "tổng",
        "quan",
        "chi",
        "tiết",
        "và",
        "những",
    }
)


def _normalize_course_schedule(item: dict[str, Any]) -> dict[str, Any]:
    course = item.get("course") if isinstance(item.get("course"), dict) else {}
    class_schedule = (
        item.get("classSchedule") if isinstance(item.get("classSchedule"), dict) else {}
    )
    branch = class_schedule.get("branch") if isinstance(class_schedule.get("branch"), dict) else (
        item.get("branch") if isinstance(item.get("branch"), dict) else {}
    )
    weekday = class_schedule.get("weekday") or item.get("weekday")
    start_time = class_schedule.get("startTime") or item.get("startTime")
    end_time = class_schedule.get("endTime") or item.get("endTime")
    course_name = course.get("name") or item.get("courseName") or item.get("name")
    branch_name = branch.get("name") or item.get("branchName")
    status = item.get("status") or class_schedule.get("status")
    slot_status = class_schedule.get("status")
    record: dict[str, Any] = {
        "scheduleKind": "WEEKLY_COURSE_SCHEDULE",
        "courseScheduleId": item.get("courseScheduleId"),
        "courseId": course.get("courseId") or item.get("courseId"),
        "courseName": course_name,
        "branchName": branch_name,
        "weekday": weekday,
        "startTime": start_time,
        "endTime": end_time,
        "startDate": item.get("startDate"),
        "endDate": item.get("endDate"),
        "sessionType": item.get("sessionType"),
        "status": status,
    }
    if slot_status and slot_status != status:
        record["slotStatus"] = slot_status
    return {k: v for k, v in record.items() if v is not None}


def _normalize_class_schedule(item: dict[str, Any]) -> dict[str, Any]:
    branch = item.get("branch") if isinstance(item.get("branch"), dict) else {}
    record: dict[str, Any] = {
        "scheduleKind": "WEEKLY_TIME_SLOT",
        "scheduleId": item.get("scheduleId"),
        "courseName": item.get("courseName") or item.get("name"),
        "branchName": branch.get("name") or item.get("branchName"),
        "weekday": item.get("weekday"),
        "startTime": item.get("startTime"),
        "endTime": item.get("endTime"),
        "status": item.get("status"),
    }
    return {k: v for k, v in record.items() if v is not None}


def _normalize_calendar_session(item: dict[str, Any]) -> dict[str, Any]:
    coach = item.get("primaryCoach") if isinstance(item.get("primaryCoach"), dict) else {}
    branch = item.get("branch") if isinstance(item.get("branch"), dict) else {}
    try:
        weekday = date.fromisoformat(str(item.get("sessionDate"))).strftime("%A").upper()
    except ValueError:
        weekday = None
    record: dict[str, Any] = {
        "weekday": weekday,
        "scheduleKind": "DATED_SESSION",
        "classSessionId": item.get("classSessionId"),
        "courseId": item.get("courseId"),
        "courseName": item.get("courseName") or item.get("name"),
        "branchName": branch.get("name") or item.get("branchName"),
        "sessionDate": item.get("sessionDate"),
        "startTime": item.get("startTime"),
        "endTime": item.get("endTime"),
        "status": item.get("status"),
        "attendanceClosed": item.get("attendanceClosed"),
        "coachName": coach.get("fullName") or coach.get("name"),
    }
    return {k: v for k, v in record.items() if v is not None}


def _is_dated_session_query(query: str) -> bool:
    lowered = query.casefold()
    if _ISO_DATE_HINT_RE.search(lowered) or _DMY_DATE_HINT_RE.search(lowered):
        return True
    return any(hint in lowered for hint in _DATED_SESSION_HINTS)


def _extract_query_filters(query: str) -> tuple[set[str], set[str], str | None, list[str]]:
    lowered = f" {query.casefold()} "
    weekdays: set[str] = set()
    for aliases, code in _WEEKDAY_ALIASES:
        if any(f" {alias} " in lowered or alias in lowered for alias in aliases):
            weekdays.add(code)
    if "cuối tuần" in lowered:
        weekdays.update({"SATURDAY", "SUNDAY"})

    statuses: set[str] = set()
    if "đang hoạt động" in lowered or "active" in lowered:
        statuses.add("ACTIVE")
    if "không hoạt động" in lowered or "ngừng hoạt động" in lowered or "inactive" in lowered:
        statuses.add("INACTIVE")
    if "dự kiến" in lowered or "scheduled" in lowered:
        statuses.add("SCHEDULED")

    time_period: str | None = None
    if "sáng" in lowered:
        time_period = "MORNING"
    elif "chiều" in lowered:
        time_period = "AFTERNOON"
    elif "tối" in lowered:
        time_period = "EVENING"

    cleaned = _ISO_DATE_HINT_RE.sub(" ", _DMY_DATE_HINT_RE.sub(" ", lowered))
    for aliases, _ in _WEEKDAY_ALIASES:
        for alias in aliases:
            cleaned = cleaned.replace(alias, " ")
    for phrase in (
        "cuối tuần",
        "đang hoạt động",
        "không hoạt động",
        "ngừng hoạt động",
        "dự kiến",
        "buổi sáng",
        "buổi chiều",
        "buổi tối",
        "sáng",
        "chiều",
        "tối",
        *_DATED_SESSION_HINTS,
    ):
        cleaned = cleaned.replace(phrase, " ")
    keywords = [
        tok
        for tok in re.findall(r"[^\W_]+", cleaned, flags=re.UNICODE)
        if len(tok) >= 2 and tok not in _GENERIC_SCHEDULE_STOPWORDS
    ]
    return weekdays, statuses, time_period, keywords


def _matches_time_period(start_time: Any, period: str | None) -> bool:
    if period is None or not isinstance(start_time, str) or ":" not in start_time:
        return True
    try:
        hour = int(start_time.split(":", 1)[0])
    except ValueError:
        return True
    if period == "MORNING":
        return hour < 12
    if period == "AFTERNOON":
        return 12 <= hour < 17
    if period == "EVENING":
        return hour >= 17
    return True


def _filter_normalized_schedules(
    records: list[dict[str, Any]], query: str
) -> list[dict[str, Any]]:
    weekdays, statuses, time_period, keywords = _extract_query_filters(query)
    if not (weekdays or statuses or time_period or keywords):
        return records
    matched: list[dict[str, Any]] = []
    for rec in records:
        if weekdays and rec.get("weekday") not in weekdays:
            continue
        if statuses and rec.get("status") not in statuses:
            continue
        if not _matches_time_period(rec.get("startTime"), time_period):
            continue
        if keywords:
            haystack = " ".join(str(v) for v in rec.values() if v is not None).casefold()
            if not all(kw in haystack for kw in keywords):
                continue
        matched.append(rec)
    return matched


def _sort_schedules(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return sorted(
        records,
        key=lambda r: (
            str(r.get("sessionDate") or ""),
            _WEEKDAY_ORDER.get(str(r.get("weekday") or ""), 99),
            str(r.get("startTime") or ""),
            str(r.get("endTime") or ""),
            str(r.get("courseName") or ""),
            str(r.get("branchName") or ""),
        ),
    )


def _deduplicate_records(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    seen: set[tuple[tuple[str, Any], ...]] = set()
    unique: list[dict[str, Any]] = []
    for rec in records:
        key = tuple(sorted((k, repr(v)) for k, v in rec.items()))
        if key not in seen:
            seen.add(key)
            unique.append(rec)
    return unique


async def search_class_schedule(query: str) -> dict[str, Any]:
    """Tra cứu lịch tập luyện, ca học và thời lượng từng buổi của các lớp.

    Args:
        query: Từ khóa về lịch học, ngày tập, khung giờ hoặc tên lớp.
    """
    try:
        if _is_dated_session_query(query):
            try:
                window = schedule_date_window(query)
            except ValueError as exc:
                return tool_result(query, {"schedules": [], "status": "INVALID_DATE"}, str(exc))
            source = await optional_caller_records("/class-sessions/calendar", window, reader=list_resource)
            records = [_normalize_calendar_session(row) for row in source["records"]]
            records = [row for row in records if window["fromDate"] <= str(row.get("sessionDate", "")) <= window["toDate"]]
            selected = _sort_schedules(_filter_normalized_schedules(records, query))
            return tool_result(query, {
                "schedules": selected, "scheduleKind": "DATED_SESSION", "dateRange": window,
                "sourceStatus": source["status"],
            }, "Lịch buổi thực tế trong phạm vi tài khoản Java; không thay bằng khung giờ tuần khi thiếu dữ liệu/quyền.")
        raw_schedules, raw_course_schedules = await asyncio.gather(
            list_resource("/class-schedules"), list_resource("/course-schedules"),
        )
        courses = _deduplicate_records([_normalize_course_schedule(row) for row in raw_course_schedules])
        slots = _deduplicate_records([_normalize_class_schedule(row) for row in raw_schedules])
        selected = _sort_schedules(_filter_normalized_schedules(courses or slots, query))
        return tool_result(query, {"schedules": selected, "sourceStatus": "AVAILABLE"},
                           "Khung giờ lịch tuần, không phải xác nhận buổi học thực tế theo ngày.")
    except JavaCatalogError as exc:
        return tool_error(query, exc)


search_class_schedule.__data_tool_spec__ = DataToolSpec(  # type: ignore[attr-defined]
    entity_type="CLASS_SCHEDULE",
    max_preview_rows=40,
    max_preview_bytes=28_000,
)


async def search_class_details(query: str) -> dict[str, Any]:
    """Tra cứu thông tin chi tiết về lớp học (sĩ số, trình độ, yêu cầu đầu vào).

    Args:
        query: Tên lớp hoặc câu hỏi chi tiết về lớp học.
    """
    try:
        courses, raw_course_schedules, raw_staff = await asyncio.gather(
            resolve_collection(
                _COURSE_COLLECTION,
                query,
                reader=FunctionCatalogReader(list_resource, get_resource),
            ),
            list_resource("/course-schedules"),
            optional_caller_records("/course-staff-assignments", reader=list_resource),
        )
        return tool_result(
            query,
            {
                "courses": courses,
                "courseSchedules": filter_by_query(raw_course_schedules, query),
                "staffAssignments": filter_by_query(public_staff_projection(raw_staff["records"]), query),
                "staffSourceStatus": raw_staff["status"],
            },
        )
    except JavaCatalogError as exc:
        return tool_error(query, exc)


async def search_training_knowledge(query: str) -> dict[str, Any]:
    """Tra cứu kiến thức chuyên môn Taekwondo (đòn thế, bài quyền, luật thi đấu).

    Args:
        query: Câu hỏi về kỹ thuật, bài quyền, lý thuyết hoặc thuật ngữ Taekwondo.
    """
    return await retrieve_scope_knowledge(query, TOOL_SCOPE_MAP["search_training_knowledge"])


async def search_training_curriculum(query: str) -> dict[str, Any]:
    """Tra cứu cấu trúc chương trình và lịch học theo gói từ Java kết hợp giáo trình chi tiết từ GraphRAG.

    Args:
        query: Từ khóa về lộ trình giảng dạy, nội dung chương trình học.
    """
    graph_task = retrieve_scope_knowledge(
        query or "nội dung giáo trình chương trình học",
        TOOL_SCOPE_MAP["search_training_curriculum"],
    )
    java_task = advisory_plan_catalog(FunctionCatalogReader(list_resource, get_resource))
    graph_context, java_result = await asyncio.gather(
        graph_task, java_task, return_exceptions=True
    )
    if isinstance(graph_context, BaseException):
        raise graph_context
    if isinstance(java_result, JavaCatalogError):
        if graph_context.get("passages") or graph_context.get("facts"):
            return tool_result(
                query,
                {
                    "registrationCatalog": [],
                    "graphKnowledge": graph_context,
                },
                "Trả về nội dung giáo trình chi tiết từ GraphRAG (Java Catalog tạm thời không khả dụng).",
            )
        return tool_error(query, java_result)
    if isinstance(java_result, BaseException):
        raise java_result

    catalog = filter_by_query(java_result, query)
    return tool_result(
        query,
        {
            "registrationCatalog": catalog,
            "graphKnowledge": graph_context,
        },
        "Kết hợp cấu trúc gói/số buổi từ Java API và nội dung giáo trình chi tiết từ GraphRAG.",
    )


async def search_training_benefits(query: str) -> dict[str, Any]:
    """Tra cứu lợi ích thể chất, tinh thần và kỷ luật của việc tập luyện Taekwondo.

    Args:
        query: Câu hỏi về tác dụng và lợi ích khi cho trẻ hoặc người lớn tập võ.
    """
    return await retrieve_scope_knowledge(query, TOOL_SCOPE_MAP["search_training_benefits"])


async def search_belt_system(query: str) -> dict[str, Any]:
    """Tra cứu hệ thống cấp đai, ý nghĩa màu đai và lộ trình thăng cấp trong Taekwondo.

    Args:
        query: Câu hỏi về thứ tự cấp đai, đai màu và đai đen.
    """
    return await retrieve_scope_knowledge(query, TOOL_SCOPE_MAP["search_belt_system"])


async def search_exam_policy(query: str) -> dict[str, Any]:
    """Tra cứu quy định, điều kiện, lịch thi và nội dung thi lên đai.

    Args:
        query: Câu hỏi về kỳ thi thăng đai và tiêu chuẩn đánh giá.
    """
    return await retrieve_scope_knowledge(query, TOOL_SCOPE_MAP["search_exam_policy"])


async def search_training_policy(query: str) -> dict[str, Any]:
    """Tra cứu nội quy võ đường, quy định nghỉ học, xin phép và học bù.

    Args:
        query: Câu hỏi về nội quy lớp học, nghỉ phép hoặc lịch học bù.
    """
    return await retrieve_scope_knowledge(query, TOOL_SCOPE_MAP["search_training_policy"])


__all__ = [
    "search_belt_system",
    "search_class_details",
    "search_class_schedule",
    "search_exam_policy",
    "search_training_benefits",
    "search_training_curriculum",
    "search_training_knowledge",
    "search_training_policy",
]
