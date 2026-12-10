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
    assert blocks[0] == {"type": "markdown", "text": "An toàn"}
    assert "chưa thể hiển thị" in blocks[-1]["text"]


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
