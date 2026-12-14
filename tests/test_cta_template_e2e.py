"""E2E and contract tests for CTA Governance, Action Registry, and A2UI Template Registry."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.agent.tools import lead_registration_tools
from app.api import agent_api
from app.core.tenant_context import TrustedTenantContext, resolve_direct_agent_context
from app.generative_ui.action_registry import action_registry
from app.generative_ui.catalog import load_catalog
from app.generative_ui.cta_governance import govern_response_blocks
from app.generative_ui.models import ClientCapabilities
from app.generative_ui.service import get_generative_ui_service
from app.generative_ui.template_registry import template_registry
from app.main import app


def _client_caps(components: list[str] | None = None) -> dict[str, Any]:
    return {
        "supportsA2ui": True,
        "supportedProtocolVersions": ["1.0"],
        "supportedCatalogIds": [load_catalog().catalog_id],
        "supportedComponentTypes": components or [],
    }


def _override_tenant(user_id: str = "user-1", token: str = "valid-jwt") -> None:
    app.dependency_overrides[resolve_direct_agent_context] = lambda: TrustedTenantContext(
        tenant_id="tenant-1",
        user_id=user_id,
        roles=["USER"],
        permissions=[],
        user_access_token=token,
        source="trusted-test",
    )


def test_startup_registry_links_and_template_contracts() -> None:
    template_registry.validate_all(action_registry)
    assert set(action_registry.action_ids()) == {
        "conversation.continue",
        "admission.open_trial_form",
        "admission.register_lead",
    }
    tpl = template_registry.require("admission.trial_registration_form", "1.0")
    assert tpl.submit_action == "admission.register_lead"
    field_names = {f.name: f for f in tpl.fields}
    assert field_names["fullName"].required is True
    assert field_names["phoneNumber"].required is True
    assert field_names["birthDate"].required is True
    assert field_names["email"].required is False


def test_eligibility_question_returns_ui_local_cta_and_bundled_template(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _override_tenant()

    async def fake_run_agent_once(**kwargs: Any) -> tuple[str, str]:
        return (
            "Bé 7 tuổi đủ điều kiện tham gia lớp Taekwondo thiếu nhi.",
            f"tenant-1:{kwargs['session_id']}",
        )

    monkeypatch.setattr(agent_api, "_run_agent_once", fake_run_agent_once)
    # Simulate ADMISSION_AGENT eligibility turn without LLM emitting CTA (tests REQUIRED fallback too)
    blocks, templates, _ = get_generative_ui_service().compile_govern_and_remember(
        "Bé 7 tuổi đủ điều kiện tham gia lớp Taekwondo thiếu nhi.",
        enabled=True,
        tenant_id="tenant-1",
        user_id="user-1",
        session_id="sess-elig",
        user_message="Bé 7 tuổi có học được không?",
        routing_targets=["ADMISSION_AGENT"],
        task_scores={"TASK_ADMISSION_TRIAL_REGISTRATION": 0.65},
        capabilities=ClientCapabilities.model_validate(_client_caps()),
    )
    assert any(b["type"] == "a2ui" for b in blocks)
    cta_btn = next(
        comp
        for b in blocks
        if b["type"] == "a2ui"
        for msg in b["messages"]
        for comp in msg["createSurface"]["components"]
        if comp["component"] == "action_button"
    )
    assert cta_btn["action"]["event"]["name"] == "admission.open_trial_form"
    assert cta_btn["action"]["event"]["context"]["actionKind"] == "UI_LOCAL"
    assert "admission.trial_registration_form@1.0" in templates
    app.dependency_overrides.clear()


def test_open_form_and_template_recovery_under_llm_503_429_timeout_and_restart(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _override_tenant()
    llm_calls = 0

    async def failing_llm(**kwargs: Any) -> tuple[str, str]:
        nonlocal llm_calls
        llm_calls += 1
        raise RuntimeError("503 Service Unavailable / 429 Too Many Requests / Timeout")

    monkeypatch.setattr(agent_api, "_run_agent_once", failing_llm)

    # Simulate BE-PY restart by clearing RAM SurfaceStore
    get_generative_ui_service().surfaces._records.clear()

    client = TestClient(app)
    # 1. Template recovery endpoint works with 0 LLM calls even after restart & LLM outage
    res = client.get(
        "/api/v1/agent/a2ui/templates/admission.trial_registration_form",
        headers={"X-Tenant-Id": "tenant-1"},
    )
    assert res.status_code == 200
    body = res.json()
    assert body["templateId"] == "admission.trial_registration_form"
    assert body["submitAction"] == "admission.register_lead"
    assert body["surface"]["createSurface"]["components"][0]["component"] == "form"
    assert llm_calls == 0

    # 2. Unknown template returns 404 safely
    res_404 = client.get(
        "/api/v1/agent/a2ui/templates/unknown.template",
        headers={"X-Tenant-Id": "tenant-1"},
    )
    assert res_404.status_code == 404
    app.dependency_overrides.clear()


def test_cta_governance_strips_invalid_action_deduplicates_and_suppresses() -> None:
    catalog_id = load_catalog().catalog_id
    # Invalid action + duplicate CTAs across multi-agent branches
    raw_blocks = [
        {"type": "markdown", "text": "Thông tin lớp thiếu nhi."},
        {
            "type": "a2ui",
            "messages": [
                {
                    "version": "1.0",
                    "createSurface": {
                        "surfaceId": "s1",
                        "catalogId": catalog_id,
                        "components": [
                            {
                                "id": "root",
                                "component": "action_button",
                                "label": "Hack",
                                "action": {"event": {"name": "admin.delete_all", "context": {}}},
                            }
                        ],
                        "dataModel": {},
                    },
                }
            ],
        },
        {
            "type": "a2ui",
            "messages": [
                {
                    "version": "1.0",
                    "createSurface": {
                        "surfaceId": "s2",
                        "catalogId": catalog_id,
                        "components": [
                            {
                                "id": "root",
                                "component": "action_button",
                                "label": "Tập thử miễn phí",
                                "action": {
                                    "event": {
                                        "name": "conversation.continue",
                                        "context": {"intent": "Tôi muốn đăng ký tập thử"},
                                    }
                                },
                            }
                        ],
                        "dataModel": {},
                    },
                }
            ],
        },
        {
            "type": "a2ui",
            "messages": [
                {
                    "version": "1.0",
                    "createSurface": {
                        "surfaceId": "s3",
                        "catalogId": catalog_id,
                        "components": [
                            {
                                "id": "root",
                                "component": "action_button",
                                "label": "Đăng ký tập thử",
                                "action": {
                                    "event": {
                                        "name": "admission.open_trial_form",
                                        "context": {},
                                    }
                                },
                            }
                        ],
                        "dataModel": {},
                    },
                }
            ],
        },
    ]

    governed = govern_response_blocks(
        blocks=raw_blocks,
        user_message="Cho mình hỏi học phí và lịch tập",
        routing_targets=["TUITION_AGENT", "ADMISSION_AGENT"],
        task_scores={},
        capabilities=ClientCapabilities.model_validate(_client_caps()),
        a2ui_enabled=True,
    )
    a2ui_blocks = [b for b in governed.blocks if b["type"] == "a2ui"]
    # Only 1 deduplicated CTA survives, upgraded to UI_LOCAL, and unverified "miễn phí" normalized
    assert len(a2ui_blocks) == 1
    btn = a2ui_blocks[0]["messages"][0]["createSurface"]["components"][0]
    assert btn["action"]["event"]["name"] == "admission.open_trial_form"
    assert btn["label"] == "Đăng ký tập thử"
    assert "admission.trial_registration_form@1.0" in governed.templates

    # Refusal suppresses CTA
    suppressed = govern_response_blocks(
        blocks=raw_blocks,
        user_message="Thôi tôi không muốn đăng ký đâu",
        routing_targets=["ADMISSION_AGENT"],
        task_scores={"TASK_ADMISSION_TRIAL_REGISTRATION": 0.9},
        capabilities=ClientCapabilities.model_validate(_client_caps()),
        a2ui_enabled=True,
    )
    assert suppressed.decision.level == "SUPPRESSED"
    assert not any(b["type"] == "a2ui" for b in suppressed.blocks)


def test_submit_form_under_llm_outage_idempotency_validation_and_guest_auth(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    java_calls = 0

    async def fake_java_create(self: Any, payload: Any) -> dict[str, Any]:
        nonlocal java_calls
        java_calls += 1
        return {
            "status": "REGISTERED",
            "code": "LEAD_REGISTERED",
            "message": "Thông tin ghi danh đã được ghi nhận.",
            "leadId": "lead-123",
        }

    async def failing_llm(**kwargs: Any) -> tuple[str, str]:
        raise RuntimeError("429 Rate Limit")

    monkeypatch.setattr(lead_registration_tools.JavaLeadClient, "create", fake_java_create)
    monkeypatch.setattr(agent_api, "_run_agent_once", failing_llm)

    get_generative_ui_service().business_idempotency._entries.clear()
    _override_tenant(user_id="user-1", token="valid-jwt")
    client = TestClient(app)

    submit_body = {
        "version": "1.0",
        "sessionId": "sess-1",
        "conversationId": "conv-1",
        "eventId": "evt-idempotent-1",
        "capabilities": _client_caps(),
        "action": {
            "name": "admission.register_lead",
            "surfaceId": "tpl_admission.trial_registration_form_1.0",
            "sourceComponentId": "root",
            "timestamp": "2026-12-11T10:00:00Z",
            "context": {
                "eventType": "submit",
                "value": {
                    "fullName": "Nguyễn Minh An",
                    "phoneNumber": "0912345678",
                    "birthDate": "2018-05-10",
                },
            },
        },
    }

    # 1. Valid submit succeeds with 0 LLM calls
    res1 = client.post("/api/v1/agent/actions", json=submit_body)
    assert res1.status_code == 200
    assert res1.json()["actionResult"]["completed"] is True
    assert java_calls == 1

    # 2. Duplicate submit with same eventId is idempotent (Java not called twice)
    res2 = client.post("/api/v1/agent/actions", json=submit_body)
    assert res2.status_code == 200
    assert res2.json()["actionResult"]["completed"] is True
    assert java_calls == 1

    # 3. Invalid payload returns 422 with fieldErrors
    bad_body = json.loads(json.dumps(submit_body))
    bad_body["eventId"] = "evt-bad-1"
    bad_body["action"]["context"]["value"]["birthDate"] = "2099-01-01"
    res_bad = client.post("/api/v1/agent/actions", json=bad_body)
    assert res_bad.status_code == 422
    assert "fieldErrors" in res_bad.json()["detail"]

    # 4. Forged action ID rejected
    forged = json.loads(json.dumps(submit_body))
    forged["action"]["name"] = "admission.hack"
    assert client.post("/api/v1/agent/actions", json=forged).status_code == 422

    # 5. Guest without user_access_token rejected with 401
    _override_tenant(user_id="guest-1", token="")
    guest_body = json.loads(json.dumps(submit_body))
    guest_body["eventId"] = "evt-guest-1"
    assert client.post("/api/v1/agent/actions", json=guest_body).status_code == 401

    app.dependency_overrides.clear()


def test_client_without_a2ui_or_missing_component_falls_back_cleanly() -> None:
    governed = govern_response_blocks(
        blocks=[{"type": "markdown", "text": "Bé 7 tuổi đủ điều kiện học thử."}],
        user_message="Bé 7 tuổi có học thử được không?",
        routing_targets=["ADMISSION_AGENT"],
        task_scores={"TASK_ADMISSION_TRIAL_REGISTRATION": 0.9},
        capabilities=ClientCapabilities.model_validate(
            _client_caps(components=["markdown"])  # missing action_button / form
        ),
        a2ui_enabled=True,
    )
    assert not any(b["type"] == "a2ui" for b in governed.blocks)
    assert governed.templates == {}
