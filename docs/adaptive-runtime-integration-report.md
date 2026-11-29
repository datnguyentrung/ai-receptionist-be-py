# Báo cáo tích hợp runtime TBot Adaptive Hybrid

> **ĐÃ GỠ NGÀY 30/11/2026:** Theo yêu cầu người dùng, executable workflows, registry dispatch, intent-to-skill mapping và template so sánh đã bị xóa. Báo cáo/số đo dưới đây chỉ là lịch sử của implementation đã gỡ, không mô tả runtime hiện tại. Runtime hiện tại dispatch qua Domain Agent.

Ngày kiểm chứng: 29/11/2026, múi giờ Asia/Saigon. Repository: `D:/TKD_Van_Quan/ai-receptionist-be-py`. Source revision nền: `d2a607f`, working tree có thay đổi chưa commit từ trước phiên làm việc. Không commit, không ghi đè các thay đổi đó, không sửa `.env`, không cài/nâng cấp dependency, không sửa Java hoặc frontend.

## A. Executive Summary

Vertical slice so sánh cơ sở đã đi qua HTTP `/api/v1/agent/chat`, ADK Runner, CLEF, intent resolution, adaptive policy, executable workflow, Java/GraphRAG, presentation policy và compiler A2UI thật. Bốn request cuối đều HTTP 200, chọn FAST_PATH, có 0 generative LLM calls, 0 input/output tokens của generative model và 0 LLM-driven skill loads. Ba request thương lượng A2UI trả TEMPLATE_UI; request không thương lượng trả bảng Markdown.

Cold request cuối mất **8,670 giây**. Hai request A2UI warm mất **3,234 và 1,798 giây**; request Markdown warm mất **1,877 giây**. Không suy ra P95 từ số mẫu này. Cold start chưa đạt mục tiêu dưới 7 giây.

Nguyên nhân chính trước sửa là Root Agent đi thẳng từ routing sang Domain Agent, không dispatch các module adaptive đã có. Registry mới có metadata; tên skill đề xuất có tên không tồn tại; template dùng protocol `v0.10` trong khi catalog/compiler/renderer hiện tại dùng `1.0`. Conditional instruction đã có trên runtime nhưng presentation mode mặc định TEXT, không có policy quyết định template trên đường HTTP.

Frontend rendering là **NOT_VERIFIED**: công cụ điều khiển Chrome trả `Computer Use was not approved to use Google Chrome`. Backend payload, compiler/validation và ownership store được kiểm tra riêng; không coi JSON backend là bằng chứng UI đã hiển thị.

### Runtime environment đã xác minh

- Backend ban đầu được debugger chạy bằng Conda với `uvicorn app.main:app --reload --host 0.0.0.0 --port 8000`. Không dùng Python mặc định `C:/Python314/python.exe` để kết luận dependency của backend.
- Runtime kiểm chứng cuối dùng `C:/Users/Dat Nguyen/miniconda3/python.exe`, cwd đúng repository, bind `127.0.0.1:8000`, không reload trong đợt đo. Source hash, PID, import path, versions và effective feature flags được ghi trong session state `adaptive:runtime` của từng request.
- ADK module thực sự import là **2.15.1**; Langfuse **5.2.0**; OpenInference ADK **1.1.9**. Conda có cả metadata ADK 2.7.1 và 2.15.1. Lần kiểm tra đầu bằng cách gom distributions thành dictionary đã đọc nhầm metadata 2.7.1; kiểm tra `google.adk.__version__`, module path và runtime state xác nhận 2.15.1. Không thực hiện upgrade hoặc cleanup metadata.
- `.venv` thiếu Langfuse; không dùng môi trường này cho kết luận runtime. `pip check` trong Conda trả `No broken requirements found`.
- Sáu flags `ADAPTIVE_EXECUTION_ENABLED`, `FAST_PATH_ENABLED`, `INTENT_AWARE_SKILL_LOADING_ENABLED`, `CONDITIONAL_A2UI_ENABLED`, `A2UI_TEMPLATE_MODE_ENABLED`, `A2UI_GENERATIVE_MODE_ENABLED` đều true trong process xử lý request cuối, không chỉ trong default source.
- Process ban đầu đã dừng trong lúc kiểm chứng. Reload cũng làm gián đoạn kết nối khi file test thay đổi. Các số đo cuối dùng process ổn định, không sửa source trong lúc đo.

## B. Integration Audit

