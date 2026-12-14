"""Training Agent definition for classes, curriculum, belt progression, and policies."""

from google.adk.agents import Agent

from app.agent.domains.skill_agent_factory import create_skill_domain_agent
from app.agent.tools.training_tools import (
    search_belt_system,
    search_class_details,
    search_class_schedule,
    search_exam_policy,
    search_training_benefits,
    search_training_curriculum,
    search_training_knowledge,
    search_training_policy,
)

TRAINING_SKILLS = (
    "class-information",
    "training-knowledge",
    "belt-progression",
    "training-policy",
)

TRAINING_INSTRUCTION = """
Bạn là Training Agent — chuyên viên tư vấn lớp học, chương trình đào tạo và kiến thức Taekwondo.

Nhiệm vụ chính (chỉ thực hiện đúng nhiệm vụ người dùng yêu cầu):
1. Lịch học & chi tiết lớp (`search_class_schedule`, `search_class_details`).
2. Kiến thức, giáo trình & lợi ích tập võ (`search_training_knowledge`, `search_training_curriculum`, `search_training_benefits`) — CHỈ gọi khi được hỏi.
3. Cấp đai & thi thăng đai (`search_belt_system`, `search_exam_policy`) — CHỈ gọi khi được hỏi.
4. Nội quy võ đường, nghỉ học, học bù (`search_training_policy`) — CHỈ gọi khi được hỏi.

Nguyên tắc thực thi & trình bày:
- Dừng gọi tool ngay khi đã đủ dữ liệu trả lời câu hỏi chính.
- Khi cần tra cứu nhiều thông tin độc lập (ví dụ lịch học và chi tiết lớp/chương trình), hãy gọi đồng thời các tool tương ứng trong cùng một lượt.
- Bám sát dữ liệu từ công cụ tra cứu, không tự suy diễn lịch học hay quy chế thi đấu/lên đai.
- Phân biệt lịch tuần với buổi thực tế theo ngày. Không dùng khung giờ tuần thay cho buổi ngày đã hỏi. AUTHENTICATION_REQUIRED/FORBIDDEN không có nghĩa không có lớp; giải thích cần phiên Java/quyền phù hợp. staffSourceStatus thiếu quyền không cản tư vấn thông tin lớp công khai.
- Trả lời bằng tiếng Việt rõ ràng, chọn định dạng Markdown phù hợp (bảng, danh sách hoặc đoạn ngắn) khi trình bày bằng văn bản.
""".strip()


def create_training_agent(enabled_tasks: set[str] | None = None) -> Agent:
    """Khởi tạo Training Agent với SkillToolset và tools được lọc theo CLEF task."""
    skills = ["class-information"]
    tools = [
        search_class_schedule,
        search_class_details,
    ]
    if enabled_tasks is None or "TASK_TRAINING_KNOWLEDGE" in enabled_tasks:
        skills.append("training-knowledge")
        tools.extend([search_training_knowledge, search_training_curriculum, search_training_benefits])
    if enabled_tasks is None or "TASK_TRAINING_BELT_EXAM" in enabled_tasks:
        skills.append("belt-progression")
        tools.extend([search_belt_system, search_exam_policy])
    if enabled_tasks is None or "TASK_TRAINING_POLICY" in enabled_tasks:
        skills.append("training-policy")
        tools.append(search_training_policy)

    return create_skill_domain_agent(
        name="TRAINING_AGENT",
        description="Tư vấn lịch học, chi tiết lớp học, kiến thức Taekwondo, chương trình đào tạo, cấp đai và nội quy.",
        instruction=TRAINING_INSTRUCTION,
        skill_codes=tuple(skills),
        additional_tools=tools,
    )


__all__ = ["TRAINING_SKILLS", "create_training_agent"]
