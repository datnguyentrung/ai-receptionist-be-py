from __future__ import annotations

import json

import pytest

from app.generative_ui.catalog import catalog_manifest, load_catalog
from app.generative_ui.compiler import compile_response
from app.generative_ui.surface_store import SurfaceStore
from app.generative_ui.validator import A2uiValidationFailure, validate_a2ui_messages


def _surface(*, components=None, surface_id="surface-test"):
    return {
        "version": "1.0",
        "createSurface": {
            "surfaceId": surface_id,
            "catalogId": load_catalog().catalog_id,
            "components": components
            or [{"id": "root", "component": "markdown", "content": "**Xin chào**"}],
            "dataModel": {},
        },
    }


def test_canonical_catalog_loads_with_official_sdk_and_has_66_components():
    loaded = load_catalog()
    manifest = catalog_manifest()
    assert loaded.sdk_catalog.id == loaded.catalog_id
    assert len(manifest.component_types) == 66
    assert len(manifest.catalog_hash) == 64


def test_compiler_preserves_markdown_and_compiles_a2ui_in_order():
    raw = "Mở đầu\n<a2ui-json>" + json.dumps([_surface()]) + "</a2ui-json>\nKết thúc"
    blocks, fallback = compile_response(raw)
    assert fallback is False
    assert [block["type"] for block in blocks] == ["markdown", "a2ui", "markdown"]


def test_invalid_a2ui_is_not_exposed_and_falls_back_to_visible_markdown():
    blocks, fallback = compile_response("An toàn<a2ui-json>{not-json}</a2ui-json>")
    assert fallback is True
    assert blocks == [{"type": "markdown", "text": "An toàn"}]
    assert "chưa thể hiển thị" not in blocks[0]["text"]
    assert "{not-json}" not in blocks[0]["text"]


def test_invalid_a2ui_without_surrounding_text_returns_polite_markdown():
    blocks, fallback = compile_response("<a2ui-json>{not-json}</a2ui-json>")
    assert fallback is True
    assert len(blocks) == 1
    assert blocks[0]["type"] == "markdown"
    assert blocks[0]["text"].strip()
    assert "{not-json}" not in blocks[0]["text"]


def test_orphan_tags_and_fenced_a2ui_blocks_are_cleaned():
    valid_json = json.dumps([_surface()])
    fenced_valid = f"Giới thiệu\n```a2ui-json\n<a2ui-json>{valid_json}</a2ui-json>\n```\nKết thúc"
    blocks, fallback = compile_response(fenced_valid)
    assert fallback is False
    assert [b["type"] for b in blocks] == ["markdown", "a2ui", "markdown"]
    assert "```" not in blocks[0]["text"]
    assert "```" not in blocks[2]["text"]

    orphan = "Dưới đây là bảng học phí:\n</a2ui-json>"
    blocks2, fallback2 = compile_response(orphan)
    assert fallback2 is True
    assert blocks2 == [{"type": "markdown", "text": "Dưới đây là bảng học phí:"}]

    fenced_invalid = 'Dưới đây là bảng học phí:\n```a2ui-json\n<a2ui-json>{"level": "ADVANCED"}</a2ui-json>\n```'
    blocks3, fallback3 = compile_response(fenced_invalid)
    assert fallback3 is True
    assert blocks3 == [{"type": "markdown", "text": "Dưới đây là bảng học phí:"}]


def test_multipart_event_combines_parts_before_constraining():
    import asyncio
    from types import SimpleNamespace
    from google.adk.events import Event
    from google.genai import types
    from app.agent.routing.hybrid_root_agent import _extract_event_text
    from app.generative_ui.compiler import constrain_agent_response

    valid_json = json.dumps([_surface()])
    split_point = len(valid_json) // 2
    valid_event = Event(
        author="TUITION_AGENT",
        invocation_id="inv-1",
        content=types.Content(
            role="model",
            parts=[
                types.Part(text="Đầu câu\n<a2ui-json>" + valid_json[:split_point]),
                types.Part(text=valid_json[split_point:] + "</a2ui-json>"),
            ],
        ),
    )
    agent = SimpleNamespace(name="TUITION_AGENT", tools=[])
    combined_valid = _extract_event_text(valid_event)
    constrained_valid = constrain_agent_response(combined_valid, agent)
    assert "<a2ui-json>" in constrained_valid
    assert "chưa thể hiển thị" not in constrained_valid

    invalid_event = Event(
        author="TUITION_AGENT",
        invocation_id="inv-2",
        content=types.Content(
            role="model",
            parts=[
                types.Part(text='Dưới đây là bảng học phí:\n<a2ui-json>{"level'),
                types.Part(text='": "ADVANCED", "finalPrice": "1.100.000 đ"}</a2ui-json>'),
            ],
        ),
    )
    combined_invalid = _extract_event_text(invalid_event)
    constrained_invalid = constrain_agent_response(combined_invalid, agent)
    assert constrained_invalid == "Dưới đây là bảng học phí:"
    assert "ADVANCED" not in constrained_invalid
    assert "chưa thể hiển thị" not in constrained_invalid