Các vị trí trước sửa dưới đây là source được CodeGraph đọc lúc bắt đầu, không phải suy từ tên file. `TEST_ONLY` nghĩa là tìm thấy call site ở tests nhưng không có đường reachable từ HTTP/root khi đó.

| Module hoặc function | Previous status | Production call site trước | Production call site sau |
|---|---|---|---|
| `ExecutionBudget`, `BudgetLimits` | TEST_ONLY | Context helper có dùng budget nhưng helper không được root gọi | `app/agent/routing/hybrid_root_agent.py:295`; model/tool callbacks trong `app/utils/ingestion_logger.py:921`, `:1013` |
| `resolve_intent`, `resolve_entities` | TEST_ONLY | Không nằm trên `_run_async_impl` cũ, bắt đầu ở dòng 221 | `app/agent/routing/hybrid_root_agent.py:385`; resolver ở `app/agent/orchestration/intent_entity_resolver.py:52`, `:110` |
| `decide_execution_mode` | TEST_ONLY | Root cũ gọi trực tiếp `target_agent.run_async`, dòng 278–286 | `app/agent/routing/hybrid_root_agent.py:385`; policy ở `app/agent/orchestration/adaptive_policy.py:27` |
| `WORKFLOW_REGISTRY` | TEST_ONLY, metadata-only | Được helper policy/skill resolver đọc nhưng không dispatch runtime | `app/agent/orchestration/workflow_execution.py:48`, gọi từ root |
| `resolve_skills_for_intent` | TEST_ONLY | Factory cũ dòng 42–61 chỉ tạo `SkillToolset` | `app/agent/domains/skill_agent_factory.py:61` trước agent/model; instruction provider dòng 95 |
| `project_tool_result` | TEST_ONLY | Không nằm trên model-facing path | `app/utils/ingestion_logger.py:953`, `:1013`; copy serialized function-response history trước model |
| `normalize_evidence` | TEST_ONLY | Không được workflow production dùng | `app/agent/orchestration/workflow_execution.py:48` |
| `run_parallel_readonly_tools` | TEST_ONLY | Không được root gọi | Workflow thực thi lookup và facilities retrieval dưới shared budget; giữ thứ tự dependency |
| `decide_presentation_mode` | TEST_ONLY | HTTP cũ chỉ compile raw text, `app/api/agent_api.py:489` trước sửa | `app/generative_ui/service.py:39`; root dùng policy trước generative stage khi người dùng yêu cầu UI đặc thù |
| `build_branch_comparison_surface` | TEST_ONLY; wire schema sai | Không có production call site | `app/generative_ui/service.py:39` → `app/generative_ui/templates.py:13` → compiler/validator/store |
| Conditional A2UI instruction | RUNTIME_INTEGRATED_BUT_FALLBACK | `compose_instruction` có chạy; thiếu presentation decision nên default TEXT | TEXT/TEMPLATE không inject schema; GENERATIVE_UI chỉ khi yêu cầu rõ và được thương lượng, dùng tập component giới hạn |
| `search_center_locations` | RUNTIME_INTEGRATED, retrieval sai | `filter_by_query` fallback `matched or items` | FunctionTool và workflow dùng chung `get_branches`, `app/agent/tools/center_info_tools.py:40`, adapter dòng 138 |

Test call sites cũ chủ yếu ở `tests/test_adaptive_hybrid_architecture.py`. Test integration mới ở `tests/test_adaptive_runtime_integration.py` đi qua HTTP/Runner/root/compiler thật, chỉ thay external I/O bằng adapter kiểm soát; benchmark live không thay các adapter đó.

### Khả năng thực thi của registry hiện tại

| Workflow | Trạng thái |
|---|---|
| GREETING, THANK_YOU, BOT_INTRODUCTION | Executable, text deterministic |
| COMPARE_BRANCHES | Executable, lookup tenant + evidence + text/template |
| GET_BRANCH_LOCATION, LIST_BRANCHES | Metadata phục vụ intent/skill; tiếp tục AGENTIC_PATH |
| GET_OPENING_HOURS, GET_CENTER_CONTACT, GET_CENTER_FACILITIES | Metadata phục vụ intent/skill; tiếp tục AGENTIC_PATH |
| LIST_TUITION_PACKAGES, COMPARE_TUITION_PACKAGES | Metadata; chưa có executable workflow/template được quảng bá |
| GET_CLASS_SCHEDULE | Metadata; tiếp tục TRAINING_AGENT |
| GET_TRIAL_POLICY, GET_REGISTRATION_PROCESS | Metadata; tiếp tục ADMISSION_AGENT |

