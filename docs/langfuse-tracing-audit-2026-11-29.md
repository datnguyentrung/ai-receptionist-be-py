# Audit Langfuse, OpenTelemetry và Root Observation

Ngày audit: 29/11/2026. Phạm vi: mã hiện tại trên đĩa của `D:/TKD_Van_Quan/ai-receptionist-be-py`, bao gồm thay đổi chưa commit. Không sửa mã nguồn, không gọi nghiệp vụ hoặc tạo trace thử. Báo cáo là audit tĩnh; chưa truy cập backend Langfuse hay process deployment.

## A. Executive Summary

**Đã xác nhận:** HTTP `/chat` và `/actions` thiếu application span bao quanh cả ADK và A2UI. `_run_agent_once` chỉ đặt tenant context, không đặt tracing context; `compile_and_remember` chạy sau khi vòng lặp Runner hoàn tất. SSE có root `agent.chat.stream`, nhưng tắt A2UI. Vì vậy không thể lấy hành vi SSE để suy ra HTTP rich chat.

**Chưa xác nhận:** nguyên nhân chính xác khiến ba observation trong dữ liệu người dùng đều có `isRootObservation=true`. Cùng Trace ID không chứng minh cùng physical root; application root có thể có parent hợp lệ. Không có parentObservationId, application-root attributes và SDK runtime nên không thể chọn dứt khoát Case B/C/D/F.

Độ chắc chắn cao về khoảng trống lifecycle trong source; thấp về parent thực tế của trace mẫu. GraphRAG không có bằng chứng tự tạo trace mới. Parallel scheduler dùng asyncio tasks và chờ chúng kết thúc, không có bằng chứng nó tự làm mất context.

Ảnh hưởng trực tiếp: khả năng nhóm, đọc cây, latency và metadata theo lượt chat. Chưa có bằng chứng tracing làm thay đổi kết quả nghiệp vụ. Helper fail-open có thể khiến lỗi instrumentation chỉ xuất hiện ở DEBUG.

## B. Current Architecture

Sơ đồ dưới thể hiện call/lifecycle đã đọc, **không khẳng định parent IDs đã export**.

```mermaid
flowchart TD
  Init[Lifespan initialize_observability] --> LF[Langfuse client]
  LF --> P[client resources tracer_provider hoặc global provider]
  P --> OI[GoogleADKInstrumentor]
  LF --> Custom[observe_span custom observations]
  HTTP[HTTP /chat hoặc /actions: không có request tracing wrapper] --> Run[_run_agent_once / runner.run_async]
  Run --> Hybrid[HybridRootAgent]
  Hybrid --> CLEF[to_thread infer_scores / clef.routing]
  Hybrid --> Policy[routing.policy]
  Hybrid --> Single[SINGLE: target.run_async cùng invocation context]
  Hybrid --> Parallel[PARALLEL: execution.planning / agents.parallel_execution]
  Parallel --> Tasks[execute_plan create_task / wait_for / gather]
  Tasks --> Branch[target.run_async với branch context]
  Branch --> Tools[tools / GraphRAG]
  Single --> Tools
  Parallel --> Agg[response.aggregation chứa response.composition]
  Run --> End[Runner iterator kết thúc]
  End --> A2UI[a2ui.compile_validate: compile_response + validation]
  A2UI --> Store[surfaces.remember và HTTP response]
  SSE[SSE generator] --> Root[trace_request_context agent.chat.stream]
  Root --> RunSSE[runner.run_async, commit và final frame; A2UI disabled]
```

## C. Trace Lifecycle

Đường dẫn trong bảng tương đối với repo Python; `active` nghĩa context tại thời điểm tạo span, không phải parent đã đo runtime.

