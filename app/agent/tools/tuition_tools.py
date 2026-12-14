"""Các công cụ tra cứu và tính toán học phí cho Tuition Agent."""

from app.agent.tools.catalog_contracts import advisory_plan_catalog
from app.core.tenant_context import require_tenant_context
from app.services.knowledge.published_discounts import published_discount_rules
from app.agent.orchestration.intent_entity_resolver import normalize_vi
import asyncio
from typing import Any

from app.agent.tools.graphrag_tools import retrieve_scope_knowledge
from app.agent.tools.java_catalog_tools import (
    CatalogCollectionSpec,
    FunctionCatalogReader,
    JavaCatalogError,
    get_resource,
    list_resource,
    resolve_collection,
    tool_error,
    tool_result,
)
from app.services.knowledge.tuition_calculator import calculate_tuition_deterministic
from app.services.ontology.seeds.layer2_core import TOOL_SCOPE_MAP

_TRAINING_PLAN_COLLECTION = CatalogCollectionSpec(
    path="/training-plans",
    id_field="trainingPlanId",
    detail_path="/training-plans/{id}",
    required_fields=frozenset(
        {
            "trainingPlanId",
            "level",
            "durationMonths",
            "includedSessionCount",
            "basePrice",
            "finalPrice",
            "status",
        }
    ),
)
_TRAINING_PLAN_ADDON_COLLECTION = CatalogCollectionSpec(
    path="/training-plan-addons",
    id_field="trainingPlanAddonId",
    detail_path="/training-plan-addons/{id}",
    required_fields=frozenset(
        {
            "trainingPlanAddonId",
            "name",
            "extraSessionsPerWeek",
            "price",
            "status",
        }
    ),
)


async def search_tuition_policy(query: str) -> dict[str, Any]:
    """Tra cứu chính sách học phí chung của trung tâm.

    Args:
        query: Câu hỏi hoặc từ khóa về quy định học phí, bảo lưu, hoàn phí.
    """
    return await retrieve_scope_knowledge(query, TOOL_SCOPE_MAP["search_tuition_policy"])


async def search_tuition_packages(query: str) -> dict[str, Any]:
    """Tra cứu danh sách các gói học phí theo tháng, quý, năm hoặc theo lớp.

    Args:
        query: Từ khóa hoặc tên gói học phí cần tra cứu.
    """
    try:
        plans = await resolve_collection(
            _TRAINING_PLAN_COLLECTION,
            query,
            reader=FunctionCatalogReader(list_resource, get_resource),
        )
        return tool_result(query, {"trainingPlans": plans})
    except JavaCatalogError as exc:
        return tool_error(query, exc)


async def search_additional_fees(query: str) -> dict[str, Any]:
    """Tra cứu gói bổ sung số buổi của TrainingPlan; giá võ phục/dụng cụ chỉ từ knowledge.

    Args:
        query: Từ khóa về võ phục, dụng cụ tập luyện hoặc lệ phí bổ sung.
    """
    if any(term in normalize_vi(query) for term in ("vo phuc", "dung cu", "bao ho", "gia dai")):
        graph = await retrieve_scope_knowledge(query, TOOL_SCOPE_MAP["search_additional_fees"])
        return tool_result(query, {"trainingPlanAddons": [], "graphKnowledge": graph},
                           "Giá dụng cụ cần nguồn knowledge riêng; không dùng giá bổ sung buổi tập.")
    try:
        addons = await resolve_collection(
            _TRAINING_PLAN_ADDON_COLLECTION,
            query,
            reader=FunctionCatalogReader(list_resource, get_resource),
        )
        return tool_result(query, {"trainingPlanAddons": addons})
    except JavaCatalogError as exc:
        return tool_error(query, exc)


async def search_discount_policy(query: str) -> dict[str, Any]:
    """Tra cứu chính sách ưu đãi, học bổng, giảm giá theo nhóm hoặc gia đình.

    Args:
        query: Câu hỏi hoặc từ khóa về chương trình ưu đãi, khuyến mãi.
    """
    return await retrieve_scope_knowledge(query, TOOL_SCOPE_MAP["search_discount_policy"])


