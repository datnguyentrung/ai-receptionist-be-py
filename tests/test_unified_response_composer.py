"""Verification tests for Unified Response Composer, Semantic Presentation Plan, and Deterministic A2UI Compiler."""

from __future__ import annotations

import asyncio
import json

import pytest

from app.agent.orchestration.execution_budget import BudgetLimits, ExecutionBudget
from app.agent.orchestration.response_composer import (
    ComposerInput,
    ComposerResult,
    DomainBranchResult,
    UnifiedResponseComposer,
)
from app.generative_ui.action_registry import ActionDefinition, ActionRegistry
from app.generative_ui.catalog import load_catalog
from app.generative_ui.contracts import RenderRequest
from app.generative_ui.invocation_context import (
    PresentationInvocationContext,
    presentation_invocation_scope,
)
from app.generative_ui.models import A2uiChatResponse, ClientCapabilities
from app.generative_ui.orchestrator import PresentationOrchestrator
from app.generative_ui.presentation.compiler import A2UICompiler, CompilationContext
from app.generative_ui.presentation.dataset_registry import DatasetRegistry
from app.generative_ui.presentation.models import (
    ComposerPresentationMode,
    PresentationStatus,
    TablePresentationPlan,
)
from app.generative_ui.presentation.validator import PresentationValidator
from app.generative_ui.presentation_policy import evaluate_presentation_eligibility
from app.generative_ui.service import GenerativeUiService

_TUITION_FIXTURE = [
    {
        "trainingPlanId": "internal-uuid-1",
        "level": "BASIC",
        "durationMonths": 1,
        "includedSessionCount": 8,
        "finalPrice": 450000,
        "status": "ACTIVE",
    },
    {
        "trainingPlanId": "internal-uuid-2",
        "level": "BASIC",
        "durationMonths": 3,
        "includedSessionCount": 24,
        "finalPrice": 1200000,
        "status": "ACTIVE",
    },
]


def _make_invocation(
    *,
    a2ui_enabled: bool = True,
    preference: str = "AUTO",
) -> PresentationInvocationContext:
    return PresentationInvocationContext(
        tenant_id="tenant-a",
        user_id="user-a",
        session_id="tenant-a:session-a",
        invocation_id="req_test_01",
        a2ui_enabled=a2ui_enabled,
        capabilities=ClientCapabilities(
            supportsA2ui=True,
            supportedProtocolVersions=["1.0"],
            supportedCatalogIds=[load_catalog().catalog_id],
        ),
        preference=preference,  # type: ignore[arg-type]
    )


def test_execution_budget_reserves_final_response_slot_under_concurrency() -> None:
    async def _run() -> None:
        budget = ExecutionBudget(BudgetLimits(max_llm_calls=6), tenant_id="t1")
        assert await budget.reserve("final_response", calls=1) is True
        assert budget.available_unreserved_calls() == 5

        results = await asyncio.gather(
            *(budget.acquire_llm_call(f"AGENT_{i}") for i in range(7))
        )
        allowed_count = sum(1 for ok, _ in results if ok)
        assert allowed_count == 5
        assert budget.used_calls == 5
        assert budget.reserved_calls == 1

        # Reserved final composition slot still succeeds
        ok_final, reason = await budget.acquire_llm_call(
            "response_composition", reservation="final_response"
        )
        assert ok_final is True and reason is None
        assert budget.used_calls == 6
        assert budget.reserved_calls == 0

    asyncio.run(_run())