`WorkflowDefinition.executable` và adaptive policy chặn việc coi metadata là capability đã triển khai. Registry là nguồn duy nhất cho tên skill đề xuất đã đối chiếu với thư mục skill thực tế.

## C. Root Cause Analysis

1. **Vì sao vẫn 6 LLM calls?** Root cũ chỉ routing rồi chạy Domain Agent. Skill discovery, chọn tool, sửa retrieval thiếu entity và final response vẫn do model điều khiển. Các helper mới không được nối vào entrypoint.
2. **Fast Path trước đây được gọi chưa?** Không có call site reachable từ Root Agent đọc lúc audit. Luồng cũ single-target ở `hybrid_root_agent.py:278` đi thẳng vào agent.
3. **Adaptive Policy có bị bypass không?** Có integration gap: root không gọi policy, thay vì policy được gọi rồi từ chối fast path.
4. **Có flag bị tắt không?** Process kiểm chứng cuối ghi cả sáu flags true. Không có bằng chứng để kết luận flags của trace lịch sử đã tắt; không quy lỗi lịch sử cho flags.
5. **Intent Resolver nhận COMPARE_BRANCHES không?** Helper cũ nhận câu số đầy đủ trong unit test nhưng không được runtime gọi. Hiện runtime state/decision logs xác nhận intent; so sánh thiếu tham chiếu cũng được đưa tới bước resolve danh mục và clarification.
6. **Entity Resolver có resolve cả hai cơ sở không?** Trước đây helper chỉ tạo reference kiểu `branch_1`, chưa resolve ID tenant. Hiện `get_branches` đối chiếu tên/alias trong danh mục chính thức; số hiển thị không được coi là ID database. Tests dùng ID 42/73 để loại bỏ giả định 1→1, 2→2.
7. **Skill Resolver có activate thật không?** Trước sửa không. Một số tên như `center-info`, `tuition-pricing`, `training-schedule` không tồn tại. Hiện callback dùng public `SkillToolset.load_skill()` trước model, kèm instructions của skill đã activate; không mutate global agent. Agentic địa chỉ/học phí live có activation và 0 model-driven loads.
8. **Presentation Policy có được gọi không?** Trước sửa không trên HTTP pipeline; hiện có span/log `presentation.policy` và state lưu presentation thực tế sau compile.
9. **Vì sao template không hiển thị?** Thiếu dispatch từ workflow/presentation, đồng thời builder cũ dùng `v0.10`/`updateComponents` trong khi validator hiện tại yêu cầu `createSurface` 1.0 với components/root nằm ngay trong surface.
10. **Context Optimizer nằm trên model-facing path chưa?** Trước sửa chưa. Hiện after-tool projection và before-model copy/projection chạy thật; canonical business result/history không bị strip tại chỗ. Exact fact/passage duplicates được hợp nhất citation, giữ subject/scope/effective note khác nhau.
11. **Khoảng 5,91 giây là gì?** Trace lịch sử chưa được tái dựng đủ để khẳng định từng millisecond. Cold trace cuối đo riêng service initialization **5,707 giây**, PostgreSQL readiness **3,264 giây**, Neo4j connectivity **1,113 giây**, index readiness **0,875 giây**; retrieval riêng **0,809 giây**. Đây là bằng chứng cold initialization của cả runtime, không phải toàn bộ thời gian là Neo4j retrieval. Các span readiness nằm trong initialization; không cộng chúng lần nữa vào E2E.
12. **`agent=unknown` / `tools=[]` có sai không?** Logger cũ đọc `callback_context.agent` và `llm_request.tools`; ADK cung cấp `agent_name` và declarations trong `llm_request.config.tools`. Đã sửa nguồn đọc. Tests có request cố ý không có tools; `tools=[]` ở request đó là đúng. Không kết luận mọi danh sách rỗng là lỗi runtime.

Lỗi bổ sung từ live regression: CLEF timeout đã kích hoạt fallback router, nhưng router đọc `AgentCriteria.description` không tồn tại, gây HTTP 500. Đã sửa sang `instructions`, dùng tên settings model/key hiện có, áp dụng shared budget cho fallback, và trả clarification có kiểm soát nếu cả fallback không khả dụng. Test mới kiểm tra lỗi này.

## D. File Changes

