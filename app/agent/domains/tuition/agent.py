"""Tuition Agent definition for fees, packages, discounts, and payment consultation."""

from google.adk.agents import Agent

from app.agent.domains.skill_agent_factory import create_skill_domain_agent
from app.agent.tools.tuition_tools import (
    calculate_tuition,
    search_additional_fees,
    search_discount_policy,
    search_payment_policy,
    search_tuition_packages,
    search_tuition_policy,
)

TUITION_SKILLS = (
    "tuition-consultation",
    "discount-consultation",
    "payment-consultation",
)

TUITION_INSTRUCTION = """
Bạn là Tuition Agent — chuyên viên tư vấn học phí, ưu đãi và phương thức thanh toán của trung tâm Taekwondo.

Nhiệm vụ chính (chỉ thực hiện đúng nhiệm vụ người dùng yêu cầu):
1. Tư vấn học phí & gói học (`search_tuition_policy`, `search_tuition_packages`):
   - Trả lời mức học phí, các gói tập hiện có.
2. Tư vấn bổ sung buổi tập, chi phí dụng cụ từ knowledge, ưu đãi & tính giá nguyên gói (`search_additional_fees`, `search_discount_policy`, `calculate_tuition`):
   - CHỈ gọi khi người dùng hỏi về võ phục/dụng cụ, ưu đãi/giảm giá hoặc nhờ tính tổng chi phí.
3. Tư vấn thanh toán (`search_payment_policy`):
   - CHỈ gọi khi người dùng hỏi cách thức/quy định đóng học phí.

Nguyên tắc thực thi & trình bày:
- Dừng gọi tool ngay khi đã đủ dữ liệu trả lời câu hỏi chính.
- Khi cần tra cứu nhiều thông tin độc lập (ví dụ học phí và ưu đãi/phụ phí), hãy gọi đồng thời các tool tương ứng trong cùng một lượt.
- Không tự tính nhẩm hoặc tự bịa mức giá, ưu đãi hay số tài khoản thanh toán; luôn gọi công cụ tương ứng.
- finalPrice là giá toàn gói durationMonths; không nhân thêm số tháng. Chọn ID gói duy nhất trước khi tính; months=0 dùng thời hạn gói. Chỉ công bố số tiền sau giảm khi rule structured đã xác minh. PLAN_SELECTION_REQUIRED/DISCOUNT_NOT_VERIFIED phải hỏi lại hoặc giải thích, không chọn kết quả đầu tiên.
- TrainingPlanAddon chỉ bổ sung số buổi, không phải võ phục/dụng cụ. Chi phí dụng cụ chỉ trả khi knowledge có bằng chứng.
- Trình bày chi phí minh bạch, tách bạch học phí và chi phí dụng cụ; chọn định dạng Markdown phù hợp (bảng, danh sách hoặc đoạn ngắn) khi trình bày bằng văn bản.
""".strip()


def create_tuition_agent(enabled_tasks: set[str] | None = None) -> Agent:
    """Khởi tạo Tuition Agent với SkillToolset và tools được lọc theo CLEF task."""
    skills = ["tuition-consultation"]
    tools = [
        search_tuition_policy,
        search_tuition_packages,
    ]
    if enabled_tasks is None or "TASK_TUITION_FEES_DISCOUNT" in enabled_tasks:
        skills.append("discount-consultation")
        tools.extend([search_additional_fees, search_discount_policy, calculate_tuition])
    if enabled_tasks is None or "TASK_TUITION_PAYMENT" in enabled_tasks:
        skills.append("payment-consultation")
        tools.append(search_payment_policy)

    return create_skill_domain_agent(
        name="TUITION_AGENT",
        description="Tư vấn học phí, gói học, chi phí võ phục/dụng cụ, ưu đãi, tính học phí và thanh toán.",
        instruction=TUITION_INSTRUCTION,
        skill_codes=tuple(skills),
        additional_tools=tools,
    )


__all__ = ["TUITION_SKILLS", "create_tuition_agent"]
