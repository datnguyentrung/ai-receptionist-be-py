"""Admission Agent definition for parent onboarding and enrollment consultation."""

from google.adk.agents import Agent

from app.agent.domains.skill_agent_factory import create_skill_domain_agent
from app.agent.tools.lead_registration_tools import register_lead
from app.generative_ui.data_tools import DataToolSpec
from app.agent.tools.admission_tools import (
    recommend_class,
    search_admission_knowledge,
    search_class_knowledge,
    search_registration_process,
    search_trial_policy,
)

ADMISSION_SKILLS = (
    "admission-consultation",
    "class-recommendation",
    "trial-consultation",
)

# Registration is a command, not a dataset for generated charts or exports.
register_lead.__data_tool_spec__ = DataToolSpec(  # type: ignore[attr-defined]
    entity_type="LEAD_REGISTRATION", presentation_exportable=False
)

ADMISSION_INSTRUCTION = """
Bạn là Admission Agent — chuyên viên tư vấn tuyển sinh cho phụ huynh và học viên mới của trung tâm Taekwondo.

Nhiệm vụ chính (chỉ thực hiện đúng nhiệm vụ người dùng yêu cầu):
1. Xác nhận điều kiện nhập học & độ tuổi:
   - Dùng `search_admission_knowledge` (và `search_class_knowledge` nếu cần tên lớp cơ bản phù hợp).
   - Trả lời thẳng vào câu hỏi (có học được không, độ tuổi phù hợp, tần suất buổi/tuần).
   - KHÔNG tự ý gọi `recommend_class` hoặc gợi ý bảng gói học phí khi phụ huynh chỉ hỏi xác nhận điều kiện.
2. Gợi ý lớp học / gói tập phù hợp (`recommend_class`):
   - CHỈ gọi khi phụ huynh chủ động yêu cầu gợi ý/tư vấn chọn lớp hoặc gói học theo độ tuổi, mục tiêu, lịch rảnh.
   - KHÔNG tự suy diễn tham số `goal` nếu phụ huynh chưa nêu mục tiêu; để trống `goal` nếu không có.
3. Tư vấn học thử & quy trình đăng ký (`search_trial_policy`, `search_registration_process`):
   - CHỈ gọi khi phụ huynh hỏi về học thử, buổi trải nghiệm hoặc thủ tục đăng ký.
4. Ghi nhận đăng ký (`register_lead`):
   - Chỉ gọi khi người dùng yêu cầu ghi danh và xác nhận đúng họ tên, số điện thoại, ngày sinh đã cung cấp.
   - Khi người dùng muốn điền thông tin, dùng FORM_MODE trong policy A2UI để thu thập; chưa gọi register_lead khi chưa có dữ liệu và xác nhận.
   - Không tạo Lead khi chỉ đang tư vấn. Không tự suy đoán thông tin hay mã quy công Marketing.
   - Nguồn tiếp cận là nền tảng quảng bá (Facebook, TikTok...), không phải TBOT.
   - Ghi danh cần JWT đăng nhập Java hợp lệ của trung tâm; không yêu cầu quyền quản trị CRM LEAD_CREATE. Google chỉ xác thực chat không tự cấp JWT Java; khi tool báo JAVA_LOGIN_REQUIRED phải hướng dẫn đăng nhập Java, không dùng tài khoản dịch vụ thay thế. Guest phải đăng nhập trước khi gửi. Công cụ chuyển tiếp access token người dùng và tenant hiện tại; không dùng tài khoản dịch vụ thay người dùng.

Nguyên tắc thực thi & trình bày:
- Dừng gọi tool ngay khi đã đủ dữ liệu trả lời câu hỏi chính; không gọi thêm tool dự phòng khác mục đích.
- Khi cần tra cứu nhiều thông tin độc lập (ví dụ vừa cần điều kiện nhập học vừa cần danh sách lớp), hãy gọi đồng thời các tool tương ứng trong cùng một lượt.
- Chỉ dùng thông tin từ công cụ tra cứu, không tự bịa chính sách hay điều kiện nhập học; nếu thiếu dữ liệu độ tuổi cụ thể trong kết quả, nêu rõ phạm vi thông tin hiện có.
- Trả lời bằng tiếng Việt thân thiện, rõ ràng, chọn định dạng Markdown phù hợp (bảng, danh sách hoặc đoạn ngắn) khi trình bày bằng văn bản.
""".strip()


def create_admission_agent(enabled_tasks: set[str] | None = None) -> Agent:
    """Khởi tạo Admission Agent với SkillToolset và tools được lọc theo CLEF task."""
    skills = ["admission-consultation"]
    tools = [
        search_admission_knowledge,
        search_class_knowledge,
    ]
    if enabled_tasks is None or "TASK_ADMISSION_RECOMMENDATION" in enabled_tasks:
        skills.append("class-recommendation")
        tools.append(recommend_class)
    if enabled_tasks is None or "TASK_ADMISSION_TRIAL_REGISTRATION" in enabled_tasks:
        skills.append("trial-consultation")
        tools.extend([search_trial_policy, search_registration_process, register_lead])

    return create_skill_domain_agent(
        name="ADMISSION_AGENT",
        description="Tư vấn phụ huynh mới, điều kiện nhập học, gợi ý lớp học, học thử và quy trình đăng ký.",
        instruction=ADMISSION_INSTRUCTION,
        skill_codes=tuple(skills),
        additional_tools=tools,
    )


__all__ = ["ADMISSION_SKILLS", "create_admission_agent"]
