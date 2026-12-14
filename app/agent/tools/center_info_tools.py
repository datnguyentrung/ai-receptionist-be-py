"""Các công cụ tra cứu thông tin trung tâm cho Center Info Agent và Chatchit Agent."""

from datetime import date
from app.agent.tools.catalog_contracts import optional_caller_records, public_staff_projection
import asyncio
import re
from typing import Any

from app.agent.orchestration.intent_entity_resolver import (
    normalize_vi,
    resolve_entities,
)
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
from app.core.observability import observe_span
from app.core.tenant_context import require_tenant_context
from app.services.ontology.seeds.layer2_core import TOOL_SCOPE_MAP

_CONTACT_BRANCH_COLLECTION = CatalogCollectionSpec(
    path="/branches",
    id_field="branchId",
    detail_path="/branches/{id}",
    required_fields=frozenset({"branchId", "name", "address", "hotline"}),
)


def _is_branch_directory_query(query: str) -> bool:
    """Recognize unfiltered directory requests without widening location searches."""
    norm = normalize_vi(query)
    # Unknown words remain filters; e.g. "có mấy cơ sở ở Hà Nội" is not global.
    generic_words = set(
        "co may bao nhieu so luong tong tat ca cac danh sach liet ke xem cho minh "
        "toi ban em anh chi biet trung tam phong tap diem chi nhanh dia diachi "
        "hien tai he thong cua la nao vay a nhe voi duoc khong "
        "o dau nhung va".split()
    )
    # 'ở đâu' asks for all locations, but 'ở/tại <place>' must stay filtered.
    norm = re.sub(r"\b(?:o dau|hien tai)\b", "", norm)
    if re.search(r"\b(?:o|tai|khu vuc)\b", norm):
        return False
    return all(word in generic_words for word in re.findall(r"\w+", norm))


async def search_center_knowledge(query: str) -> dict[str, Any]:
    """Tra cứu thông tin giới thiệu chung, lịch sử hình thành và tầm nhìn của trung tâm.

    Args:
        query: Câu hỏi hoặc từ khóa về võ đường, lịch sử, sứ mệnh trung tâm.
    """
    return await retrieve_scope_knowledge(
        query, TOOL_SCOPE_MAP["search_center_knowledge"]
    )


async def get_branches(
    query: str = "", branch_ids: list[Any] | None = None
) -> dict[str, Any]:
    """Resolve references against the authenticated tenant directory, never numeric IDs.

    Exact references fail closed. IDs are accepted only after membership in the
    tenant directory has been checked; a display number is never a database ID.
    """
    tenant = require_tenant_context()
    with observe_span("branch.lookup", as_type="chain"):
        directory = await list_resource("/branches")
        if any(
            b.get("tenantId") is not None and str(b["tenantId"]) != tenant.tenant_id
            for b in directory
        ):
            raise JavaCatalogError("/branches", 403)
        refs = resolve_entities(query).branch_refs
        missing: list[str] = []
        selected: list[dict[str, Any]] = []
        directory_query = False
        if branch_ids is not None:
            for branch_id in branch_ids:
                matches = [
                    b for b in directory if str(b.get("branchId")) == str(branch_id)
                ]
                if len(matches) == 1:
                    selected.extend(matches)
                else:
                    missing.append(str(branch_id))
        elif refs:
            for ref in refs:
                number = ref.removeprefix("branch_")
                matches = [
                    b
                    for b in directory
                    if number
                    in re.findall(
                        r"\b(?:co so|chi nhanh|cs)\s*(?:so\s*)?(\d+)\b",
                        normalize_vi(
                            str(b.get("name", ""))
                            + " "
                            + " ".join(b.get("aliases") or [])
                        ),
                    )
                ]
                if len(matches) == 1:
                    selected.extend(matches)
                else:
                    missing.append(ref)
        else:
            norm = normalize_vi(query)
            # Resolve official names/aliases first, then explicit location filters.
            selected = [
                b
                for b in directory
                if any(
                    normalize_vi(str(alias)) in norm
                    for alias in [b.get("name", ""), *(b.get("aliases") or [])]
                    if alias
                )
            ]
            directory_query = not selected and _is_branch_directory_query(query)
            if directory_query:
                selected = directory
            if not selected and not directory_query:
                location = re.split(r"\b(?:o|tai|khu vuc)\b", norm)[-1].strip(" .?")
                selected = [
                    b
                    for b in directory
                    if location and location in normalize_vi(str(b.get("address", "")))
                ]
                if not selected:
                    missing.append(query)
        unique = {
            str(b["branchId"]): b for b in selected if b.get("branchId") is not None
        }
        async def _resolve_branch(branch: dict[str, Any]) -> Any:
            if directory_query:
                return dict(branch)
            if all(key in branch for key in ("branchId", "name", "address", "status")):
                return dict(branch)
            return await get_resource(f"/branches/{branch['branchId']}")

        details = await asyncio.gather(*(_resolve_branch(b) for b in unique.values()))
        for expected, detail in zip(unique.values(), details):
            if not isinstance(detail, dict) or str(detail.get("branchId")) != str(
                expected["branchId"]
            ):
                raise JavaCatalogError("/branches", 502)
            if (
                detail.get("tenantId") is not None
                and str(detail["tenantId"]) != tenant.tenant_id
            ):
                raise JavaCatalogError("/branches", 403)
        return {"branches": details, "missing_entities": missing}