| Component | File:Line | Function | Span Name | Trace ID Source | Parent Source | Root Status |
|---|---|---|---|---|---|---|
| Initialization | app/core/observability.py:203–302 | initialize_observability | Không | Không áp dụng | Không áp dụng | Không áp dụng |
| HTTP chat | app/api/agent_api.py:468–494 | chat_non_streaming | Không có application span | Không điều khiển | Không điều khiển | Khoảng trống |
| Runner | app/api/agent_api.py:244–278 | _run_agent_once | Automatic invocation | SDK/runtime | Active SDK context | Chưa đo |
| SSE | app/api/agent_api.py:341–424 | _stream_agent_events | agent.chat.stream | Langfuse SDK | Ambient context nếu có | Có wrapper; không ép physical root |
| CLEF | app/agent/routing/multi_label_clef.py:21 | infer_scores | clef.routing | Langfuse/active | Active được copy vào to_thread | Chưa đo marking |
| Policy | app/agent/routing/hybrid_root_agent.py:189 | _route_request | routing.policy | Active | Active | Chưa đo |
| Planning | app/agent/routing/hybrid_root_agent.py:302 | _run_async_impl | execution.planning | Active | Active | Chưa đo |
| Parallel | app/agent/routing/hybrid_root_agent.py:313 | _run_async_impl | agents.parallel_execution | Active | Active | Chưa đo |
| Branches | app/agent/routing/execution_plan.py:43–78 | execute_plan | Automatic agent/tool spans | Task snapshot | Parent active lúc tạo task | Chưa đo |
| Retrieval | app/services/graphrag/retrieval.py:92–130 | retrieve | graphrag.retrieve | Langfuse/active | Active tại retrieve | Chưa đo |
| Aggregation | app/agent/routing/response_aggregator.py:46 | aggregate_outcomes | response.aggregation | Active | Active | Chưa đo |
| Composition | app/agent/routing/response_aggregator.py:74 | aggregate_outcomes | response.composition | Active | aggregation | Chưa đo |
| A2UI | app/generative_ui/service.py:29–56 | compile_and_remember | a2ui.compile_validate | Langfuse/active sau Runner | Ambient context sau Runner | Chưa đo |
| Middleware | app/main.py:230 | request_logging_middleware | Không tạo tracing span | UUID request log riêng | Không áp dụng | Không |

## D. Source Code Evidence

### D1. Provider và initialization

`app/core/observability.py:259–278`, `initialize_observability`:

```python
client = Langfuse(..., tracing_enabled=True,
                  mask=_mask_langfuse_data, mask_otel_spans=_mask_otel_spans)
tracer_provider = getattr(
    getattr(client, "_resources", None), "tracer_provider", None
) or otel_trace_api.get_tracer_provider()
instrumentor = GoogleADKInstrumentor()
if not instrumentor.is_instrumented_by_opentelemetry:
    instrumentor.instrument(tracer_provider=tracer_provider)
```

Ý định là dùng cùng provider. Không tìm thấy application code tạo `TracerProvider`, `SpanProcessor`, `SpanExporter`, gọi `set_tracer_provider` hoặc instrumentation thứ hai. Điều này không chứng minh runtime chỉ có một pipeline: Langfuse tự cấu hình resource; nếu instrumentor đã được instrument ở nơi khác, nhánh trên không kiểm tra provider cũ. Truy cập `_resources` là phụ thuộc private API; fallback global chưa chứng minh trùng provider của client.

`app/main.py:124,221` initialize ở lifespan và shutdown ở teardown; helper dùng lock và `_state.initialized`. Không flush mỗi request. `force_reinit=True` là khả năng API cần kiểm soát, chưa thấy bằng chứng nó được gọi production.

### D2. Wrapper không áp dụng cho HTTP rich chat

`app/api/agent_api.py:260–278`, `_run_agent_once`:

```python
with tenant_context_scope(tenant_context):
    async for event in runner.run_async(...):
        ...
return draft_response, scoped_session_id
```

`app/api/agent_api.py:476–484`, `chat_non_streaming`:

```python
raw, scoped_session_id = await _run_agent_once(...)
blocks, fallback = service.compile_and_remember(...)
```

Hai đoạn chứng minh A2UI là giai đoạn sau Runner, không nằm trong application root của endpoint. `/actions:514–522` có cùng cấu trúc. Request ID, tenant scope và session ID không tự tạo OTel parent.

### D3. Helper không truyền trace/parent ID tường minh

`app/core/observability.py:478–484`, `observe_span`:

```python
cm = client.start_as_current_observation(
    as_type=cast(Any, as_type), name=name,
    input=..., metadata=...,
)
span = cm.__enter__()
```

Không có `trace_context`, parent ID, `Context()` rỗng hay ID generator tùy chỉnh. Kế thừa và application-root marking phụ thuộc SDK đang chạy. Fallback `:514` dùng `tracer.start_as_current_span(name)`; nó có thể tạo raw OTel span thay cho Langfuse observation khi setup lỗi. `set_span_output:524–541` chỉ update output/metadata, không đổi identity/parent. `trace_request_context:407–421` mở observation rồi `propagate_attributes` cho user/session/name/environment; `:449–455` đóng propagation trước root. Tên docstring “root” không phải bằng chứng cờ application-root thực tế.

### D4. Parallel và GraphRAG

`hybrid_root_agent.py:188` dùng `await asyncio.to_thread(infer_scores, message, history)`; `:313–318` mở span parallel rồi await scheduler. `execution_plan.py:64–77` tạo tasks trong scope đang active, gather; timeout/cancellation đều cancel và drain tasks. Không attach/detach OTel context thủ công trong các đoạn này.

`hybrid_root_agent.py:131–151` copy session events/state, branch và invocation ID nghiệp vụ. Đây không phải copy Trace ID/Span ID. Copy `state` và events là shallow; chưa chứng minh mọi nested mutable state độc lập. SINGLE `:281–286` chạy trực tiếp target trong context hiện tại, không qua scheduler/aggregation.

`graphrag/retrieval.py:97–110` mở `observe_span("graphrag.retrieve", as_type="retriever")` trước `wait_for(self._retrieve(...))`. `:144–167` tạo embedding/fulltext/entity tasks; các nhánh sau dùng gather và wait_for. Không có thread hop tại nơi tạo retrieval span. Trên timeout của `_retrieve`, cần kiểm tra cleanup các task đã create riêng; code chưa có finally drain toàn bộ task trong `_retrieve`. Đây là rủi ro task sống lâu hơn retrieval span, không đủ để kết luận giải thích root của chính retrieval.

`app/agent/tools/graphrag_tools.py:168,193,231` có các đường gọi async trực tiếp và adapter `retrieve_graph_qa_evidence`, được docstring xác định là Python glue, không phải FunctionTool. Vì vậy không giả định mọi retrieval đều nằm dưới FunctionTool; phải đối chiếu tool/skill thực tế của request runtime.

## Audit phiên bản và khả năng tương thích

| Package | Khai báo repository | Metadata `.venv` được đọc |
|---|---|---|
| langfuse | requirements.txt:67 = 5.2.0 | Không cài |
| google-adk | requirements-adk.txt:3 = 2.10.0 | 2.11.0 |
| openinference-instrumentation-google-adk | requirements.txt:68 = 1.1.9 | Không cài |
| opentelemetry-api | requirements.txt:73 = 1.45.2 | 1.42.1 |
| opentelemetry-sdk | requirements.txt:74 = 1.45.2 | 1.42.1 |
| exporter-otlp-proto-http | requirements.txt:75 = 1.45.2 | Không cài |
| opentelemetry-instrumentation | requirements.txt:76 = 0.66b2 | Không cài |
| semantic-conventions | requirements.txt:77 = 0.66b2 | 0.63b1 |

