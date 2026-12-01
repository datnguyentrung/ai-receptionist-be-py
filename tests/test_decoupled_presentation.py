import asyncio

import pytest

from app.generative_ui.contracts import RenderRequest
from app.generative_ui.invocation_context import (
    PresentationInvocationContext,
    presentation_invocation_scope,
)
from app.generative_ui.models import ClientCapabilities
from app.generative_ui.orchestrator import PresentationOrchestrator
from app.generative_ui.response_draft import parse_response_draft
from app.generative_ui.service import GenerativeUiService


def _context(invocation_id: str = "inv-1") -> PresentationInvocationContext:
    return PresentationInvocationContext(
        tenant_id="tenant-a",
        user_id="user-a",
        session_id="tenant-a:session-a",
        invocation_id=invocation_id,
        a2ui_enabled=True,
        capabilities=ClientCapabilities(
            supportsA2ui=True,
            supportedProtocolVersions=["1.0"],
            supportedCatalogIds=[
                "https://taeklink.vn/a2ui/catalogs/tbot-generative-ui/v2/catalog.json"
            ],
        ),
    )


def test_response_draft_preserves_markdown_render_order():
    raw = (
        "Mở đầu\n<render-request>"
        '{"capability":"COMPARISON","dataRefs":["dref_1"]}'
        "</render-request>\nKết thúc"
    )
    draft, fallback = parse_response_draft(raw)
    assert fallback is False
    assert [block.type for block in draft.blocks] == [
        "markdown",
        "render_request",
        "markdown",
    ]


def test_orchestrator_resolves_invocation_data_and_builds_valid_surface():
    async def run():
        context = _context()
        descriptor = await context.register_data(
            source_tool="get_branches",
            entity_type="BRANCH",
            branch_id="CENTER_INFO_AGENT",
            full_data={
                "resources": {
                    "branches": [
                        {"branchId": "b1", "name": "Cơ sở 1", "address": "A"},
                        {"branchId": "b2", "name": "Cơ sở 2", "address": "B"},
                    ]
                }
            },
            compact_preview={"count": 2},
        )
        result = await PresentationOrchestrator().render(
            RenderRequest(
                capability="COMPARISON",
                dataRefs=[descriptor.data_ref],
                fields=["name", "address"],
            ),
            context,
        )
        assert result.status == "RENDERED"
        surface = result.messages[0]["createSurface"]
        assert surface["components"][0]["component"] == "comparison_table"
        assert surface["dataModel"]["dataRefs"] == [descriptor.data_ref]

    asyncio.run(run())


def test_service_falls_back_to_markdown_for_invalid_data_ref():
    async def run():
        context = _context()
        service = GenerativeUiService()
        async with presentation_invocation_scope(context):
            blocks, fallback = await service.assemble_response(
                "Thông tin hiện có.\n"
                '<render-request>{"capability":"DETAIL","dataRefs":["foreign"]}</render-request>',
                enabled=True,
                tenant_id=context.tenant_id,
                user_id=context.user_id,
                session_id=context.session_id,
            )
        assert fallback is True
        assert blocks == [{"type": "markdown", "text": "Thông tin hiện có."}]

    asyncio.run(run())


def test_registry_rejects_unknown_or_expired_ref():
    async def run():
        context = _context()
        with pytest.raises(ValueError, match="Unknown or expired"):
            await context.resolve(["dref_other"])

    asyncio.run(run())
