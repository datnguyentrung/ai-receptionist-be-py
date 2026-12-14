"""Các công cụ tra cứu và tư vấn tuyển sinh cho Admission Agent."""

from app.agent.tools.catalog_contracts import advisory_plan_catalog, optional_caller_records, public_staff_projection
import asyncio
from typing import Any

from app.agent.tools.graphrag_tools import retrieve_scope_knowledge
from app.agent.tools.java_catalog_tools import (
    CatalogCollectionSpec,
    FunctionCatalogReader,
    JavaCatalogError,
    filter_by_query,
    get_resource,
    list_resource,
    resolve_collection,
    tool_error,
    tool_result,
)
from app.services.ontology.seeds.layer2_core import TOOL_SCOPE_MAP

_COURSE_COLLECTION = CatalogCollectionSpec(
    path="/courses",
    id_field="courseId",
    detail_path="/courses/{id}",
    required_fields=frozenset({"courseId", "name", "level", "capacity", "status"}),
)


async def search_admission_knowledge(query: str) -> dict[str, Any]:
    """Tra cứu điều kiện tuổi, hồ sơ và nhập học từ knowledge tuyển sinh.

    Args:
        query: Câu hỏi về điều kiện nhập học; quota buổi học thuộc TrainingPlan.
    """
    context = await retrieve_scope_knowledge(
        query or "điều kiện nhập học độ tuổi tiếp nhận trẻ em hồ sơ tuyển sinh",
        "admission_onboarding",
    )
    return tool_result(query, {"graphKnowledge": context},
                       "Điều kiện tuyển sinh từ GraphRAG; không dùng quota gói làm điều kiện tuổi.")


async def search_class_knowledge(query: str) -> dict[str, Any]:
    """Tra cứu thông tin tổng quan các lớp học hiện có tại trung tâm.

    Args:
        query: Từ khóa hoặc mô tả về lớp học cần tra cứu.
    """
    try:
        courses = await resolve_collection(
            _COURSE_COLLECTION,
            query,
            reader=FunctionCatalogReader(list_resource, get_resource),
        )
        return tool_result(query, {"courses": courses})
    except JavaCatalogError as exc:
        return tool_error(query, exc)


async def recommend_class(
    age: int,
    goal: str = "",
    schedule_preference: str = "",
) -> dict[str, Any]:
    """Gợi ý lớp học Taekwondo phù hợp theo độ tuổi, mục tiêu và lịch rảnh.

    Args:
        age: Độ tuổi của học viên.
        goal: Mục tiêu tập luyện (ví dụ: rèn thể lực, tự vệ, thi đấu, phong trào).
        schedule_preference: Khung giờ hoặc ngày trong tuần mong muốn (tùy chọn).
    """
    query = " ".join(value for value in (goal, schedule_preference) if value).strip()
    graph_task = retrieve_scope_knowledge(
        f"gợi ý lớp học độ tuổi {age} mục tiêu {goal} lịch {schedule_preference}".strip(),
        TOOL_SCOPE_MAP["recommend_class"],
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
                    "studentAge": age,
                    "registrationCatalog": [],
                    "graphKnowledge": graph_context,
                },
                "Trả về hồ sơ độ tuổi/mục tiêu từ GraphRAG (Java Catalog tạm thời không khả dụng).",
            )
        return tool_error(query, java_result)
    if isinstance(java_result, BaseException):
        raise java_result

    catalog = filter_by_query(java_result, query)
    return tool_result(
        query,
        {
            "studentAge": age,
            "registrationCatalog": catalog,
            "graphKnowledge": graph_context,
        },
        "Kết hợp gói đào tạo từ Java API (không phải lịch đăng ký theo ngày) và hồ sơ độ tuổi/mục tiêu từ GraphRAG.",
    )


async def search_trial_policy(query: str) -> dict[str, Any]:
    """Tra cứu chính sách học thử dành cho học viên mới.

    Args:
        query: Câu hỏi hoặc từ khóa liên quan đến buổi học thử, chi phí và điều kiện.
    """
    return await retrieve_scope_knowledge(query, TOOL_SCOPE_MAP["search_trial_policy"])


async def search_registration_process(query: str) -> dict[str, Any]:
    """Tra cứu các lựa chọn gói và lịch trong bước đăng ký từ Java kết hợp quy trình từ GraphRAG.

    Args:
        query: Câu hỏi hoặc từ khóa về cách thức đăng ký học tại trung tâm.
    """
    graph_task = retrieve_scope_knowledge(
        query or "quy trình đăng ký nhập học",
        TOOL_SCOPE_MAP["search_registration_process"],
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
                "Trả về quy trình/hồ sơ đăng ký từ GraphRAG (Java Catalog tạm thời không khả dụng).",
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
        "Kết hợp danh mục gói từ Java API; lịch đăng ký theo ngày cần quyền Java riêng và quy trình/hồ sơ đăng ký từ GraphRAG.",
    )


__all__ = [
    "recommend_class",
    "search_admission_knowledge",
    "search_class_knowledge",
    "search_registration_process",
    "search_trial_policy",
]
