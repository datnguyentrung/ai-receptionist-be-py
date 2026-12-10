# TBot: agent-scoped prompt-driven A2UI

The current chat runtime uses domain agents to generate the final Vietnamese Markdown
and optional `<a2ui-json>` blocks directly. `HybridRootAgent` retains CLEF routing,
task-scoped construction and isolated `ExecutionPlan` branches. Single-domain answers
are forwarded directly; multi-domain answers are joined by `aggregate_outcomes` without
another inference. There is no dataset prerequisite, UI intent model or mandatory Composer.

Business instructions remain in domain `agent.py` constants and selected skill `SKILL.md`
files. Each runtime domain has `app/agent/domains/<domain>/a2ui_agent.xml`.
`create_skill_domain_agent` calls `compose_instruction` to append common rules, only the
selected domain policy, scoped catalog schemas and (for registration) `TbotLeadInput`.
Response modes live in Markdown, never in a code Mode Registry. Internal ingestion
AgentTools have separate structured-only policies beside their existing prompts.

The canonical catalog remains `app/agent/a2ui/catalog.json` (66 definitions, protocol 1.0).
The prompt advertises a smaller verified subset per domain. Shorthand:

```xml
<a2ui-json>{"components":[{"id":"root","component":"markdown","content":"Details from a trusted tool"}],"dataModel":{}}</a2ui-json>
```

`compile_response` processes independent complete tagged blocks, supplies unique surface
IDs and the canonical catalog, then uses the official SDK and semantic validator.
`constrain_agent_response` applies actual domain/tool scope before branch aggregation.
Malformed, incomplete or unauthorized UI is dropped without revealing JSON; safe Markdown
and valid sibling blocks remain. The final service remembers surfaces under tenant/user/session.

Chat endpoints negotiate `supportsA2ui`, protocol `1.0` and the exact catalog ID.
`TEXT_ONLY`/unsupported clients receive Markdown. `/chat/stream` can emit ordered
`content_block` SSE events followed by one atomic `final`, sharing its message ID.
Blocks stream only after final answer validation, not as unvalidated model tokens.
The frontend replaces the same assistant message as blocks arrive.

`POST /api/v1/agent/actions` accepts structured events:

- `conversation.continue`: use the stored carried intent and validate selected option values;
  continue the normal routed conversation. Client replacement intent/userMessage is ignored.
- `admission.register_lead`: require a stored form, explicit submit, declared fields and
  `TbotLeadInput`; call the registered handler and existing `register_lead` directly.
  No LLM is used for this business action. Java verifies the authenticated caller JWT, internal token
  and tenant (Google Login users do not need CRM LEAD_CREATE permission). Guests cannot submit. Failed business writes return errors, never a success response.

A per-surface async lock, event cache and successful business-action cache prevent duplicate
writes in this process. The renderer owns pending/error/retry/completed state and stable
retry event IDs. No Interaction Registry or fixed interaction/form definitions are added.
The old frontend `/interactions` polling was removed because there is no runtime endpoint.

Legacy Composer/PresentationPlan modules and `assemble_composed_response` remain for
existing compatibility tests only; the chat/action path does not invoke them. The unused
`response_synthesizer.py` has been deleted. SurfaceStore and ADK sessions are process-local;
restart/multi-worker durable action recovery is not implemented by this refactor.

See the implementation inventory, actual prompt capture, executed deterministic traces,
verification results and limitations in
[the refactor report](../../TaekLink-web/docs/reports/A2UI_REFACTOR_REPORT.md).

## Backend validation follow-up (2026-12-10)

`TbotLeadController.create` now uses `isAuthenticated()` consistently with
`LeadController.create` and `listReferrers`. Read/update/delete CRM permissions are
unchanged. Python forwards the caller access token and tenant to `/api/v1/leads/tbot`;
it never substitutes the catalog reader service account for the user.

The real configured CLEF + Gemini request captured in the linked report generated a
valid Admission registration form with one Gemini inference, no business tools, no
dataset and no Composer. A prior real response had a mismatched child ID; the SDK
rejected it. Common/Admission prompts now explicitly distinguish instance IDs from
component types. Invalid UI without a valid sibling also adds a readable retry notice.
The final capture verifies generation and backend response only: no form submission,
Lead creation, Google-login business write or browser test was performed.
