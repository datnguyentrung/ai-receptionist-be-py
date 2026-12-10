"""Admission definitions; business contracts stay owned by the existing Lead tool."""
from typing import Any

from app.agent.tools.lead_registration_tools import TbotLeadInput, register_lead
from app.generative_ui.action_registry import ActionDefinition, action_registry
from app.generative_ui.presentation.models import FormPresentationPlan
from .contracts import InteractionDefinition, InteractionRegistry
from app.agent.orchestration.intent_entity_resolver import normalize_vi


def registration_requested(messages: list[str]) -> bool:
    text = normalize_vi(messages[-1]) if messages else ""
    if not any(term in text for term in ("dang ky", "ghi danh", "muon hoc thu", "cho con hoc thu")):
        return False
    return not any(term in text for term in ("quy trinh", "thu tuc", "nhu the nao", "mien phi", "mat phi", "bao nhieu", "muon biet", "khong muon", "huy", "dung dang ky"))


def registration_plan(context: dict[str, Any]) -> FormPresentationPlan:
    properties = TbotLeadInput.model_json_schema()["properties"]
    required = set(TbotLeadInput.model_json_schema()["required"])
    fields = []
    for key, label, component in (
        ("fullName", "Họ và tên", "text_input"),
        ("phoneNumber", "Số điện thoại", "phone_input"),
        ("birthDate", "Ngày sinh", "date_picker"),
        ("email", "Email", "email_input"),
        ("note", "Ghi chú", "textarea"),
    ):
        if key in properties:
            prefill = context.get("prefill", {})
            value = prefill.get(key) if isinstance(prefill, dict) else None
            fields.append({"fieldKey": key, "label": label, "component": component,
                           "required": key in required,
                           "defaultValue": value if isinstance(value, str) and len(value) <= 1000 else None})
    return FormPresentationPlan.model_validate({
        "component": "form", "title": "Đăng ký tư vấn / học thử",
        "description": "Gửi thông tin để trung tâm liên hệ. Việc gửi chưa xác nhận lịch học thử.",
        "fields": fields,
        "submitAction": {"actionRef": "admission.registration.submit", "label": "Gửi đăng ký"},
        "actions": [{"actionRef": "interaction.dismiss", "label": "Để lần sau"}],
    })


def cta_plan(context: dict[str, Any]) -> FormPresentationPlan:
    # A neutral label remains true regardless of tenant pricing. Never infer free trials.
    return FormPresentationPlan.model_validate({
        "component": "cta_card", "title": "Bạn muốn đăng ký học thử?",
        "description": "Điền thông tin để trung tâm tư vấn và xác nhận chính sách áp dụng.",
        "submitAction": {"actionRef": "admission.registration.open", "label": "Tập thử miễn phí"},
    })


async def submit_lead(payload: dict[str, Any]) -> dict[str, Any]:
    value = TbotLeadInput.model_validate(payload)
    result = await register_lead(
        full_name=value.fullName, phone_number=value.phoneNumber,
        birth_date=value.birthDate.isoformat(), email=value.email or "",
        acquisition_source=value.acquisitionSource or "",
        marketing_content_id=str(value.marketingContentId or ""),
        referral_journey_token=value.referralJourneyToken or "", note=value.note or "",
        confirmed=True,
    )
    return {"success": result.get("status") == "REGISTERED", "message": result["message"]}


registry = InteractionRegistry((
    InteractionDefinition(
        "admission.trial_registration_cta", "ADMISSION_AGENT", ("trial-consultation",),
        "Chủ động đề xuất CTA này ngay sau khi search_trial_policy trả chính sách học thử có căn cứ (không cần đợi người dùng chủ động đòi đăng ký); không lặp CTA. Không nói miễn phí khi nguồn chưa xác nhận.",
        cta_plan, evidence_tool="search_trial_policy", exclusive_group="registration",
        open_target="admission.trial_registration_form",
        cooldown_seconds=300,
        authenticated=True, permission="LEAD_CREATE", feature="marketing-enrollment",
    ),
    InteractionDefinition(
        "admission.trial_registration_form", "ADMISSION_AGENT", ("trial-consultation",),
        "Khi người dùng chủ động muốn đăng ký: đề xuất ID này ngay. Form tự thu thập họ tên, số điện thoại, ngày sinh; không hỏi các trường đó bằng text và không cần tra cứu trước chỉ để mở form. Không mở khi người dùng chỉ hỏi chính sách.",
        registration_plan, authenticated=True, permission="LEAD_CREATE",
        exclusive_group="registration", input_schema=TbotLeadInput,
        feature="marketing-enrollment",
        usage_check=registration_requested,
    ),
))

for action in (
    ActionDefinition("admission.registration.open", "UI_LOCAL", auth_policy="public"),
    ActionDefinition("admission.registration.submit", "BUSINESS_ACTION", payload_schema=TbotLeadInput,
                     confirmation_required=True, handler=submit_lead),
):
    action_registry.register(action)