def test_e2e_tuition_table_unified_composer_and_deterministic_compiler() -> None:
    async def _run() -> None:
        invocation = _make_invocation()
        descriptor = await invocation.register_data(
            source_tool="search_tuition_packages",
            entity_type="TRAINING_PLAN",
            branch_id="TUITION_AGENT",
            full_data={"resources": {"trainingPlans": _TUITION_FIXTURE}},
            compact_preview={"count": 2},
        )
        datasets = invocation.dataset_registry.list_available_datasets()
        assert len(datasets) == 1
        assert datasets[0]["datasetRef"] == descriptor.data_ref

        # Raw technical ID must not be exposed as displayable field
        field_paths = {f["path"] for f in datasets[0]["fields"]}
        assert "trainingPlanId" not in field_paths
        assert {"level", "durationMonths", "includedSessionCount", "finalPrice"} <= field_paths

        eligibility = evaluate_presentation_eligibility(
            a2ui_enabled=True,
            preference="AUTO",
            client_capabilities=invocation.capabilities,
            available_dataset_refs=[descriptor.data_ref],
        )

        composer_json = {
            "presentationMode": "UI",
            "fullTextAnswer": (
                "Lớp Cơ bản hiện có gói 1 tháng gồm 8 buổi với học phí 450.000 đồng, "
                "và gói 3 tháng gồm 24 buổi với học phí 1.200.000 đồng."
            ),
            "supplementaryText": "Anh/chị có thể tham khảo hai gói tập hiện tại trong bảng học phí dưới đây.",
            "presentationPlan": {
                "component": "data_table",
                "title": "Bảng học phí",
                "datasetRef": descriptor.data_ref,
                "columns": [
                    {
                        "sourcePath": "level",
                        "label": "Trình độ",
                        "displayValues": [
                            {"sourceValue": "BASIC", "displayLabel": "Cơ bản"}
                        ],
                    },
                    {
                        "sourcePath": "durationMonths",
                        "label": "Thời hạn",
                        "formatter": {"type": "integer", "suffix": " tháng"},
                    },
                    {
                        "sourcePath": "includedSessionCount",
                        "label": "Số buổi",
                        "formatter": {"type": "integer"},
                        "alignment": "end",
                    },
                    {
                        "sourcePath": "finalPrice",
                        "label": "Học phí",
                        "formatter": {"type": "currency", "currency": "VND"},
                        "alignment": "end",
                    },
                ],
            },
        }

        class _StubComposer(UnifiedResponseComposer):
            def __init__(self) -> None:
                super().__init__(model_name="stub")
                self.calls = 0

            async def _invoke_model(self, *, context, deadline):
                self.calls += 1
                return json.dumps(composer_json, ensure_ascii=False), 120, 80, 0, 0

        budget = ExecutionBudget(BudgetLimits(max_llm_calls=6), tenant_id="tenant-a")
        await budget.reserve("final_response", calls=1)

        composer = _StubComposer()
        comp_result = await composer.compose(
            ComposerInput(
                userMessage="Cho mình xem bảng học phí các gói tập hiện tại.",
                domainResults=[
                    DomainBranchResult(
                        agentId="TUITION_AGENT",
                        status="SUCCESS",
                        content="Đã lấy được 2 gói tập.",
                    )
                ],
                datasets=datasets,
                presentationEligibility=eligibility,
            ),
            budget=budget,
        )
        assert composer.calls == 1
        assert comp_result.status == PresentationStatus.SUCCESS
        assert comp_result.should_render_ui()

        service = GenerativeUiService()
        async with presentation_invocation_scope(invocation):
            blocks, fallback = await service.assemble_composed_response(
                comp_result,
                invocation=invocation,
                enabled=True,
                tenant_id=invocation.tenant_id,
                user_id=invocation.user_id,
                session_id=invocation.session_id,
            )

        assert fallback is False
        assert [b["type"] for b in blocks] == ["markdown", "a2ui"]
        assert "bảng học phí dưới đây" in blocks[0]["text"]
        assert "450.000 đồng" not in blocks[0]["text"]  # No duplicated data

        surface = blocks[1]["messages"][0]["createSurface"]
        table_comp = next(
            c for c in surface["components"] if c["component"] == "data_table"
        )
        assert [col["label"] for col in table_comp["columns"]] == [
            "Trình độ",
            "Thời hạn",
            "Số buổi",
            "Học phí",
        ]
        assert table_comp["rows"] == [
            {
                "level": "Cơ bản",
                "durationMonths": "1 tháng",
                "includedSessionCount": "8",
                "finalPrice": "450.000 ₫",
            },
            {
                "level": "Cơ bản",
                "durationMonths": "3 tháng",
                "includedSessionCount": "24",
                "finalPrice": "1.200.000 ₫",
            },
        ]
        # Raw values preserved in dataModel
        assert surface["dataModel"]["rawRows"][0]["finalPrice"] == 450000
        assert surface["dataModel"]["rawRows"][0]["level"] == "BASIC"

        # API response contract compatibility
        api_resp = A2uiChatResponse(
            messageId="msg_1",
            conversationId="conv_1",
            sessionId=invocation.session_id,
            requestId=invocation.invocation_id,
            catalogId=service.catalog_id,
            catalogHash=service.catalog_hash,
            content=blocks,  # type: ignore[arg-type]
            fallbackUsed=fallback,
        )
        assert api_resp.schema_version == "1.0"

    asyncio.run(_run())