Nguồn installed: `importlib.metadata.distributions()` bằng `.venv/Scripts/python.exe`, không import app hoặc đọc secrets. **Không xác định được phiên bản của process đã export trace mẫu.** Không thể chứng nhận compatibility chỉ từ pins, cũng không dùng source ADK 2.11 local để khẳng định behavior 2.10 deployment. Chưa có source Langfuse 5.2/OpenInference 1.1.9 local để kiểm tra chính xác application-root algorithm, processor/exporter mặc định và wrapper async generator. Cần lấy metadata/source từ đúng image triển khai và chạy dependency consistency check ở đó.

## E. Root Cause Analysis

### ADK invocation và lifecycle

Automatic invocation bao quanh hoạt động Runner; A2UI ở ngoài vòng lặp. Source ADK local `google/adk/runners.py:1272,1392` dùng `record_invocation` trong `_run_with_trace` và consume bằng `aclosing`. Điều này củng cố lifecycle ở local 2.11, không thay thế kiểm chứng deployed instrumentation 1.1.9/ADK 2.10. Không biết active span cụ thể khi A2UI bắt đầu; nó có thể là ambient request span hoặc context được SDK duy trì. Không được khẳng định “không có active span” chỉ từ việc invocation kết thúc.

### CLEF

CLEF chạy trong `to_thread`, khác parallel agents chạy asyncio tasks. Python `to_thread` copy contextvars vào thread; không có bằng chứng dùng executor trần ở chỗ gọi này. Source hiện tại không xác nhận context loss. Tên legacy `clef_router.py` vẫn được import lấy URL; đường multi-label thực tế đi qua `multi_label_clef.infer_scores`.

### Parallel Execution

Task context được snapshot khi create_task; scheduler không đặt context rỗng. Branch context nghiệp vụ không đồng nghĩa OTel context. Span `agents.parallel_execution` sống tới khi scheduler trả về, rồi aggregation là sibling theo ambient context. Không tìm thấy ghi đè global active span ở scheduler. Không có cơ sở quy kết việc chuyển multi-label là nguyên nhân nếu chưa so raw tree SINGLE/PARALLEL.

### GraphRAG

Span tạo ngay lúc vào `retrieve`, trước fan-out nội bộ. Parent kỳ vọng là span tool/skill/agent đang active tại callsite; chưa biết chính xác ID. Trace ID GraphRAG không có trong chứng cứ người dùng, nên chưa thể phân loại Case A. Nếu parent tồn tại nhưng root flag true thì phải xét Case C; nếu parent rỗng thì xét B/D. Không tự tạo ID trong retrieval source.

### A2UI: trả lời chín câu hỏi

1. Theo endpoint, chạy sau khi ADK iterator kết thúc; lifetime exact của SDK deployment cần source/runtime xác nhận.
2. Tạo bởi `GenerativeUiService.compile_and_remember`, `observe_span`, service.py:41–46; không phải decorator.
3. Không tự sinh Trace ID tường minh. SDK quyết định kế thừa active context hay tạo trace.
4. Có khả năng kế thừa trace với parent khác/mất parent hoặc logical-root marking; chưa có payload để xác nhận. Cùng Trace ID không đủ chứng minh thiếu parent.
5. Active span chưa đo. Cần snapshot `get_current_span().get_span_context()` ngay trước helper và exported parent.
6. Không có tracing context riêng được truyền tại A2UI; có custom helper chung.
7. Chưa xác định dứt khoát: physical root và application root đều phù hợp dữ liệu hiện có.
8. Giai đoạn compile sau Runner là chủ đích của pipeline; việc hiển thị root có chủ đích hay lỗi SDK integration chưa đủ bằng chứng.
9. Không cần root độc lập cho một lượt chat; phù hợp hơn làm child của application root sống xuyên ADK và compile.

Compile span chỉ bao `compile_response`; `surfaces.remember` và response model construction nằm ngoài nó. `compiler.py:33–55` parse rồi gọi validator cho A2UI blocks; fallback bắt lỗi và trả markdown, vì vậy compilation failure có thể không làm span ERROR nếu chỉ nhìn exception.