| File hoặc nhóm file | Function hoặc class | Thay đổi và lý do |
|---|---|---|
| `app/agent/routing/hybrid_root_agent.py` | `_run_async_impl`, `_run_adaptive_impl`, `_run_isolated_agent`, `run_branch` | Request-local budget/context, runtime fingerprint, policy dispatch, canonical workflow result/follow-up IDs, branch scope trong private model-facing session events/instruction và parallel Mixed execution |
| `app/agent/orchestration/adaptive_policy.py` | `decide_execution_mode` | Chỉ chọn executable workflows; domain match; câu hỏi cần suy luận/tiêu chí ngoài comparison slice đi agentic |
| `app/agent/orchestration/intent_entity_resolver.py` | `resolve_entities`, `resolve_intent` | Ordinal/abbreviation references, compare intent không bị phụ thuộc việc đã biết đủ ID, request-local anaphoric references |
| `app/agent/orchestration/workflow_registry.py` | `WorkflowDefinition` | Executable gating và tên skill thật; giữ metadata-only workflows ở Agentic Path |
| `app/agent/orchestration/workflow_execution.py` | `WorkflowResult`, `execute_workflow`, `comparison_rows` | Implementation mới cho workflow còn thiếu; typed result dùng chung text/template, provenance/missing/partial, không thêm LLM |
| `app/agent/orchestration/execution_budget.py` | `ExecutionBudget`, `BudgetLimits` | Shared lock, per-agent LLM limit, per-tool cap, deadline, telemetry và request ContextVar; tái dùng module có sẵn |
| `app/agent/orchestration/context_optimizer.py` | `project_tool_result`, existing helpers | Model-facing projection và exact evidence dedup với citation preservation |
| `app/agent/tools/center_info_tools.py` | `get_branches`, `search_center_locations` | Shared tenant-checked lookup; không fallback trả toàn bộ khi exact query không khớp; tránh detail calls nếu directory đã đủ field |
| `app/clients/java_catalog_client.py` | `get_page` | Đọc các trang chính thức còn lại, không âm thầm bỏ entity sau trang đầu |
| `app/agent/skills/intent_skill_resolver.py` | `resolve_skills_for_intent` | Dùng skill metadata đã sửa từ registry, không tạo selector LLM |
| `app/agent/domains/skill_agent_factory.py` | `activate`, `instruction_provider` | Activate bằng public ADK lifecycle; request-local state, instructions và referenced branch data |
| `app/utils/ingestion_logger.py` | Model/tool/error callbacks, `write_raw_trace` | Enforcement trước call, projection/cache trên đường thật, token records, đúng agent/tools và correlation; retry cũng dùng budget |
| `app/agent/routing/multi_label_fallback.py` | `_build_agent_descriptions`, `route_with_llm_fallback` | Sửa lỗi runtime vừa tái hiện, settings hợp lệ và budget/token accounting |
| `app/core/observability.py` | `request_log_metadata`, `trace_request_context` | Correlation bằng ContextVar và active OTel span, không dùng active-agent global |
| `app/agent/tools/graphrag_tools.py`, `app/core/ingestion_runtime.py` | Retrieval/container initialization | Spans tại các công đoạn thật: service initialization, PostgreSQL, Neo4j connectivity và indexes |
| `app/generative_ui/presentation_policy.py`, `instruction.py` | Policy/instruction provider | Template availability/completeness, text preference, explicit generative UI; giới hạn component schema ở generative stage |
| `app/generative_ui/templates.py` | `build_branch_comparison_surface` | Protocol 1.0, columns/rows đúng catalog; nhận structured branches, không parse lại model text |
| `app/generative_ui/service.py` | `compile_and_remember` | Policy → deterministic builder → official compiler/validator → existing ownership store; Markdown fallback; giữ thêm kết quả agentic trong Mixed response |
| `app/api/agent_api.py` | `chat_non_streaming` | Đưa workflow result đã persist trong session vào presentation; lưu mode/surface IDs sau validation, giữ response contract |
| Tests | Integration, adaptive, tenant dependency | HTTP qua Runner/compiler/store thật; loop provider mô phỏng; cập nhật kỳ vọng metadata-only và giới hạn schema; truyền None đúng khi gọi trực tiếp FastAPI dependency |
| `scripts/benchmark_adaptive_runtime.py`, `scripts/export_adaptive_trace.py` | Verification utilities | Authenticated live benchmark và export metadata toàn trace; không ghi secrets/prompts vào exported spans |

Các thay đổi chưa commit sẵn trong `app/core/config.py`, `tests/test_observability_integration.py`, các routing files và tài liệu audit cũ không được coi toàn bộ là thay đổi mới của phiên này.

