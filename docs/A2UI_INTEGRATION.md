# TBot A2UI 1.0 integration

## Runtime flow

`POST /api/v1/agent/chat` is the non-streaming A2UI-capable endpoint. The client must
advertise protocol `1.0` and the exact catalog ID. Without a successful negotiation,
the same ADK agent run returns Markdown only. The legacy SSE and upload endpoints remain
available and explicitly disable A2UI for their session turn.

The existing Clef router and business agents are unchanged. A cached instruction
provider appends the compact catalog capability only to opted-in final-response agents.
The agent returns Markdown and optional `<a2ui-json>...</a2ui-json>` blocks in the same
model response. There is no formatter agent and no extra model call.

The response passes through the official Python A2UI compiler, then application limits
(catalog, payload size, component count/depth, references/cycles and URL protocols).
Invalid UI is never returned as raw JSON; the adapter falls back to readable Markdown.

## Client negotiation

```json
{
  "message": "Tư vấn lớp học phù hợp",
  "sessionId": "optional-session",
  "conversationId": "conv-123",
  "capabilities": {
    "supportsA2ui": true,
    "supportedProtocolVersions": ["1.0"],
    "supportedCatalogIds": [
      "https://taeklink.vn/a2ui/catalogs/tbot-generative-ui/v2/catalog.json"
    ]
  }
}
```

The server returns ordered `content` blocks of type `markdown` or `a2ui`, plus the
catalog ID and SHA-256 hash. Consumers must reject an unknown catalog ID. The manifest
endpoint is `GET /api/v1/agent/a2ui/catalog/manifest`; it avoids transferring the full
catalog on every chat turn.

## Renderer action

Send user-initiated actions to `POST /api/v1/agent/actions` using the standard A2UI
renderer action shape plus the application session and idempotency key:

```json
{
  "version": "1.0",
  "sessionId": "tenant-id:session-id",
  "conversationId": "conv-123",
  "eventId": "globally-stable-client-event-id",
  "capabilities": {
    "supportsA2ui": true,
    "supportedProtocolVersions": ["1.0"],
    "supportedCatalogIds": ["https://taeklink.vn/a2ui/catalogs/tbot-generative-ui/v2/catalog.json"]
  },
  "action": {
    "name": "submit_training_goals",
    "surfaceId": "surface-123",
    "sourceComponentId": "training_goals",
    "timestamp": "2026-11-29T10:00:00+07:00",
    "context": {"value": ["health", "discipline"]}
  }
}
```

The server verifies trusted tenant/user headers, surface ownership, session ownership,
source component, declared action name, context size and `eventId`. A successful action
continues the same ADK session and may return another mixed Markdown/A2UI response.

## Catalog lifecycle

The only catalog source is `app/agent/a2ui/catalog.json`. It currently contains 66
component definitions. `app/generative_ui/catalog.py` loads it once with the official
SDK and computes its hash. Change the catalog ID/version whenever a breaking component
contract changes; deploy backend and frontend support before allowing the model to use
the new ID.

## Production adapters still required

- The surface store intentionally matches the existing in-memory ADK session lifecycle.
  Replace `SurfaceStore` with Redis or a database adapter before multi-instance rollout
  or restart-safe server-side action recovery.
- File upload, dynamic search and map remain explicit adapters/mocks; the catalog does
  not imply those external services are connected.
- The browser adapter supports `createSurface` for the current request path. Add reducer
  handling for incremental `updateComponents`, `updateDataModel` and `deleteSurface`
  before agents are instructed to emit incremental surface messages.

## Verification

```powershell
# Python
C:\Users\Dat Nguyen\miniconda3\envs\ai-receptionist\python.exe -m pytest -q tests/test_a2ui_generative_ui.py

# Frontend
npx tsc -b
npm run build
```
