"""Shared factory for skill-backed domain AgentTools."""

from collections.abc import Sequence
from pathlib import Path
from typing import Any

from google.adk import skills
from google.adk.agents import Agent
from google.adk.tools.skill_toolset import SkillToolset

from app.agent.adk.model_factory import create_model
from app.agent.skills.local_skill_registry import LocalSkillRegistry
from app.agent.skills.skill_loader import SkillDescriptor
from app.generative_ui.instruction import compose_instruction

SKILLS_ROOT = Path(__file__).resolve().parents[1] / "skills"


def build_domain_skill_toolset(
    skill_codes: Sequence[str],
    additional_tools: Sequence[Any] = (),
) -> SkillToolset:
    """Build a SkillToolset scoped strictly to one domain's skills and tools."""
    descriptors: list[SkillDescriptor] = []
    for code in skill_codes:
        skill_dir = SKILLS_ROOT / code
        loaded_skill = skills.load_skill_from_dir(skill_dir)
        descriptors.append(
            SkillDescriptor(
                code=code,
                directory=skill_dir,
                frontmatter=loaded_skill.frontmatter,
            )
        )

    return SkillToolset(
        registry=LocalSkillRegistry(descriptors),
        additional_tools=list(additional_tools),
    )


def _load_domain_skill_instructions(skill_codes: Sequence[str]) -> str:
    """Load and concatenate SKILL.md instructions for a domain's skills."""
    sections: list[str] = []
    for code in skill_codes:
        skill_dir = SKILLS_ROOT / code
        loaded_skill = skills.load_skill_from_dir(skill_dir)
        body = (loaded_skill.instructions or "").strip()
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

    base_provider = compose_instruction(full_instruction)

    async def instruction_provider(context):
        text = await base_provider(context)
        if context.state.get("adaptive:branch_scope") == name:
            text += (
                f"\nĐây là nhánh {name} trong một yêu cầu nhiều domain. "
                "Chỉ xử lý phần thuộc nhiệm vụ của bạn. Nhánh khác xử lý các phần còn lại."
            )
        return text

    return Agent(
        name=name,
        model=create_model(),
        description=description,
        instruction=instruction_provider,
        tools=list(additional_tools),
    )


__all__ = ["build_domain_skill_toolset", "create_skill_domain_agent"]
