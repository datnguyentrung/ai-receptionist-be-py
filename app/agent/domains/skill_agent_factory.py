"""Shared factory for skill-backed domain AgentTools."""

from collections.abc import Sequence
from functools import lru_cache
from pathlib import Path
from typing import Any

from google.adk import skills
from google.adk.agents import Agent
from google.adk.models.llm_request import LlmRequest

from app.agent.adk.model_factory import create_model
from app.agent.tools.catalog_contracts import JAVA_TOOL_CONTRACTS
from app.generative_ui.data_tools import capture_data_tool
from app.generative_ui.instruction import compose_instruction

SKILLS_ROOT = Path(__file__).resolve().parents[1] / "skills"


@lru_cache(maxsize=64)
def _load_single_skill_instruction(code: str) -> str:
    """Cache SKILL.md instruction trong RAM theo từng skill code."""
    skill_dir = SKILLS_ROOT / code
    loaded_skill = skills.load_skill_from_dir(skill_dir)
    return (loaded_skill.instructions or "").strip()


def _load_domain_skill_instructions(skill_codes: Sequence[str]) -> str:
    """Load, deduplicate, and concatenate cached SKILL.md instructions."""
    sections: list[str] = []
    seen: set[str] = set()
    for code in skill_codes:
        if not code or code in seen:
            continue
        seen.add(code)
        body = _load_single_skill_instruction(code)
        if body:
            sections.append(f"### Skill: {code}\n{body}")
    return "\n\n".join(sections)


def create_skill_domain_agent(
    *,
    name: str,
    description: str,
    instruction: str,
    skill_codes: Sequence[str],
    additional_tools: Sequence[Any] = (),
) -> Agent:
    """Create an ADK Agent with domain skill instructions inlined and tools exposed directly."""
    skill_instructions = _load_domain_skill_instructions(skill_codes)
    full_instruction = (
        f"{instruction.rstrip()}\n\n[HƯỚNG DẪN SKILL]\n{skill_instructions}"
        if skill_instructions
        else instruction
    )
    full_instruction += (
        "\n\n[QUY TẮC DỮ LIỆU TOOL]\n"
        "Khi business tool trả về `records`, các record đó là dữ liệu tin cậy để trả lời. "
        "Hãy dùng trực tiếp giá trị trong records, không thay bằng nội dung chung chung và không gọi lại "
        "cùng tool bằng cách diễn đạt query khác. Nếu `noNewEvidence=true`, phải dừng tra cứu tool đó "
        "và tổng hợp câu trả lời từ dữ liệu đã có.\n"
        "Nếu tool trả `knowledgeContext`, dùng facts/passages trong đó làm bằng chứng tư vấn; "
        "records rỗng không có nghĩa là knowledgeContext không có dữ liệu.\n"
        "Khi cần tra cứu nhiều thông tin độc lập và đã đủ tham số, ưu tiên gọi đồng thời các tool tương ứng trong cùng một lượt. "
        "Trạng thái AUTHENTICATION_REQUIRED, FORBIDDEN, UNAVAILABLE, PLAN_SELECTION_REQUIRED hoặc DISCOUNT_NOT_VERIFIED "
        "là giới hạn nguồn/tham số, không phải xác nhận không có dữ liệu hay đã hoàn tất nghiệp vụ. "
        "Ghi danh JAVA_LOGIN_REQUIRED cần phiên Java; không dùng token dịch vụ để giả danh người dùng."
    )

    base_provider = compose_instruction(
        full_instruction, agent_name=name,
        tool_names=tuple(getattr(tool, "__name__", getattr(tool, "name", "")) for tool in additional_tools),
    )

    async def instruction_provider(context: Any) -> str:
        text = await base_provider(context)
        from app.generative_ui.invocation_context import current_presentation_invocation
        invocation = current_presentation_invocation()
        if invocation is not None and invocation.a2ui_enabled and invocation.preference != "TEXT_ONLY":
            from app.core.tenant_context import get_current_tenant_context
            invocation.trusted_context = get_current_tenant_context()
            invocation.referral_journey_token = context.state.get("interaction:referral_journey_token")
            from app.generative_ui.interactions.instruction import interaction_instruction
            invocation.interaction_scopes[name] = tuple(skill_codes)
            text += "\n\n" + interaction_instruction(name, tuple(skill_codes), invocation.trusted_context)
        if context.state.get("adaptive:branch_scope") == name:
            text += (
                f"\nĐây là nhánh {name} trong một yêu cầu nhiều domain. "
                "Chỉ xử lý phần thuộc nhiệm vụ của bạn. Nhánh khác xử lý các phần còn lại."
            )
        return text

    dedup_tools = list(dict.fromkeys(additional_tools))
    async def constrain_output(callback_context: Any, llm_request: LlmRequest) -> None:
        from app.generative_ui.invocation_context import current_presentation_invocation
        invocation = current_presentation_invocation()
        if invocation is not None and invocation.a2ui_enabled and invocation.preference != "TEXT_ONLY":
            from google.genai import types
            if llm_request.config is None:
                llm_request.config = types.GenerateContentConfig()
            llm_request.config.response_mime_type = "application/json"

    for tool in dedup_tools:
        contract = JAVA_TOOL_CONTRACTS.get(getattr(tool, "__name__", ""))
        if contract is not None:
            tool.__java_api_contract__ = contract
    return Agent(
        name=name,
        model=create_model(),
        description=description,
        instruction=instruction_provider,
        tools=[capture_data_tool(tool) for tool in dedup_tools],
        before_model_callback=constrain_output,
    )


__all__ = ["create_skill_domain_agent"]