def test_validator_rejects_foreign_dataset_internal_field_and_unmapped_enum() -> None:
    registry = DatasetRegistry(request_id="req_1", tenant_id="t1")
    ds_id = registry.register(source="search_tuition_packages", records=_TUITION_FIXTURE)
    eligibility = evaluate_presentation_eligibility(
        a2ui_enabled=True,
        preference="AUTO",
        available_dataset_refs=[ds_id],
    )
    validator = PresentationValidator()

    # 1. Internal field rejected
    bad_field_plan = TablePresentationPlan(
        component="data_table",
        datasetRef=ds_id,
        columns=[{"sourcePath": "trainingPlanId", "label": "ID"}],  # type: ignore[list-item]
    )
    res1 = validator.validate(
        bad_field_plan,
        registry=registry,
        eligibility=eligibility,
        tenant_id="t1",
        request_id="req_1",
    )
    assert res1.valid is False
    assert any(i.code == "FIELD_NOT_DISPLAYABLE" for i in res1.issues)

    # 2. Unmapped technical enum rejected
    unmapped_enum_plan = TablePresentationPlan(
        component="data_table",
        datasetRef=ds_id,
        columns=[{"sourcePath": "level", "label": "Trình độ"}],  # type: ignore[list-item]
    )
    res2 = validator.validate(
        unmapped_enum_plan,
        registry=registry,
        eligibility=eligibility,
        tenant_id="t1",
        request_id="req_1",
    )
    assert res2.valid is False
    assert any(i.code == "UNMAPPED_ENUM_VALUE" for i in res2.issues)

    # 3. Tenant isolation enforced
    res3 = validator.validate(
        unmapped_enum_plan,
        registry=registry,
        eligibility=eligibility,
        tenant_id="tenant_other",
        request_id="req_1",
    )
    assert res3.valid is False
    assert any(i.code == "DATASET_NOT_FOUND" for i in res3.issues)


def test_graceful_fallback_on_invalid_plan_timeout_and_budget_exhausted() -> None:
    async def _run() -> None:
        invocation = _make_invocation()
        ds_id = invocation.dataset_registry.register(
            source="search_tuition_packages",
            records=_TUITION_FIXTURE,
        )
        eligibility = evaluate_presentation_eligibility(
            a2ui_enabled=True,
            preference="AUTO",
            client_capabilities=invocation.capabilities,
            available_dataset_refs=[ds_id],
        )
        service = GenerativeUiService()

        # 1. Invalid plan in Composer output still preserves full_text_answer
        composer = UnifiedResponseComposer()
        parsed = composer._parse_and_validate(
            json.dumps(
                {
                    "presentationMode": "UI",
                    "fullTextAnswer": "Học phí gói 1 tháng là 450.000 đồng.",
                    "supplementaryText": "Xem bảng",
                    "presentationPlan": {"component": "nonexistent_widget"},
                }
            ),
            eligibility=eligibility,
            fallback_text="Fallback",
        )
        assert parsed.status == PresentationStatus.INVALID_PLAN
        assert parsed.full_text_answer == "Học phí gói 1 tháng là 450.000 đồng."

        blocks, fallback = await service.assemble_composed_response(
            parsed,
            invocation=invocation,
            enabled=True,
            tenant_id=invocation.tenant_id,
            user_id=invocation.user_id,
            session_id=invocation.session_id,
        )
        assert blocks == [
            {"type": "markdown", "text": "Học phí gói 1 tháng là 450.000 đồng."}
        ]
        assert fallback is False

        # 2. Timeout -> safe fallback text, never raw DTO
        class _TimeoutComposer(UnifiedResponseComposer):
            async def _invoke_model(self, *, context, deadline):
                raise TimeoutError("model timed out")

        res_timeout = await _TimeoutComposer().compose(
            ComposerInput(
                userMessage="Học phí",
                domainResults=[
                    DomainBranchResult(
                        agentId="TUITION_AGENT",
                        status="SUCCESS",
                        content="Gói cơ bản có mức phí 450.000 đồng/tháng.",
                    )
                ],
                datasets=invocation.dataset_registry.list_available_datasets(),
                presentationEligibility=eligibility,
            )
        )
        assert res_timeout.status == PresentationStatus.MODEL_ERROR
        assert "450.000 đồng" in res_timeout.full_text_answer
        assert "trainingPlanId" not in res_timeout.full_text_answer

        # 3. Budget exhausted -> safe fallback
        exhausted_budget = ExecutionBudget(BudgetLimits(max_llm_calls=1), tenant_id="t")
        assert (await exhausted_budget.acquire_llm_call("agent"))[0] is True
        res_budget = await UnifiedResponseComposer().compose(
            ComposerInput(
                userMessage="Học phí",
                domainResults=[
                    DomainBranchResult(
                        agentId="TUITION_AGENT",
                        status="SUCCESS",
                        content="Học phí 450.000 đồng.",
                    )
                ],
                datasets=[],
                presentationEligibility=eligibility,
            ),
            budget=exhausted_budget,
        )
        assert res_budget.status == PresentationStatus.BUDGET_EXHAUSTED
        assert res_budget.full_text_answer == "Học phí 450.000 đồng."

        # 4. Legacy RenderRequest without semantic fields no longer renders raw DTO table
        legacy_res = await PresentationOrchestrator().render(
            RenderRequest(capability="COLLECTION", dataRefs=[ds_id]),
            invocation,
        )
        assert legacy_res.status == "FALLBACK"
        assert legacy_res.fallback_reason == "SEMANTIC_PLAN_REQUIRED"

    asyncio.run(_run())