### Phân loại A–F

| Case | Kết luận |
|---|---|
| A Separate Trace | Chưa đủ Trace ID của GraphRAG; A2UI cùng ID invocation theo thông tin người dùng |
| B Multiple Root Spans | Chưa có parentObservationId/raw parent_span_id |
| C Application Root Marking | Khả năng cần kiểm tra; root filter không chứng minh parent rỗng |
| D Context Loss | Chưa có bằng chứng; không quy lỗi cho create_task/to_thread mặc định |
| E Root Lifecycle | Xác nhận endpoint rich chat thiếu wrapper toàn vòng đời; chưa chứng minh là nguyên nhân duy nhất của UI root flags |
| F Instrumentation Conflict | Chưa xác nhận; intended provider chung, nhưng private-resource fallback và pre-instrumented branch cần runtime check |

## F. Proposed Architecture

```mermaid
flowchart TD
  Root[tbot.chat application root] --> Invoke[adk.invocation]
  Invoke --> CLEF[clef.routing]
  Invoke --> Policy[routing.policy]
  Invoke --> Plan[execution.planning]
  Invoke --> Parallel[agents.parallel_execution]
  Parallel --> A[Agent A / automatic generation and tools]
  Parallel --> B[Agent B / automatic generation and tools]
  A --> R[graphrag.retrieve]
  Invoke --> Agg[response.aggregation]
  Agg --> Compose[response.composition]
  Root --> UI[a2ui.compile_validate]
  Root --> Final[final response assembly]
```

Đây là phương án ít thay đổi phù hợp call graph hiện tại: CLEF/policy vẫn bên trong ADK invocation vì HybridRootAgent thực thi chúng. Để đạt sơ đồ kỳ vọng có CLEF là sibling invocation, cần đưa orchestration ra ngoài Runner, là thay đổi kiến trúc lớn hơn. Không nên đổi chỉ nhằm làm đẹp tracing.

Một application root bao quanh endpoint lifecycle là khả thi nếu cùng provider/context được instrumentor tôn trọng. Giữ automatic AgentTool/FunctionTool/LLM instrumentation. Ưu điểm: một entrypoint nhất quán và latency bao trùm compile; rủi ro: root marking của SDK khác kỳ vọng, duplicate auto spans, SSE cancellation/context lifetime, PII và sampling. Span kết thúc sớm tự nó không làm mất context của task con đã copy; cần xét cả attach/detach và export.

## G. Proposed Changes — chưa triển khai

| File/function | Đề xuất |
|---|---|
| app/api/agent_api.py / chat_non_streaming | Bao `_run_agent_once`, compile và response assembly bằng root; dùng request/session/user/tenant hiện có, output trạng thái đã scrub |
| app/api/agent_api.py / handle_a2ui_action | Root theo action request; xác định riêng behavior cache-hit, không tạo invocation giả |
| app/api/agent_api.py / _stream_agent_events | Giữ root trong generator tới hoàn tất/cancel; đồng bộ naming và request ID; kiểm tra early close |
| app/core/observability.py / initialize_observability | Sau khi có đúng SDK source, dùng provider API được hỗ trợ; verify provider identity nếu instrumentor đã active; kiểm soát reinit |
| app/core/observability.py / trace_request_context, observe_span | Kiểm tra application-root selection theo SDK 5.2 thực tế; root duy nhất, child không vô tình được đánh dấu root; giữ fail-open/redaction |
| app/services/graphrag/retrieval.py / _retrieve | Đề xuất cleanup fan-out tasks trên timeout/cancel sau khi tái hiện; không truyền trace ID bằng chuỗi thay context |
| tests/test_observability_integration.py | Bổ sung full HTTP pipeline và raw span assertions bằng đúng dependency set |

