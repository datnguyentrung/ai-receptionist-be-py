from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone
from time import monotonic

import pytest
from pydantic import ValidationError

from app.core.tenant_context import TrustedTenantContext
from app.generative_ui.interactions.admission import registry
from app.generative_ui.interactions.contracts import DomainUiOutput
from app.generative_ui.interactions.instruction import interaction_instruction
from app.generative_ui.interactions.runtime import InteractionRuntime, consume_domain_output
from app.generative_ui.invocation_context import PresentationInvocationContext, presentation_invocation_scope
from app.generative_ui.models import ClientCapabilities, RendererAction
from app.generative_ui.service import GenerativeUiService
from app.generative_ui.validator import A2uiValidationFailure, validate_a2ui_messages


def context(tenant="tenant-a", user="user-a", permissions=("LEAD_CREATE",)):
    return TrustedTenantContext(tenant_id=tenant, user_id=user, permissions=permissions,
                                user_access_token="test", source="java-verified", enabled_features=("marketing-enrollment",))


def invocation(ctx=None):
    ctx = ctx or context()
    value = PresentationInvocationContext(ctx.tenant_id, ctx.user_id, "session", "request", True, ClientCapabilities())
    value.trusted_context = ctx
    return value


async def open_form(service, inv, ctx):
    blocks = await service.interactions.render("admission.trial_registration_form", inv, ctx)
    assert blocks
    surface = blocks[0]["messages"][0]["createSurface"]
    component = next(c for c in surface["components"] if c["component"] == "form")
    return surface, component


def action(surface, component, value, name=None):
    return RendererAction(name=name or component["action"]["event"]["name"],
        surfaceId=surface["surfaceId"], sourceComponentId=component["id"],
        timestamp=datetime.now(timezone.utc), context={"value": value})


def authorize(service, inv, ctx, event, event_id="event-1"):
    return service.surfaces.authorize(tenant_id=ctx.tenant_id, user_id=ctx.user_id,
        session_id=inv.session_id, surface_id=event.surface_id, component_id=event.source_component_id,
        action_name=event.name, event_id=event_id)[0]


@pytest.mark.asyncio
async def test_form_compiles_without_dataset_and_confirmation_executes_once(monkeypatch):
    service, inv, ctx = GenerativeUiService(), invocation(), context()
    surface, component = await open_form(service, inv, ctx)
    validate_a2ui_messages([{"version": "1.0", "createSurface": surface}])
    payload = {"fullName": "Test User", "phoneNumber": "0912345678", "birthDate": "2015-01-01"}
    event = action(surface, component, payload)
    record = authorize(service, inv, ctx, event)
    calls = []
    async def submit(**kwargs):
        calls.append(kwargs)
        return {"status": "REGISTERED", "message": "Đã ghi nhận Lead"}
    monkeypatch.setattr("app.generative_ui.interactions.admission.register_lead", submit)
    blocks, message = await service.interactions.dispatch(record, event, inv, ctx)
    assert not calls and message is None
    confirmation = blocks[0]["messages"][0]["createSurface"]
    confirm = next(c for c in confirmation["components"] if c["component"] == "confirmation")
    confirm_event = action(confirmation, confirm, True)
    confirmed = authorize(service, inv, ctx, confirm_event)
    result, _ = await service.interactions.dispatch(confirmed, confirm_event, inv, ctx)
    assert result[0]["text"] == "Đã ghi nhận Lead" and len(calls) == 1
    assert confirmed.interaction["status"] == "COMPLETED"
    assert "pending" not in confirmed.interaction
    with pytest.raises(ValueError, match="completed"):
        await service.interactions.dispatch(confirmed, confirm_event, inv, ctx)


@pytest.mark.asyncio
@pytest.mark.parametrize("payload", [
    {}, {"fullName": "A", "phoneNumber": "invalid", "birthDate": "2015-01-01"},
    {"fullName": "A", "phoneNumber": "0912345678", "birthDate": "2999-01-01"},
])
async def test_invalid_inputs_keep_form_active(payload):
    service, inv, ctx = GenerativeUiService(), invocation(), context()
    surface, component = await open_form(service, inv, ctx)
    event = action(surface, component, payload)
    record = authorize(service, inv, ctx, event)
    with pytest.raises(ValidationError):
        await service.interactions.dispatch(record, event, inv, ctx)
    assert record.interaction["status"] == "ACTIVE"


@pytest.mark.asyncio
async def test_owner_scope_permission_expiration_and_spoofing():
    service, inv, ctx = GenerativeUiService(), invocation(), context()
    with pytest.raises(PermissionError):
        await service.interactions.render("admission.trial_registration_form", inv, context(permissions=()))
    with pytest.raises(PermissionError):
        await service.interactions.render("admission.trial_registration_form", inv, ctx,
            domain="TUITION_AGENT", skills=("trial-consultation",))
    surface, component = await open_form(service, inv, ctx)
    event = action(surface, component, {})
    for other in (context(tenant="tenant-b"), context(user="user-b")):
        with pytest.raises(A2uiValidationFailure):
            authorize(service, inv, other, event)
    with pytest.raises(A2uiValidationFailure):
        authorize(service, inv, ctx, action(surface, component, {}, "unregistered.write"))
    record = authorize(service, inv, ctx, event)
    record.interaction["expires"] = monotonic() - 1
    with pytest.raises(ValueError, match="expired"):
        await service.interactions.dispatch(record, event, inv, ctx)


@pytest.mark.asyncio
async def test_no_duplicate_forms_and_dismissal():
    service, inv, ctx = GenerativeUiService(), invocation(), context()
    surface, _ = await open_form(service, inv, ctx)
    assert await service.interactions.render("admission.trial_registration_form", inv, ctx) == []
    cancel = next(c for c in surface["components"] if c["component"] == "action_button")
    event = action(surface, cancel, None)
    record = authorize(service, inv, ctx, event)
    await service.interactions.dispatch(record, event, inv, ctx)
    assert record.interaction["status"] == "DISMISSED"
    await open_form(service, inv, ctx)