## E. Actual Execution Architecture

```mermaid
flowchart TD
    HTTP[HTTP chat và trusted tenant context] --> Runner[ADK Runner và canonical session]
    Runner --> Root[HybridRootAgent với request budget]
    Root --> CLEF[CLEF và existing routing policy]
    CLEF --> Intent[Intent và reference resolution]
    Intent --> Policy[Adaptive policy và executable gating]
    Policy -->|FAST_PATH| WF[Executable workflow]
    Policy -->|AGENTIC_PATH| Setup[Conditional presentation decision trước model]
    Setup --> Agent[Domain Agent hiện có]
    Policy -->|MIXED_PATH| Parallel[Existing dependency scheduler]
    Parallel --> WF
    Parallel --> Setup
    WF --> Branch[Shared tenant branch lookup]
    Branch --> Facilities[Facilities retrieval sau khi có metadata]
    Facilities --> Evidence[Scoped evidence và structured result]
    Agent --> Skills[Intent skill activation hoặc dynamic discovery]
    Skills --> Callbacks[Budget và model facing projection]
    Callbacks --> Tools[FunctionTools và shared lookup]
    Tools --> Agent
    Agent --> Aggregate[Single aggregation khi nhiều nhánh]
    Evidence --> Aggregate
    Evidence --> Final[Canonical assistant text và structured session state]
    Aggregate --> Final
    Final --> Presentation[Presentation policy]
    Presentation -->|TEXT| Markdown[Markdown đầy đủ]
    Presentation -->|TEMPLATE_UI| Template[BranchComparison builder]
    Setup -->|Explicit custom UI được negotiated| Schema[Relevant schema trong instruction của Domain Agent]
    Schema --> Agent
    Template --> Compiler[Official compiler và validator]
    Presentation -->|Generative UI đã nằm trong agent output| Compiler
    Compiler --> Store[Existing tenant user session surface store]
    Compiler -->|Validation failure| Markdown
    Store --> Response[HTTP response contract hiện có]
    Markdown --> Response
    CLEF -->|Unavailable hoặc uncertain| Fallback[Budgeted LLM routing fallback]
    Fallback --> Policy
    Fallback -->|Unavailable| Clarify[Controlled clarification]
    Clarify --> Final
```

Routing mode SINGLE/MULTI, execution mode SINGLE/PARALLEL/SEQUENTIAL và execution path FAST_PATH/AGENTIC_PATH/MIXED_PATH là các trường riêng. Comparison retrieval hiện SEQUENTIAL vì GraphRAG query cần tên cơ sở chính thức; Mixed branches độc lập dùng scheduler song song. Không gắn nhãn parallel cho hai retrieval có dependency.

Generative stage ở sơ đồ là đường conditional đã tích hợp; không phải phần đã được kiểm chứng live bằng trình duyệt. Workflow không đủ entity có thể được chọn FAST_PATH rồi trả structured status CLARIFICATION; không phát minh ID hoặc âm thầm so sánh hai cơ sở tùy ý.

## F. Runtime Evidence

Artifacts cùng thư mục:

- `adaptive-runtime-benchmark.json`: bốn HTTP requests cuối, response và canonical session state, runtime fingerprint, counts.
- `adaptive-runtime-spans.json`: full-trace span metadata lấy từ Langfuse, gồm invocation/agent spans, không xuất prompt hoặc credentials.
- `adaptive-runtime-verification.json`: checks đã chạy cho root count, generation count, parent integrity, source hash và surface IDs/session state.
- `adaptive-runtime-regression.json`: batch live Agentic/Mixed/clarification/follow-up trước sửa lifecycle cuối.
- `adaptive-runtime-mixed-final.json`: request Mixed cuối sau sửa lifecycle; `adaptive-runtime-before-branch-scope.json` giữ batch cũ để đối chiếu.
- `adaptive-runtime-tests.xml`: JUnit của 68 regression tests.
- `adaptive-runtime-initial-benchmark.json`, `adaptive-runtime-initial-spans.json`: đợt đo đầu được giữ riêng, không dùng thay số đo cuối. Export đầu lọc theo session nên không dùng để kết luận parent integrity.

Đã kiểm tra full trace theo **trace ID**, không chỉ session ID: ADK có thể dùng scoped session khác application root. Cả bốn trace cuối có đúng một logical application root `tbot.chat`; các parent của non-root observations đều có mặt. Application root có thể có physical parent của HTTP instrumentation; không coi physical parent khác null là lỗi.