def test_action_contract_and_form_preserves_raw_option_values() -> None:
    registry = DatasetRegistry(request_id="req_f", tenant_id="t1")
    eligibility = evaluate_presentation_eligibility(
        a2ui_enabled=True,
        preference="UI_ALLOWED",
        available_action_refs=["submit_enrollment"],
    )
    from app.generative_ui.presentation.models import FormPresentationPlan

    plan = FormPresentationPlan(
        component="form",
        title="Đăng ký tư vấn",
        submitAction={"actionRef": "submit_enrollment", "label": "Gửi đăng ký"},  # type: ignore[arg-type]
        fields=[
            {
                "fieldKey": "goal",
                "component": "radio_group",
                "label": "Mục tiêu tập luyện",
                "required": True,
                "options": [
                    {"value": "HEALTH", "label": "Rèn luyện sức khỏe"},
                    {"value": "COMPETITION", "label": "Thi đấu đối kháng"},
                ],
            }
        ],
    )
    val = PresentationValidator().validate(
        plan,
        registry=registry,
        eligibility=eligibility,
        tenant_id="t1",
        request_id="req_f",
    )
    assert val.valid is True
    compiled = A2UICompiler().compile(
        plan,
        CompilationContext(
            request_id="req_f",
            message_id="msg_f",
            tenant_id="t1",
            registry=registry,
        ),
    )
    assert compiled.success is True
    radio = next(
        c
        for c in compiled.messages[0]["createSurface"]["components"]
        if c["component"] == "radio_group"
    )
    assert radio["options"] == [
        {"value": "HEALTH", "label": "Rèn luyện sức khỏe"},
        {"value": "COMPETITION", "label": "Thi đấu đối kháng"},
    ]

    # Disallowed action rejected
    from app.generative_ui.presentation.models import ActionReference

    bad_plan = plan.model_copy(
        update={
            "submit_action": ActionReference(
                actionRef="delete_all_users", label="Xóa"
            )
        }
    )
    bad_val = PresentationValidator().validate(
        bad_plan,
        registry=registry,
        eligibility=eligibility,
        tenant_id="t1",
        request_id="req_f",
    )
    assert bad_val.valid is False
    assert any(i.code == "UNAUTHORIZED_ACTION_REF" for i in bad_val.issues)


def test_text_only_request_skips_presentation_plan() -> None:
    eligibility = evaluate_presentation_eligibility(
        a2ui_enabled=True,
        preference="TEXT_ONLY",
        available_dataset_refs=["dataset_01"],
    )
    assert eligibility.enabled is False
    assert eligibility.reason == "TEXT_ONLY_PREFERENCE"