@pytest.mark.asyncio
async def test_adaptive_renders_without_dataset_and_rejects_business_actions():
    service, inv = GenerativeUiService(), invocation()
    inv.interaction_scopes["TRAINING_AGENT"] = ("class-information",)
    output = {"answer": "Bạn muốn tập lúc nào?", "adaptiveInteraction": {
        "component": "quick_replies", "options": [{"value": "Tối", "label": "Tối"}],
        "submitAction": {"actionRef": "conversation.respond", "label": "Chọn"}}}
    assert consume_domain_output(json.dumps(output), "TRAINING_AGENT", inv) == output["answer"]
    async with presentation_invocation_scope(inv):
        blocks, _ = await service.assemble_response(output["answer"], enabled=True,
            tenant_id="tenant-a", user_id="user-a", session_id="session")
        assert any(b["type"] == "a2ui" for b in blocks)
    plan = DomainUiOutput.model_validate(output).adaptive_interaction
    plan.submit_action.action_ref = "admission.registration.submit"
    with pytest.raises(ValueError):
        InteractionRuntime._validate_adaptive(plan)


def test_scoped_prompt_and_plain_text_compatibility():
    assert "admission.trial_registration_form" not in interaction_instruction("ADMISSION_AGENT", ("admission-consultation",))
    assert "admission.trial_registration_form" in interaction_instruction("ADMISSION_AGENT", ("trial-consultation",))
    inv = invocation()
    assert consume_domain_output("Xin chào", "CHATCHIT_AGENT", inv) == "Xin chào"


@pytest.mark.asyncio
async def test_cta_requires_real_tool_evidence():
    service, inv, ctx = GenerativeUiService(), invocation(), context()
    with pytest.raises(PermissionError, match="evidence"):
        await service.interactions.render("admission.trial_registration_cta", inv, ctx)


@pytest.mark.asyncio
async def test_tenant_disable_and_feature_availability(monkeypatch):
    from app.core.config import settings
    service, inv, ctx = GenerativeUiService(), invocation(), context()
    with pytest.raises(PermissionError, match="Feature"):
        await service.interactions.render("admission.trial_registration_form", inv,
            ctx.model_copy(update={"enabled_features": ()}))
    monkeypatch.setattr(settings, "A2UI_INTERACTION_TENANT_CONFIG", {ctx.tenant_id: {"enabled": False}})
    with pytest.raises(PermissionError, match="disabled"):
        await service.interactions.render("admission.trial_registration_form", inv, ctx)


@pytest.mark.asyncio
async def test_usage_and_prefill_grounding():
    service, inv, ctx = GenerativeUiService(), invocation(), context()
    inv.user_messages = ["Học thử có miễn phí không?"]
    with pytest.raises(PermissionError, match="usage"):
        await service.interactions.render("admission.trial_registration_form", inv, ctx,
            domain="ADMISSION_AGENT", skills=("trial-consultation",))
    inv.user_messages = ["Tôi muốn đăng ký học thử, họ tên Test User"]
    blocks = await service.interactions.render("admission.trial_registration_form", inv, ctx,
        domain="ADMISSION_AGENT", skills=("trial-consultation",),
        context={"prefill": {"fullName": "Test User", "phoneNumber": "0912345678"}})
    data = blocks[0]["messages"][0]["createSurface"]["dataModel"]["form"]
    assert data["fullName"] == "Test User" and data["phoneNumber"] is None


@pytest.mark.asyncio
async def test_snapshot_dismissal_and_tenant_isolation():
    service, inv, ctx = GenerativeUiService(), invocation(), context()
    await open_form(service, inv, ctx)
    assert not service.surfaces.interaction_snapshot(("tenant-b", ctx.user_id, inv.session_id), service.catalog_id)
    owner = (ctx.tenant_id, ctx.user_id, inv.session_id)
    assert service.surfaces.interaction_snapshot(owner, service.catalog_id)[0]["status"] == "ACTIVE"
    service.surfaces.dismiss_owned(owner)
    assert service.surfaces.interaction_snapshot(owner, service.catalog_id)[0]["messages"] == []


@pytest.mark.asyncio
async def test_failed_business_action_can_retry_with_same_confirmed_payload(monkeypatch):
    service, inv, ctx = GenerativeUiService(), invocation(), context()
    inv.referral_journey_token = "signed-test-journey"
    surface, component = await open_form(service, inv, ctx)
    event = action(surface, component, {"fullName": "Test User", "phoneNumber": "0912345678", "birthDate": "2015-01-01"})
    record = authorize(service, inv, ctx, event)
    blocks, _ = await service.interactions.dispatch(record, event, inv, ctx)
    confirmation = blocks[0]["messages"][0]["createSurface"]
    component = next(c for c in confirmation["components"] if c["component"] == "confirmation")
    event = action(confirmation, component, True)
    record = authorize(service, inv, ctx, event)
    calls = []
    async def submit(**kwargs):
        calls.append(kwargs)
        return {"status": "FAILED" if len(calls) == 1 else "REGISTERED", "message": "Thử lại"}
    monkeypatch.setattr("app.generative_ui.interactions.admission.register_lead", submit)
    with pytest.raises(ValueError):
        await service.interactions.dispatch(record, event, inv, ctx)
    assert record.interaction["status"] == "FAILED"
    await service.interactions.dispatch(record, event, inv, ctx)
    assert record.interaction["status"] == "COMPLETED"
    assert all(call["referral_journey_token"] == "signed-test-journey" for call in calls)