| Request | Trace ID | Latency | Presentation | Generations |
|---|---|---:|---|---:|
| bench_74f1aac4d25c | bd18179022207c633864eda196f74534 | 8,670s cold | TEMPLATE_UI | 0 |
| bench_131340a4300a | eec1b33aee76938066402b489a554a82 | 3,234s warm | TEMPLATE_UI | 0 |
| bench_bc187299ea95 | f2a19d694b0d3d81113ce1123bb5cb41 | 1,798s warm | TEMPLATE_UI | 0 |
| bench_1b8028cea194 | 9bbc72ebefbeff356bbfbcfa95bfc48e | 1,877s warm | TEXT | 0 |

Tenant kiểm chứng do người dùng cung cấp: `00000000-0000-4000-8000-000000000001`. Nhánh so sánh dùng IDs 1 và 2 **sau khi** resolve từ Business API của tenant này; tests xác minh tenant khác có thể dùng IDs khác.

Payload comparison giữ địa chỉ/trạng thái từ Business API. Facilities của cơ sở 1 ghi chưa xác nhận; evidence sàn thảm được gắn riêng cơ sở 2, có citation và currentness note. Không gán camera/tủ thuốc chung của trung tâm cho mọi cơ sở.

### Live Agentic, follow-up và Mixed Path

| Case | HTTP | Path | LLM calls | Model skill loads | Kết quả |
|---|---:|---|---:|---:|---|
| Địa chỉ cơ sở 2 | 200 | AGENTIC_PATH | 2 | 0 | Activate center-information; exact lookup |
| So sánh cơ sở rồi hỏi học phí ở cơ sở thứ hai | 200 | FAST_PATH rồi AGENTIC_PATH | 0 rồi 2 | 0 | Canonical state giữ branchId 2; activate tuition-consultation |
| So sánh hai cơ sở chưa chỉ rõ | 200 | FAST_PATH, result CLARIFICATION | 0 | 0 | Hỏi rõ tên cơ sở; không tạo bảng hai entity tùy ý |
| Bé 5 tuổi nhút nhát, chỉ rảnh cuối tuần | 200 | AGENTIC_PATH | 5 | 1 | Dynamic discovery khi intent chưa chắc chắn; 33,726s trong batch đã lưu |
| So sánh cơ sở và thủ tục nhập học, bản cuối | 200 | MIXED_PATH | 2 | 0 | 7,314s; 3 retrieval calls; 1 skill activation; không hết budget; bảng và phần tuyển sinh cùng response |

Các case Single/follow-up lấy từ batch trong `adaptive-runtime-regression.json` trước bản sửa private branch lifecycle cuối; case Mixed cuối nằm riêng trong `adaptive-runtime-mixed-final.json`, cùng source hash với bốn Fast Path requests cuối. Batch cũ giữ lại cả bằng chứng Mixed bị giới hạn budget, không dùng kết quả partial đó để tuyên bố hoàn tất.

Mixed request cuối: `mixed_final_4a4c1bc76562`, trace `492995adc1f52e052d523d54a2681c82`. Full trace có 2 generation observations, một application root, đủ parent chain. Canonical response có một A2UI block và một Markdown block chứa kết quả tuyển sinh, không còn thông báo hết budget.

Lỗi lifecycle đã sửa: gọi nested `target_agent.run_async()` rồi chỉ đọc text không có ADK Runner để lưu events của nhánh. Tool responses không vào private session nên model gọi lặp vì không thấy tiến triển. Mỗi nhánh nay dùng public `InMemorySessionService` riêng và append tất cả events trước lượt model tiếp theo. Canonical session chỉ nhận final aggregation; không trộn tool transcript giữa nhánh/tenant. Regression với hai model kiểm soát xác nhận đúng 4 provider calls và không hết shared budget.

## G. Before vs After

Baseline trong hai cột đầu do người dùng cung cấp; không phải được chạy lại từ source cũ trong phiên này.

