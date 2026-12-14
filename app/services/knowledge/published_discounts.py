"""Read only published public structured rules, never infer a discount from LLM passages."""
from datetime import date

from pydantic import ValidationError
from sqlalchemy import or_, select

from app.db.session import AsyncSessionLocal
from app.models.knowledge_governance import KnowledgeGovernanceItem
from app.schemas.knowledge.discount import DiscountRuleFormRequest


async def published_discount_rules(tenant_id: str) -> list[DiscountRuleFormRequest]:
    if not tenant_id.strip():
        raise ValueError("A trusted tenant is required")
    today = date.today()
    stmt = select(KnowledgeGovernanceItem).where(
        KnowledgeGovernanceItem.tenant_id == tenant_id,
        KnowledgeGovernanceItem.form_type == "discount-rule",
        KnowledgeGovernanceItem.scope_key == "tuition_and_discount",
        KnowledgeGovernanceItem.status == "PUBLISHED",
        KnowledgeGovernanceItem.visibility == "PUBLIC",
        or_(KnowledgeGovernanceItem.effective_from.is_(None), KnowledgeGovernanceItem.effective_from <= today),
        or_(KnowledgeGovernanceItem.effective_to.is_(None), KnowledgeGovernanceItem.effective_to >= today),
    )
    async with AsyncSessionLocal() as session:
        rows = (await session.scalars(stmt)).all()
    rules = []
    for row in rows:
        payload = row.structured_payload or {}
        if payload.get("tenant_id", tenant_id) != tenant_id:
            continue
        try:
            rule = DiscountRuleFormRequest.model_validate({**payload, "tenant_id": tenant_id})
        except ValidationError:
            continue
        if rule.rule_code:
            rules.append(rule)
    return rules