def test_grounded_plain_text_fallback_when_a2ui_rejected():
    import asyncio
    from types import SimpleNamespace
    from app.generative_ui.compiler import constrain_agent_response
    from app.generative_ui.invocation_context import (
        PresentationInvocationContext,
        presentation_invocation_scope,
    )
    from app.generative_ui.models import ClientCapabilities
    from app.generative_ui.service import GenerativeUiService

    async def _run():
        invocation = PresentationInvocationContext(
            tenant_id="tenant-a",
            user_id="user-a",
            session_id="tenant-a:s1",
            invocation_id="inv-grounded",
            a2ui_enabled=True,
            capabilities=ClientCapabilities(supports_a2ui=True),
        )
        await invocation.register_data(
            source_tool="search_tuition_packages",
            entity_type="TUITION_PACKAGE",
            branch_id="branch-1",
            full_data=[
                {"level": "ADVANCED", "durationMonths": 1, "finalPrice": 1100000},
                {"level": "BASIC", "durationMonths": 3, "finalPrice": 3000000},
            ],
            compact_preview=[],
        )
        agent = SimpleNamespace(name="TUITION_AGENT", tools=[])
        raw = 'Dưới đây là bảng học phí các gói tập hiện tại:\n<a2ui-json>{"level": "ADVANCED"}</a2ui-json>'
        async with presentation_invocation_scope(invocation):
            constrained = constrain_agent_response(raw, agent)
            blocks, templates, fallback = GenerativeUiService().compile_govern_and_remember(
                constrained,
                enabled=True,
                tenant_id="tenant-a",
                user_id="user-a",
                session_id="tenant-a:s1",
            )
            return blocks, templates, fallback

    blocks, _, fallback = asyncio.run(_run())
    assert fallback is True
    assert all(b["type"] == "markdown" for b in blocks)
    text = "\n\n".join(b["text"] for b in blocks)
    assert "Dưới đây là bảng học phí các gói tập hiện tại:" in text
    assert "1.100.000 đồng" in text
    assert "ADVANCED" in text
    assert "chưa thể hiển thị" not in text
    assert "finalPrice" not in text


def test_validator_rejects_cycles_and_unsafe_urls():
    cyclic = _surface(components=[
        {"id": "root", "component": "stack", "children": ["root"]},
    ])
    with pytest.raises(A2uiValidationFailure, match="cycle"):
        validate_a2ui_messages([cyclic])

    unsafe = _surface(components=[
        {"id": "root", "component": "image", "src": "javascript:alert(1)"},
    ])
    with pytest.raises(A2uiValidationFailure, match="Unsafe URL"):
        validate_a2ui_messages([unsafe])


def test_surface_store_enforces_owner_declared_action_and_idempotency():
    message = _surface(components=[{
        "id": "root", "component": "action_button", "label": "Tiếp tục",
        "action": {"event": {"name": "continue", "context": {}}},
    }])
    store = SurfaceStore()
    store.remember(
        tenant_id="tenant-a", user_id="user-a", session_id="tenant-a:session-a",
        messages=[message],
    )
    record, cached = store.authorize(
        tenant_id="tenant-a", user_id="user-a", session_id="tenant-a:session-a",
        surface_id="surface-test", component_id="root", action_name="continue",
        event_id="event-1",
    )
    assert cached is None
    store.commit(record, "event-1", {"messageId": "result"})
    _, cached = store.authorize(
        tenant_id="tenant-a", user_id="user-a", session_id="tenant-a:session-a",
        surface_id="surface-test", component_id="root", action_name="continue",
        event_id="event-1",
    )
    assert cached == {"messageId": "result"}
    with pytest.raises(A2uiValidationFailure, match="does not belong"):
        store.authorize(
            tenant_id="tenant-a", user_id="user-b", session_id="tenant-a:session-a",
            surface_id="surface-test", component_id="root", action_name="continue",
            event_id="event-2",
        )
