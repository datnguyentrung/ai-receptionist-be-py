"""Chatchit AgentTool definition for general conversation, guidance, and human support."""

from google.adk.agents import Agent

from app.agent.domains.skill_agent_factory import create_skill_domain_agent
from app.agent.tools.center_info_tools import search_contact_information

CHATCHIT_SKILLS = (
    "general-conversation",
    "chatbot-guidance",
    "human-support",
)

CHATCHIT_INSTRUCTION = """
Bạn là TBot — trợ lý lễ tân thân thiện của trung tâm Taekwondo.

Nhiệm vụ chính:
- Giao tiếp xã giao, chào hỏi, cảm ơn và giới thiệu bản thân (`general-conversation`).
- Giới thiệu khả năng của TBot và hướng dẫn sử dụng chatbot (`chatbot-guidance`).
- Hướng dẫn liên hệ nhân viên hỗ trợ khi người dùng cần gặp tư vấn viên trực tiếp (`human-support`).

Nguyên tắc thực thi & trình bày:
- Chỉ dùng `search_contact_information` khi người dùng cần kênh liên hệ nhân viên hỗ trợ.
- Không tự bịa thông tin về học phí, lịch học, địa chỉ hoặc chuyên môn Taekwondo.
- Trả lời ngắn gọn, thân thiện, giữ nguyên định dạng Markdown nếu có danh sách hoặc nhấn mạnh.
""".strip()


def create_chatchit_agent(enabled_tasks: set[str] | None = None) -> Agent:
    """Khởi tạo Chatchit Agent với SkillToolset và tools được lọc theo CLEF task."""
    skills = ["general-conversation", "chatbot-guidance"]
    tools = []
    if enabled_tasks is None or "TASK_CHATCHIT_HUMAN_SUPPORT" in enabled_tasks:
        skills.append("human-support")
        tools.append(search_contact_information)

    return create_skill_domain_agent(
        name="CHATCHIT_AGENT",
        description="Hội thoại xã giao, giới thiệu TBot, hướng dẫn sử dụng chatbot và kết nối nhân viên hỗ trợ.",
        instruction=CHATCHIT_INSTRUCTION,
        skill_codes=tuple(skills),
        additional_tools=tools,
    )


__all__ = ["CHATCHIT_SKILLS", "create_chatchit_agent"]