async def calculate_tuition(
    package_name: str,
    months: int = 0,
    discount_code: str = "",
    student_count: int = 1,
    training_plan_id: str = "",
) -> dict[str, Any]:
    """Ước tính giá nguyên gói ACTIVE, không tạo giao dịch tài chính.

    Args:
        package_name: Tên lớp/gói cần tìm; không chọn gói đầu tiên khi mơ hồ.
        months: Thời hạn gói; 0 dùng thời hạn gói được chọn duy nhất.
        discount_code: Mã cần kiểm tra bằng rule structured đã công bố.
        student_count: Số học viên, từ 1 trở lên.
        training_plan_id: ID gói chính xác khi người dùng đã chọn (tùy chọn).
    """
    if months < 0 or student_count < 1:
        return tool_result(package_name, {"calculation": None, "status": "INVALID_INPUT"})
    try:
        plans = await advisory_plan_catalog(FunctionCatalogReader(list_resource, get_resource))
        if training_plan_id:
            plans = [p for p in plans if str(p["trainingPlanId"]) == training_plan_id]
        else:
            terms = normalize_vi(package_name).split()
            if not terms:
                return tool_result(package_name, {"calculation": None, "status": "PLAN_SELECTION_REQUIRED"})
            plans = [p for p in plans if all(t in normalize_vi(p["name"]) for t in terms)]
        if months:
            plans = [p for p in plans if p["durationMonths"] == months]
        if len(plans) != 1:
            return tool_result(package_name, {"trainingPlans": plans, "calculation": None,
                "status": "PLAN_SELECTION_REQUIRED"}, "Cần chọn đúng một gói và thời hạn trước khi tính tiền.")
        plan = plans[0]
        try:
            async with asyncio.timeout(5):
                rules = await published_discount_rules(require_tenant_context().tenant_id)
            discount_status = "VERIFIED"
        except Exception:
            rules = []
            discount_status = "UNAVAILABLE"
        if discount_code and (discount_status != "VERIFIED" or not any(
            r.promo_code and r.promo_code.casefold() == discount_code.strip().casefold() for r in rules
        )):
            return tool_result(package_name, {"trainingPlans": plans, "calculation": None,
                "status": "DISCOUNT_NOT_VERIFIED"}, "Chưa xác thực được mã ưu đãi; không báo tổng tiền sau giảm.")
        calculation = calculate_tuition_deterministic(
            package_name=plan["name"], unit_price=plan["finalPrice"], months=plan["durationMonths"],
            student_count=student_count, discount_code=discount_code, discount_rules=rules,
            plan_id=str(plan["trainingPlanId"]), price_basis="PLAN",
        ).model_dump(mode="json")
        if discount_code and not calculation["applied_discounts"]:
            return tool_result(package_name, {"trainingPlans": plans, "calculation": None,
                "status": "DISCOUNT_NOT_APPLICABLE"}, "Mã chưa đáp ứng điều kiện gói, thời gian, chi nhánh hoặc số học viên.")
        calculation["notes"] = "Ước tính theo giá toàn gói; giao dịch và số tiền chốt thuộc Java Finance."
        return tool_result(package_name, {"trainingPlans": plans, "calculation": calculation,
            "priceBasis": "PLAN", "discountStatus": discount_status,
            "status": "ESTIMATE" if discount_status == "VERIFIED" else "BASE_PRICE_ONLY"},
            "Giá toàn gói nhân số học viên; không nhân thêm số tháng. Rule theo chi nhánh cần xác nhận riêng.")
    except JavaCatalogError as exc:
        return tool_error(package_name, exc)


async def search_payment_policy(query: str) -> dict[str, Any]:
    """Tra cứu phương thức thanh toán, chuyển khoản, tiền mặt và quy định đóng học phí.

    Args:
        query: Câu hỏi hoặc từ khóa về hình thức và thời hạn đóng học phí.
    """
    return await retrieve_scope_knowledge(query, TOOL_SCOPE_MAP["search_payment_policy"])


__all__ = [
    "calculate_tuition",
    "search_additional_fees",
    "search_discount_policy",
    "search_payment_policy",
    "search_tuition_packages",
    "search_tuition_policy",
]