async def search_center_locations(query: str) -> dict[str, Any]:
    """Liệt kê, đếm cơ sở hoặc tra cứu địa chỉ, phòng tập và hướng dẫn đường đi.

    Args:
        query: Từ khóa về địa điểm, khu vực hoặc tên cơ sở của trung tâm.
    """
    try:
        return tool_result(query, await get_branches(query))
    except JavaCatalogError as exc:
        return tool_error(query, exc)


async def search_opening_hours(query: str) -> dict[str, Any]:
    """Tra cứu thời gian hoạt động, giờ mở cửa của trung tâm theo ngày trong tuần.

    Args:
        query: Câu hỏi về giờ làm việc, giờ mở cửa hoặc ngày nghỉ lễ.
    """
    return await retrieve_scope_knowledge(query, TOOL_SCOPE_MAP["search_opening_hours"])


async def search_coach_information(query: str) -> dict[str, Any]:
    """Tra cứu thông tin đội ngũ huấn luyện viên, đẳng cấp và kinh nghiệm giảng dạy.

    Args:
        query: Tên huấn luyện viên hoặc câu hỏi về đội ngũ giảng dạy.
    """
    staff, graph = await asyncio.gather(
        optional_caller_records("/course-staff-assignments", {"effectiveOn": date.today().isoformat()}, reader=list_resource),
        retrieve_scope_knowledge(query, TOOL_SCOPE_MAP["search_coach_information"]),
    )
    assignments = public_staff_projection(staff["records"])
    assignments = filter_by_query(assignments, query)
    return tool_result(query, {
        "persons": [row["staffPerson"] for row in assignments],
        "positions": [], "courseStaffAssignments": assignments,
        "staffSourceStatus": staff["status"], "graphKnowledge": graph,
    }, "Thông tin HLV từ knowledge và phân công trong phạm vi caller; không đọc danh bạ toàn bộ học viên.")


async def search_center_facilities(query: str) -> dict[str, Any]:
    """Tra cứu thông tin cơ sở vật chất, thảm tập, trang thiết bị và tiện ích phòng tập.

    Args:
        query: Câu hỏi về trang thiết bị, phòng tập hoặc tiện ích của trung tâm.
    """
    return await retrieve_scope_knowledge(
        query, TOOL_SCOPE_MAP["search_center_facilities"]
    )


async def search_contact_information(query: str) -> dict[str, Any]:
    """Tra cứu địa chỉ và hotline chính thức theo cơ sở từ Java kết hợp kênh liên hệ từ GraphRAG.

    Args:
        query: Câu hỏi về số điện thoại, email, kênh liên hệ hoặc gặp tư vấn viên.
    """
    graph_task = retrieve_scope_knowledge(
        query or "kênh liên hệ email Zalo Facebook website",
        TOOL_SCOPE_MAP["search_contact_information"],
    )
    java_task = resolve_collection(
        _CONTACT_BRANCH_COLLECTION,
        query,
        reader=FunctionCatalogReader(list_resource, get_resource),
    )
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
                    "branches": [],
                    "graphKnowledge": graph_context,
                },
                "Trả về kênh liên hệ từ GraphRAG (Java Catalog tạm thời không khả dụng).",
            )
        return tool_error(query, java_result)
    if isinstance(java_result, BaseException):
        raise java_result

    try:
        return tool_result(
            query,
            {
                "branches": java_result,
                "graphKnowledge": graph_context,
            },
            "Kết hợp địa chỉ/hotline từ Java API và email, Zalo, Facebook, website từ GraphRAG.",
        )
    except JavaCatalogError as exc:
        if graph_context.get("passages") or graph_context.get("facts"):
            return tool_result(
                query,
                {
                    "branches": [],
                    "graphKnowledge": graph_context,
                },
                "Trả về kênh liên hệ từ GraphRAG (Java Catalog tạm thời không khả dụng).",
            )
        return tool_error(query, exc)


__all__ = [
    "search_center_facilities",
    "search_center_knowledge",
    "search_center_locations",
    "search_coach_information",
    "search_contact_information",
    "search_opening_hours",
]
