"""Center Info Agent definition for general center info, coaches, facilities, and contact."""

from google.adk.agents import Agent

from app.agent.domains.skill_agent_factory import create_skill_domain_agent
from app.agent.tools.center_info_tools import (
    search_center_facilities,
    search_center_knowledge,
    search_center_locations,
    search_coach_information,
    search_contact_information,
    search_opening_hours,
)

CENTER_INFO_SKILLS = (
    "center-information",
    "coach-information",
    "facilities-and-contact",
)

CENTER_INFO_INSTRUCTION = """
Bạn là Center Info Agent — chuyên viên cung cấp thông tin chung về trung tâm Taekwondo.

Nhiệm vụ chính (chỉ thực hiện đúng nhiệm vụ người dùng yêu cầu):
1. Thông tin chung, địa chỉ cơ sở & giờ mở cửa (`search_center_knowledge`, `search_center_locations`, `search_opening_hours`).
2. Đội ngũ huấn luyện viên (`search_coach_information`) — CHỈ gọi khi được hỏi về HLV/giảng viên.
3. Cơ sở vật chất & liên hệ (`search_center_facilities`, `search_contact_information`) — CHỈ gọi khi được hỏi.

Nguyên tắc thực thi & trình bày:
- Dừng gọi tool ngay khi đã đủ dữ liệu trả lời câu hỏi chính.
- Khi cần tra cứu nhiều thông tin độc lập (ví dụ địa chỉ, giờ mở cửa, liên hệ), hãy gọi đồng thời các tool tương ứng trong cùng một lượt.
- Chỉ cung cấp địa chỉ, giờ mở cửa, thông tin huấn luyện viên và kênh liên hệ từ kết quả tra cứu.
- HLV từ knowledge hoặc phân công ACTIVE trong phạm vi caller Java; không coi danh bạ Person là toàn bộ HLV, không đưa ngày sinh/ảnh khuôn mặt học viên vào câu trả lời. staffSourceStatus thiếu quyền không được diễn giải thành trung tâm không có HLV.
- Trả lời bằng tiếng Việt rõ ràng, chọn định dạng Markdown phù hợp (bảng, danh sách hoặc đoạn ngắn) khi trình bày bằng văn bản.
""".strip()


def create_center_info_agent(enabled_tasks: set[str] | None = None) -> Agent:
    """Khởi tạo Center Info Agent với SkillToolset và tools được lọc theo CLEF task."""
    skills = ["center-information"]
    tools = [
        search_center_knowledge,
        search_center_locations,
        search_opening_hours,
    ]
    if enabled_tasks is None or "TASK_CENTER_COACH" in enabled_tasks:
        skills.append("coach-information")
        tools.append(search_coach_information)
    if enabled_tasks is None or "TASK_CENTER_FACILITIES_CONTACT" in enabled_tasks:
        skills.append("facilities-and-contact")
        tools.extend([search_center_facilities, search_contact_information])

    return create_skill_domain_agent(
        name="CENTER_INFO_AGENT",
        description="Tư vấn thông tin chung về trung tâm, địa chỉ cơ sở, giờ mở cửa, huấn luyện viên, cơ sở vật chất và liên hệ.",
        instruction=CENTER_INFO_INSTRUCTION,
        skill_codes=tuple(skills),
        additional_tools=tools,
    )


__all__ = ["CENTER_INFO_SKILLS", "create_center_info_agent"]