def test_single_agent_tool_turn_commits_to_session_without_looping(monkeypatch) -> None:
    from google.adk.agents import Agent
    from google.adk.apps import App
    from google.adk.models.base_llm import BaseLlm
    from google.adk.models.llm_response import LlmResponse
    from google.adk.runners import Runner
    from google.adk.sessions import InMemorySessionService
    from google.genai import types

    from app.agent.routing.hybrid_root_agent import HybridRootAgent
    from app.agent.routing.multi_label_schema import MultiRoutingResult
    from app.core.tenant_context import TrustedTenantContext, tenant_context_scope
    from app.generative_ui.data_tools import capture_data_tool
    from app.utils.ingestion_logger import ADKDetailedLoggerPlugin

    async def _run() -> None:
        model_calls: list[int] = []

        class _ToolOnceModel(BaseLlm):
            async def generate_content_async(self, llm_request, stream=False):
                model_calls.append(len(llm_request.contents))
                has_tool_resp = any(
                    part.function_response is not None
                    for content in llm_request.contents
                    for part in (content.parts or [])
                )
                if not has_tool_resp:
                    yield LlmResponse(
                        content=types.Content(
                            role="model",
                            parts=[
                                types.Part(
                                    function_call=types.FunctionCall(
                                        name="search_tuition_packages",
                                        args={"query": "học phí"},
                                    )
                                )
                            ],
                        )
                    )
                else:
                    yield LlmResponse(
                        content=types.Content(
                            role="model",
                            parts=[types.Part(text="Đã tra cứu 2 gói học phí.")],
                        )
                    )

        async def search_tuition_packages(query: str) -> dict:
            """Return controlled tuition packages."""
            return {"resources": {"trainingPlans": _TUITION_FIXTURE}}

        async def _fake_route(self, message, history):
            return (
                MultiRoutingResult(
                    targets=["TUITION_AGENT"],
                    primary_target="TUITION_AGENT",
                    routing_mode="SINGLE",
                    routing_source="CLEF",
                ),
                {},
            )

        monkeypatch.setattr(HybridRootAgent, "_route_request", _fake_route)

        async def _fake_compose(self, context, budget=None, deadline=None):
            if budget is not None:
                await budget.acquire_llm_call(
                    purpose="response_composition", reservation="final_response"
                )
            return ComposerResult(
                status=PresentationStatus.SUCCESS,
                presentationMode=ComposerPresentationMode.TEXT,
                fullTextAnswer="Lớp Cơ bản có gói 1 tháng 450.000 đồng.",
            )

        monkeypatch.setattr(UnifiedResponseComposer, "compose", _fake_compose)

        tuition_agent = Agent(
            name="TUITION_AGENT",
            model=_ToolOnceModel(model="stub"),
            tools=[capture_data_tool(search_tuition_packages)],
        )
        root = HybridRootAgent(name="root", sub_agents=[tuition_agent])
        runner = Runner(
            app=App(
                name="single_tool_test",
                root_agent=root,
                plugins=[ADKDetailedLoggerPlugin()],
            ),
            session_service=InMemorySessionService(),
            auto_create_session=True,
        )
        invocation = _make_invocation()
        async with presentation_invocation_scope(invocation):
            with tenant_context_scope(
                TrustedTenantContext(tenant_id="tenant-a", user_id="user-a")
            ):
                events = [
                    ev
                    async for ev in runner.run_async(
                        user_id="tenant-a:user-a",
                        session_id="tenant-a:session-a",
                        new_message=types.Content(
                            role="user",
                            parts=[types.Part(text="Cho mình xem bảng học phí")],
                        ),
                    )
                ]

        # Domain agent must see function_response on turn 2 (not loop 5 times)
        assert len(model_calls) == 2
        assert model_calls[1] > model_calls[0]
        assert any(
            ev.content
            and any(
                p.text == "Lớp Cơ bản có gói 1 tháng 450.000 đồng."
                for p in (ev.content.parts or [])
            )
            for ev in events
        )

    asyncio.run(_run())



def test_text_only_preserves_agent_markdown_without_extra_llm_call() -> None:
    async def _run() -> None:
        agent_md = (
            "Chào anh/chị,\n\n"
            "Bé **6 tuổi hoàn toàn có thể tham gia học Taekwondo** tại trung tâm ạ!\n\n"
            "- **Gói 1 tháng** (8 buổi)\n"
            "- **Gói 3 tháng** (24 buổi)"
        )

        class _NoCallComposer(UnifiedResponseComposer):
            calls = 0

            async def _invoke_model(self, *, context, deadline):  # type: ignore[override]
                self.calls += 1
                raise AssertionError("TEXT_ONLY fast-path should not invoke model")

        composer = _NoCallComposer()
        elig = evaluate_presentation_eligibility(
            a2ui_enabled=True, available_dataset_refs=["dataset_01"]
        )
        res = await composer.compose(
            ComposerInput(
                userMessage="Con tôi 6 tuổi có học được không ?",
                domainResults=[
                    DomainBranchResult(
                        agentId="ADMISSION_AGENT",
                        status="SUCCESS",
                        content=agent_md,
                    )
                ],
                datasets=[
                    {
                        "datasetRef": "dataset_01",
                        "sourceTool": "search_admission_knowledge",
                        "entityType": "SEARCH_ADMISSION_KNOWLEDGE",
                        "fields": [
                            {"path": "sessionType", "dataType": "string", "distinctValues": ["REQUIRED"]}
                        ],
                        "records": [{"sessionType": "REQUIRED"}] * 7,
                    }
                ],
                presentationEligibility=elig,
            )
        )
        assert composer.calls == 0
        assert res.status == PresentationStatus.SUCCESS
        assert res.presentation_mode == ComposerPresentationMode.TEXT
        assert res.full_text_answer == agent_md

    asyncio.run(_run())