Giữ nguyên automatic instrumentation, business tool contracts, A2UI negotiation/fallback, tenant isolation, token-usage capture. Không có đề xuất tắt instrumentation để che root.

## H. Validation Plan

1. Ghi inventory từ đúng deployed interpreter: package versions, SDK source tags, Python version, provider identity/type, instrumentor state, processor/exporter classes, scope name/version. Không xuất credentials.
2. Dùng in-memory exporter và fake LLM/GraphRAG để capture span thực sự trên endpoint HTTP/SSE/actions; không assert bằng số dòng root trong UI.
3. Với mỗi request lưu trace ID, span ID, parent ID, name, start/end, root attributes và export decision. Assert một application root và một Trace ID cho toàn pipeline; root có thể có remote physical parent nếu inbound tracing được hỗ trợ.
4. SINGLE, PARALLEL hai agents, dependency branch, fallback router, clarification/no agent, GraphRAG timeout/error, A2UI negotiated/disabled/invalid, action cache-hit, SSE disconnect/cancellation.
5. Assert children trong đúng ancestor tree, sibling agents không ghi đè context nhau; span count theo expected operation, không mất generation/tool observations; sampling phải nhất quán khi so count.
6. Kiểm tra final response sau compile và validation nằm trong root lifetime; task còn sống được cancel/drain. So response và latency với baseline có/không export qua cùng workload; đo p50/p95 thay vì suy từ một trace.
7. Kiểm chứng Langfuse sau flush: isRootObservation, physical parents, LLM input/output, model, token counts/cost mapping, tool calls, user/session tags. So dữ liệu raw exporter với dữ liệu ingested để tách SDK và server behavior.

Test hiện có import Langfuse trực tiếp; local thiếu package nên không chạy suite để rồi gọi đó là kiểm chứng runtime. Không cài dependency hoặc tạo trace mới trong audit này.

## I. Unresolved Questions và dữ liệu cần lấy

- Raw export của ba observations: traceId, observationId/spanId, parentObservationId/parent_span_id, application-root attributes, instrumentation scope/version và resource service identity.
- Trace ID GraphRAG; toàn bộ ancestor chain và các observation bị filter/sample/drop, không chỉ root view.
- Version Langfuse server và SDK thực tế của request; endpoint nào tạo trace, image/git revision, bật A2UI hay không.
- Provider/exporter/processor runtime, existing instrumentor ownership, debug initialization/fallback logs (đã scrub).
- Active context trước Runner, trước/sau retrieval và trước A2UI; không suy ra ID từ session/invocation ID nghiệp vụ.
- Có upstream Java/ASGI server auto-instrumentation hoặc OTEL bootstrap ngoài app không? Audit source app không loại trừ launcher/process-level instrumentation.
- Không có runtime payload để xác nhận root cause của trace `7397841c9dfe6d1bb34df32d9fb901be`. Đây là ID người dùng cung cấp, không phải ID tạo trong audit.

## Tài liệu chính thức đối chiếu

- [Langfuse public API: logical root observations](https://github.com/langfuse/langfuse-docs/blob/main/content/docs/api-and-data-platform/features/public-api.mdx): root flag có thể true khi parent vật lý không null. Tài liệu hiện tại, cần đối chiếu version server triển khai.
- [Langfuse Google ADK integration](https://langfuse.com/integrations/frameworks/google-adk): khả năng kết hợp automatic ADK spans với Langfuse. Không dùng ví dụ latest làm chứng cứ API chính xác của pins chưa cài.
- [Google ADK integration reference](https://adk.dev/integrations/langfuse/): hướng dẫn framework/OTel; không thay source tag deployment.

Kết luận audit: có khoảng trống application-root lifecycle rõ ràng ở rich HTTP endpoints. Chưa đủ chứng cứ quy kết ba logical roots thành ba physical roots hoặc khẳng định lỗi propagation. Cần raw parent/root metadata và đúng runtime SDK để chốt nguyên nhân trước khi sửa.