| Metric | Original | Previous refactor | Runtime integration cuối |
|---|---:|---:|---|
| Generative LLM calls | 6 | 6 | 0 trên cả 4 requests |
| Input tokens | Unknown | 13.698 | 0 generative |
| Output tokens | Unknown | 391 | 0 generative |
| Total tokens | khoảng 30.000 | 14.089 | 0 generative; embedding/CLEF không tính vào số này |
| Cost | $0,009357 | $0,005087 | Không có generative generation cost; chi phí CLEF/embedding chưa định giá |
| Latency | 21,45s | 17,74s | Cold 8,670s; A2UI warm 1,798–3,234s; TEXT warm 1,877s |
| Model-driven skill loads | 2 | 2 | 0 |
| Location FunctionTool calls | 1 | 2 | 0; thay bằng 1 shared domain lookup, 1 directory HTTP GET khi directory đủ field |
| Redundant location retrieval | Có | Có | Không quan sát trong slice cuối |
| Execution path | Legacy agentic | Chưa xác nhận | FAST_PATH có trace |
| Presentation | TEXT observed | TEXT observed | TEMPLATE_UI khi negotiated; TEXT khi disabled |
| A2UI backend payload/validation | Không | Không | PASS |
| Surface ownership persistence | Không có bằng chứng | Không có bằng chứng | Integration test PASS; live session có surface IDs |
| UI displayed in browser | No | No | NOT_VERIFIED |
| Unified trace | Incomplete | Một sample có | 4 full traces, một logical root, non-root parents đầy đủ |

Không tuyên bố P95 hoặc tổng chi phí hệ thống bằng 0. Đợt đo đầu từng có Java directory cold latency cao; đợt cuối directory chỉ khoảng 0,26 giây. Không quy mọi biến thiên latency cho code hoặc Neo4j.

## H. Tests

Kết quả cuối: **68 passed, 0 failed, 0 skipped trong bộ chọn**, 7,06 giây. Dùng Conda interpreter như HTTP runtime. JUnit nằm trong `adaptive-runtime-tests.xml`.

```powershell
$testFiles = @(
  'tests/test_adaptive_hybrid_architecture.py',
  'tests/test_adaptive_runtime_integration.py',
  'tests/test_multilabel_hybrid_root.py',
  'tests/test_multilabel_routing_foundations.py',
  'tests/test_a2ui_generative_ui.py',
  'tests/test_java_catalog_tools.py',
  'tests/test_ingestion_logger.py',
  'tests/test_observability_integration.py',
  'tests/test_tenant_isolation_step2.py',
  'tests/test_ingestion_tool_termination.py',
  'tests/test_graph_qa_retrieval_tools.py'
)
& 'C:/Users/Dat Nguyen/miniconda3/python.exe' -m pytest @testFiles --basetemp .pytest_tmp/adaptive-final-11 --junitxml docs/adaptive-runtime-tests.xml -q --tb=short
```

HTTP integration giữ FastAPI authentication, real ADK Runner, Root Agent, workflow, template/compiler và store; chỉ external I/O được thay. Hai tenant được gọi đồng thời với cùng session name và tên cơ sở nhưng IDs/địa chỉ khác, kiểm tra surface ownership và canonical assistant event. Test tiếp theo dùng “hai cơ sở lúc nãy” trên cùng session.

Loop test dùng model kiểm soát cố tình lặp `search_skills` qua **Runner thật**: provider được gọi đúng 3 lần, tool body chỉ chạy 1 lần, callback chặn call tiếp theo trước execution, budget exhausted có kiểm soát. Đây là mô phỏng loop có chủ đích, không phải benchmark LLM provider thật.

Live benchmark dùng CLEF, Java và GraphRAG thật; không monkeypatch routing/orchestration để tuyên bố E2E. Authenticated internal headers lấy từ cấu hình hiện có; không gửi secrets qua chat hoặc ghi vào export.

Sandbox Windows ban đầu chặn socketpair nội bộ của asyncio, khiến tests treo trước logic test; stack dump xác định `asyncio.windows_events` / `_fallback_socketpair`. Bộ test được chạy lại với quyền cần thiết và temp directory trong repo. Đây không phải timeout của nghiệp vụ.

`ruff` kiểm tra F/E9 trên các module integration chính và verification scripts đã pass. `git diff --check` pass. Scan rộng hơn phát hiện các unused imports có sẵn trong `graphrag_tools.py`; không coi chúng là lỗi runtime mới.

Không tuyên bố toàn repository test suite đều pass: `tests/test_domain_agents_architecture.py` hiện không collect vì import `DIRECT_ROUTES` đã bị bỏ ở refactor trước phiên này; file đó còn kỳ vọng một số tools là NotImplementedError stubs. Không thêm alias giả hoặc bỏ assertions để che lỗi cũ.

## I. Remaining Issues

