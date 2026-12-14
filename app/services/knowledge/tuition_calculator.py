"""Deterministic Tuition Calculator combining Java TrainingPlan prices with Layer 2 DiscountRules."""

from datetime import date
from decimal import Decimal, ROUND_HALF_UP

from app.schemas.knowledge.discount import (
    AppliedDiscountItem,
    DiscountRuleFormRequest,
    DiscountType,
    TuitionCalculationResult,
)


def calculate_tuition_deterministic(
    *,
    package_name: str,
    unit_price: float,
    months: int = 1,
    student_count: int = 1,
    discount_code: str = "",
    discount_rules: list[DiscountRuleFormRequest] | None = None,
    plan_id: str | None = None,
    today: date | None = None,
    price_basis: str = "MONTH",
) -> TuitionCalculationResult:
    """Compute tuition deterministically from structured Java price + Layer 2 DiscountRules."""
    current_day = today or date.today()
    effective_months = max(1, months)
    effective_students = max(1, student_count)
    if price_basis not in {"MONTH", "PLAN"}:
        raise ValueError("Unsupported price basis")
    price = Decimal(str(unit_price))
    if not price.is_finite() or price < 0:
        raise ValueError("Price must be a finite nonnegative amount")
    subtotal = (price * (effective_months if price_basis == "MONTH" else 1) * effective_students).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

    normalized_code = discount_code.strip().casefold()
    eligible: list[DiscountRuleFormRequest] = []
    for rule in discount_rules or []:
        if rule.valid_from and current_day < rule.valid_from:
            continue
        if rule.valid_to and current_day > rule.valid_to:
            continue
        if effective_months < rule.min_months or effective_students < rule.min_students:
            continue
        # No verified branch selection is available in this advisory tool.
        if rule.branch_ids:
            continue
        if rule.applicable_plan_ids:
            if not plan_id or str(plan_id) not in {str(pid) for pid in rule.applicable_plan_ids}:
                continue
        if rule.promo_code:
            if not normalized_code or rule.promo_code.strip().casefold() != normalized_code:
                continue
        eligible.append(rule)

    eligible.sort(key=lambda r: (r.priority, r.rule_code or ""))
    remaining = subtotal
    applied: list[AppliedDiscountItem] = []

    for rule in eligible:
        if applied and not rule.stackable:
            continue
        if rule.discount_type == DiscountType.PERCENTAGE:
            saved = (remaining * Decimal(str(rule.discount_value)) / 100).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        else:
            saved = min(remaining, Decimal(str(rule.discount_value))).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        if saved <= 0:
            continue
        remaining = max(Decimal("0"), remaining - saved).quantize(Decimal("0.01"))
        applied.append(
            AppliedDiscountItem(
                rule_code=rule.rule_code or "",
                name=rule.name,
                discount_type=rule.discount_type,
                discount_value=rule.discount_value,
                amount_saved=saved,
            )
        )
        if not rule.stackable:
            break

    total_discount = round(subtotal - remaining, 2)
    return TuitionCalculationResult(
        package_name=package_name,
        plan_id=plan_id,
        months=effective_months,
        student_count=effective_students,
        unit_price=unit_price,
        subtotal=subtotal,
        total_discount=total_discount,
        final_total=remaining,
        applied_discounts=applied,
    )


__all__ = ["calculate_tuition_deterministic"]