1. **NOT_VERIFIED: frontend render trực quan.** Công cụ Chrome không được cấp quyền. Static source có renderer cho `comparison_table` và cùng catalog ID, nhưng đây không phải screenshot/render verification.
2. **Cold start còn vượt 7 giây.** Runtime container khởi tạo PostgreSQL/Neo4j/indexes trong request đầu. Đã đo đúng công đoạn; chưa chuyển initialization lifecycle để tránh thay đổi startup/recovery ngoài phạm vi đã xác minh.
3. **GENERATIVE_UI live chưa kiểm chứng.** Conditional path và schema giới hạn đã tích hợp, unit coverage có; chưa có xác nhận browser hoặc live custom-layout response trong đợt cuối.
4. **Metadata-only workflows tiếp tục agentic.** Không coi các workflow học phí/lịch tập/tuyển sinh là executable chỉ vì có trong registry.
5. **GraphRAG scope metadata còn hạn chế.** Public evidence bundle không có structured branch ID. Slice chỉ nhận statement nêu rõ một tên cơ sở chính thức và bỏ ambiguous/general facts; có thể bỏ sót paraphrase nhưng không suy diễn ownership. Chưa có semantic coreference resolver cho mọi cách gọi tự do.
6. **Persistence là process-local theo contract hiện có.** Canonical sessions và surface store chưa durable qua restart. Không tuyên bố Redis/database persistence.
7. **Cancellation của sync Java HTTP đang chạy trong thread** phải chờ HTTP timeout; async deadline ngăn tiếp tục orchestration nhưng không thể giết thread I/O ngay lập tức.
8. **Model context tối ưu có giới hạn.** Projection bỏ audit fields và exact duplicate evidence; chưa thay toàn bộ history bằng semantic compression. Complex Agentic Path vẫn có thể có nhiều token trong budget.
9. **Live multi-tenant không được chạy trên tenant thứ hai** vì chỉ có một tenant được cung cấp; concurrent two-tenant HTTP integration đã pass bằng controlled external adapters.
10. **ADK duplicate metadata** trong Conda và stale architecture tests cần housekeeping riêng; không tự nâng/hạ hoặc cài lại dependency.

## J. Runtime Status Checklist

`LIVE` chỉ các requests thật được lưu trong artifacts. `TEST` là integration/unit có phạm vi đã mô tả, không thay thế live verification.

| Capability | Implemented | Integrated | Tested | Runtime Verified |
|---|---|---|---|---|
| Adaptive Policy | Có | Root production | TEST | LIVE |
| Fast Path | Có | HTTP → Runner → workflow | TEST | LIVE, 4 trace cuối |
| Mixed Path | Có | Existing parallel scheduler | TEST | LIVE: 2 LLM calls, 3 retrieval calls, không hết budget |
| Intent Resolution | Có | Root và domain skill callback | TEST | LIVE |
| Entity Resolution | Có, official names/aliases/location + history references | Shared lookup | TEST, arbitrary IDs | LIVE tenant được cung cấp |
| Workflow Execution | 4 workflow executable | Dispatch thực | TEST | LIVE COMPARE_BRANCHES; static workflows chưa benchmark live |
| Skill Activation | Có, public ADK lifecycle | Factory trước model | TEST | LIVE agentic address/tuition |
| Execution Budget | Có | Root, callbacks, fallback, retry | TEST | LIVE counters; exhaustion cũng đã quan sát ở regression trước |
| Loop Guard | Có | Before-tool và before-model callbacks | Real Runner simulation | Provider loop có chủ đích TEST; không ép live provider lặp vô hạn |
| Context Optimizer | Có | After-tool và before-model copies | TEST | LIVE Agentic path; serialized projection assertion ở TEST |
| GraphRAG Optimization | Có, exact dedup và conservative branch scope | Workflow/model-facing projection | TEST | LIVE scoped/missing evidence |
| Presentation Policy | Có | HTTP final pipeline | TEST | LIVE TEXT/TEMPLATE_UI |
| Template UI | Có, protocol 1.0 | Official compiler/validator/store | HTTP integration | LIVE payload/validation; browser NOT_VERIFIED |
| Generative UI | Conditional, component subset | Explicit-request agentic path | TEST | NOT_VERIFIED live |
| Unified Trace | Có | Application root + automatic ADK + actual custom spans | TEST | LIVE 5 full traces (4 Fast, 1 Mixed) |

Không đánh dấu toàn bộ acceptance criteria COMPLETED: frontend, generative UI live, full repository regression và các giới hạn trên vẫn được ghi rõ.
