# AUDIT — A2UI PROMPT ARCHITECTURE & RUNTIME DEPENDENCIES

**Ngày thực hiện:** 2026-12-10  
**Phạm vi:** `ai-receptionist-be-py` (TBot) — rà soát kiến trúc prompt A2UI sau đợt refactor *Agent-scoped Prompt-driven A2UI*.  
**Nguyên tắc:** Chỉ audit và báo cáo từ source code và evidence thực tế; không sửa code/prompt, không chạy LLM hay Browser E2E.

---

## Tóm tắt điều hành (Executive Summary)

1. **Có thể thay đổi toàn bộ nội dung và cấu trúc `a2ui_agent.xml` (kể cả chuyển sang XML-style, bỏ template 9 mục, bỏ schema trùng lặp) mà KHÔNG cần sửa code Python hay Frontend**, vì `agent_a2ui_instruction()` trong `app/generative_ui/instruction.py` đọc nguyên văn file Markdown (`read_text`) và nối chuỗi, hoàn toàn không parse heading hay tên Response Mode.
2. **Lưu ý vận hành khi sửa prompt:** `agent_a2ui_instruction()` dùng `@lru_cache(maxsize=32)` và `_load_single_skill_instruction()` dùng `@lru_cache(maxsize=64)` — sửa file `a2ui_agent.xml`, `common_rules.md` hoặc `SKILL.md` yêu cầu **restart process hoặc gọi `.cache_clear()`**.
3. **Chất lượng prompt hiện tại:** Các file `a2ui_agent.xml` đang bị phình to bởi **3 nguồn trùng lặp**:
   - Lặp lại danh sách `Input bắt buộc / Tùy chọn / Binding / Action` của từng component (đã được `agent_a2ui_instruction()` inject đầy đủ từ `catalog.json` ở cuối prompt).
   - Lặp lại `common_rules.md` trong từng domain (`CARRIED_INTENT_RULES`, `FINAL_OUTPUT_GENERATION_RULES`, `DATA_SCOPE_AND_RENDERING_POLICY`).
   - Template **9 mục rập khuôn** cho mọi Response Mode (kể cả những mode chỉ trả về Text như `ELIGIBILITY_MODE`, `FEE_MODE`, `KNOWLEDGE_MODE`, `POLICY_MODE`, `GREETING_MODE`).
   - Có **ví dụ copy sai domain** (ví dụ `tuition/a2ui_agent.xml` và `center_info/a2ui_agent.xml` dùng ví dụ `key_value_list` là `"Lớp": "Thiếu nhi"`, `quick_replies` là `"Xem lịch lớp class-source-id"`, `ZERO_DATA_MODE` ở mọi domain đều dùng ví dụ `"Chưa tìm thấy lớp phù hợp. Bạn muốn đổi khung giờ nào?"`).
4. **Phương án khuyến nghị:** **Phương án 2 — Prompt Refactor + Minimal Code Changes** (chuẩn hóa `a2ui_agent.xml` theo phong cách cấu trúc rõ ràng, bỏ trùng lặp; giữ nguyên output contract `{"components":[...],"dataModel":{}}` nhưng có thể cân nhắc bổ sung/mở allowlist 1–2 component nếu nghiệp vụ cần, chưa cần viết lại compiler hay thêm Custom Component).

---

## A. Actual Current Architecture

```mermaid
flowchart TD
    U[User Request / Action Event] --> API[app/api/agent_api.py]
    API -->|state: a2ui:enabled, presentation:preference| RT[app/agent/routing/routing_agent.py]
    RT -->|CLEF Routing & ExecutionPlan| SAF[app/agent/domains/skill_agent_factory.py<br/>create_skill_domain_agent]
    SAF -->|base_instruction + SKILL.md + QUY TẮC DỮ LIỆU TOOL| CI[app/generative_ui/instruction.py<br/>compose_instruction]
    CI -->|if a2ui:enabled & != TEXT_ONLY| AAI[agent_a2ui_instruction<br/>@lru_cache]
    AAI -->|read_text| CR[app/agent/a2ui/common_rules.md]
    AAI -->|read_text| MD[app/agent/domains/*/a2ui_agent.xml]
    AAI -->|scoped_components + catalog.json| SCH[Runtime Scope + JSON Schema + TbotLeadInput]
    CI --> LLM[ADK Agent / Gemini Inference]
    LLM -->|Text/Markdown + &lt;a2ui-json&gt;| CON[app/generative_ui/compiler.py<br/>constrain_agent_response]
    CON --> CMP[compile_response]
    CMP -->|json.loads + inject catalogId & surfaceId| SDK[Official A2UI SDK<br/>DirectJsonFormatFactory]
    SDK --> VAL[app/generative_ui/validator.py<br/>validate_a2ui_messages]
    VAL --> SVC[app/generative_ui/service.py<br/>GenerativeUiService.compile_and_remember]
    SVC -->|SSE content_block + final| FE[Frontend Renderer<br/>TaekLink-web]
```

### Chi tiết cơ chế đọc, cache, merge và inject

| Bước | Thành phần / File | Cơ chế thực tế |
|---|---|---|
| 1. Nạp `SKILL.md` | `app/agent/domains/skill_agent_factory.py` (`_load_single_skill_instruction`, `_load_domain_skill_instructions`) | Đọc từ `app/agent/skills/<code >/SKILL.md` qua `google.adk.skills.load_skill_from_dir`. Cache RAM bằng `@lru_cache(maxsize=64)`. |
| 2. Nối Base + Skill + Tool Rule | `create_skill_domain_agent()` | Nối chuỗi: `base_instruction` (hằng số trong `agent.py`) + `\n\n[HƯỚNG DẪN SKILL]\n` + `skill_instructions` + `\n\n[QUY TẮC DỮ LIỆU TOOL]\n...`. |
| 3. Nạp `common_rules.md` + `a2ui_agent.xml` + Schema | `app/generative_ui/instruction.py` (`agent_a2ui_instruction`) | Đọc nguyên văn `COMMON_PATH` và `PROMPT_ROOT / domain / "a2ui_agent.xml"` bằng `.read_text(encoding="utf-8")`. Cache RAM bằng `@lru_cache(maxsize=32)` theo `(agent_name, tool_names)`. |
| 4. Thứ tự merge thực tế | `compose_instruction()` & `instruction_provider()` | `base_instruction` -> `[HƯỚNG DẪN SKILL]` -> `[QUY TẮC DỮ LIỆU TOOL]` -> `common_rules.md` -> `a2ui_agent.xml` -> `## Runtime scope (authoritative)` (danh sách tool, action, component JSON schema, `businessInput` schema) -> (nếu đa nhánh) ghi chú `adaptive:branch_scope`. |
| 5. Scope điều kiện | `compose_instruction()` | Nếu `not context.state.get("a2ui:enabled", False)` hoặc `preference == "TEXT_ONLY"` hoặc `agent_name is None`: chỉ trả `base_instruction + "\nAnswer in Text/Markdown only. Do not emit UI protocol blocks."`. |

---

## B. Prompt Inventory

| Agent Tool | Business Instruction | A2UI Instruction | Modes trong `a2ui_agent.xml` | Components (`DOMAIN_COMPONENTS`) | Actions | Kích thước (`a2ui_agent.xml` / Merged A2UI) |
|---|---|---|---|---|---|---|
| `ADMISSION_AGENT` | `app/agent/domains/admission/agent.py` + skills (`admission-consultation`, `trial-consultation`, ...) | `app/agent/domains/admission/a2ui_agent.xml` | `ELIGIBILITY_MODE`, `CONSULTATION_MODE`, `TRIAL_MODE`, `FORM_MODE`, `RESULT_MODE`, `ZERO_DATA_MODE / ERROR_MODE` | `stack`, `markdown`, `card_list`, `key_value_list`, `quick_replies`, `action_button`, `form`, `text_input`, `phone_input`, `date_picker`, `email_input` (5 form/input chỉ bật khi có `register_lead`) | `conversation.continue`, `admission.register_lead` (khi có `register_lead`) | **12,313 chars** (164 dòng) / **23,224 chars** |
| `TUITION_AGENT` | `app/agent/domains/tuition/agent.py` | `app/agent/domains/tuition/a2ui_agent.xml` | `FEE_MODE`, `COMPARISON_MODE`, `CALCULATION_MODE`, `PAYMENT_POLICY_MODE`, `ZERO_DATA_MODE / ERROR_MODE` | `stack`, `markdown`, `data_table`, `key_value_list`, `quick_replies`, `action_button` | `conversation.continue` | **7,345 chars** (111 dòng) / **13,790 chars** |
| `TRAINING_AGENT` | `app/agent/domains/training/agent.py` | `app/agent/domains/training/a2ui_agent.xml` | `SCHEDULE_MODE`, `DETAIL_MODE`, `KNOWLEDGE_MODE`, `POLICY_MODE`, `ZERO_DATA_MODE / ERROR_MODE` | `stack`, `markdown`, `schedule_list`, `key_value_list`, `quick_replies`, `action_button` | `conversation.continue` | **7,368 chars** (111 dòng) / **13,799 chars** |
| `CENTER_INFO_AGENT` | `app/agent/domains/center_info/agent.py` | `app/agent/domains/center_info/a2ui_agent.xml` | `GENERAL_MODE`, `LOCATION_SELECTION_MODE`, `COACH_MODE`, `CONTACT_MODE`, `ZERO_DATA_MODE / ERROR_MODE` | `stack`, `markdown`, `card_list`, `key_value_list`, `quick_replies`, `link_button`, `action_button` | `conversation.continue` | **7,740 chars** (118 dòng) / **14,512 chars** |
| `CHATCHIT_AGENT` | `app/agent/domains/chatchit/agent.py` | `app/agent/domains/chatchit/a2ui_agent.xml` | `GREETING_MODE`, `GUIDANCE_MODE`, `HUMAN_SUPPORT_MODE`, `ZERO_DATA_MODE / ERROR_MODE` | `quick_replies`, `action_button` | `conversation.continue` | **5,100 chars** (72 dòng) / **9,658 chars** |
| `INGESTION_AGENT` | `app/agent/domains/ingestion/agent.py` | `app/agent/domains/ingestion/a2ui_agent.xml` | `PROGRESS_MODE`, `REVIEW_MODE`, `ZERO_DATA_MODE / ERROR_MODE` | `()` (Text-only) | `conversation.continue` (nhưng không có UI component) | **3,082 chars** (42 dòng) / **6,053 chars** |
| *Common Rules* | — | `app/agent/a2ui/common_rules.md` | — | — | — | **2,739 chars** (9 dòng) |

*Lưu ý: `app/agent/skills/ingestion/prompts/*/a2ui_agent.xml` (4 file) là policy riêng cho các sub-step nội bộ của ingestion, không đi qua `agent_a2ui_instruction()`.*

---

## C. Prompt Dependency Matrix

| Thành phần | Phụ thuộc prompt như thế nào | File / Class / Function | Rủi ro khi sửa prompt |
|---|---|---|---|
| **Prompt Loader & Merger** | Chỉ đọc nguyên văn file UTF-8, không parse heading/XML/mode. | `app/generative_ui/instruction.py` (`agent_a2ui_instruction`, `compose_instruction`) | **Thấp.** Cần restart/clear `@lru_cache` để nhận nội dung mới. |
| **Component Allowlist & Schema Injector** | Độc lập với `a2ui_agent.xml`. Đọc `DOMAIN_COMPONENTS` và `scoped_components()` để lọc `catalog.json`. | `app/generative_ui/instruction.py` (`DOMAIN_COMPONENTS`, `scoped_components`) | **Trung bình.** Nếu prompt mới nhắc tới component chưa có trong `DOMAIN_COMPONENTS`, validator sẽ reject block UI đó. |
| **Business DTO Schema** | Tự động inject `TbotLeadInput.model_json_schema()` khi `ADMISSION_AGENT` có tool `register_lead`. | `app/generative_ui/instruction.py` -> `app/agent/tools/lead_registration_tools.py` (`TbotLeadInput`) | **Cao nếu lệch tên field.** `validator.py` kiểm tra `@path` phải khớp `TbotLeadInput.model_fields`. |
| **Compiler & SDK Parser** | Chỉ tìm thẻ `<a2ui-json>...</a2ui-json>` và parse JSON `{"components":[...],"dataModel":{}}`. | `app/generative_ui/compiler.py` (`compile_response`, `constrain_agent_response`) | **Cao nếu đổi format JSON** hoặc đổi tên thẻ `<a2ui-json>`. |
| **Semantic Validator** | Kiểm tra `id == "root"`, `children` tồn tại, `allowedChildren`, `@path` có trong `dataModel`, `action` thuộc `allowed_actions`, `conversation.continue` có `context.intent`. | `app/generative_ui/validator.py` (`validate_a2ui_messages`) | **Cao nếu prompt hướng dẫn sai cấu trúc** (ví dụ thiếu `root`, thiếu `dataModel` cho `@path`, hoặc dùng action ngoài scope). |
| **Action Registry & Executor** | Thực thi `conversation.continue` và `admission.register_lead` (yêu cầu `form` + `submit` + JWT/tenant). | `app/generative_ui/action_registry.py`, `app/generative_ui/service.py` (`authorize_action`, `execute_business_action`) | **Cao nếu prompt tự đặt tên action mới** chưa đăng ký. |

---

## D. Prompt Quality Review

### Các vấn đề chung trên toàn bộ 6 file `a2ui_agent.xml`
1. **Lặp lại schema đã inject (Bloat ~40-50% dung lượng):** Mục `## UI_COMPONENT_MAPPING` trong cả 6 file đều liệt kê lại `Input bắt buộc`, `Tùy chọn`, `Binding @path`, `Action` cho từng component — trong khi `agent_a2ui_instruction()` đã inject nguyên văn JSON Schema của các component đó ở cuối prompt.
2. **Lặp lại `common_rules.md`:** Các mục `## DATA_SCOPE_AND_RENDERING_POLICY`, `## CARRIED_INTENT_RULES`, và `## FINAL_OUTPUT_GENERATION_RULES` lặp lại gần như nguyên văn nội dung đã có trong `common_rules.md`.
3. **Template 9 mục rập khuôn:** Mọi mode đều ép đủ 9 dòng (`1. Intent...` đến `9. Ví dụ...`), kể cả khi mode đó chỉ trả về Text (`ELIGIBILITY_MODE`, `FEE_MODE`, `PAYMENT_POLICY_MODE`, `KNOWLEDGE_MODE`, `POLICY_MODE`, `GENERAL_MODE`, `GREETING_MODE`, `HUMAN_SUPPORT_MODE`) — khiến dòng 7 (`Action/carried intent`) và dòng 8 (`Suggestions/CTA`) bị copy-paste giống hệt nhau.
4. **Ví dụ copy sai domain (Cross-domain pollution):**
   - `tuition/a2ui_agent.xml` và `center_info/a2ui_agent.xml`: ví dụ `key_value_list` lại ghi `{"key":"Lớp","value":"Thiếu nhi"}`; ví dụ `quick_replies` và `action_button` lại ghi `"Xem lịch lớp class-source-id"`.
   - Cả 6 file ở `ZERO_DATA_MODE / ERROR_MODE` đều copy nguyên một ví dụ: *“Chưa tìm thấy lớp phù hợp. Bạn muốn đổi khung giờ nào?”* — hoàn toàn sai ngữ cảnh với `TUITION_AGENT`, `CENTER_INFO_AGENT`, `CHATCHIT_AGENT`, `INGESTION_AGENT`.

### Đánh giá nhanh từng agent
- **`ADMISSION_AGENT` (12,313 chars):** Quá dài do 11 component mapping + 6 mode x 9 mục + 2 ví dụ lớn. Tuy nhiên phần `FORM_MODE` có các lưu ý thực tế rất giá trị (như tránh nhầm `id="birthDate"` với `component="date_picker"`, không gọi `register_lead` khi mới mở form).
- **`TUITION_AGENT` (7,345 chars):** `FEE_MODE` và `PAYMENT_POLICY_MODE` chỉ dùng Text nhưng vẫn bị ép khung 9 mục. Thiếu hướng dẫn CTA chuyển tiếp sang đăng ký học thử hoặc hỏi lịch lớp sau khi xem học phí.
- **`TRAINING_AGENT` (7,368 chars):** `KNOWLEDGE_MODE` và `POLICY_MODE` chỉ dùng Text. `SCHEDULE_MODE` có lưu ý tốt về việc không bịa ngày cho lịch tuần.
- **`CENTER_INFO_AGENT` (7,740 chars):** Ví dụ `key_value_list`, `quick_replies`, `action_button` bị copy từ Admission/Training.
- **`CHATCHIT_AGENT` (5,100 chars):** Chỉ có `quick_replies` và `action_button`, nhưng vẫn mang theo khung `CARRIED_INTENT_RULES` nhắc tới `Card` và `link_button` (không có trong scope).
- **`INGESTION_AGENT` (3,082 chars):** Không có component nào (`()`), nhưng vẫn chứa `CARRIED_INTENT_RULES` và `ZERO_DATA_MODE` nói về "lớp phù hợp".

---

## E. Merged System Prompt Breakdown

Dựa trên evidence thực tế tại `TaekLink-web/docs/reports/evidence/LIVE_A2UI_ATTEMPT_03.system_1.actual.md` (260 dòng, `ADMISSION_AGENT` với `register_lead`):

1. **Business Instruction (`agent.py`):** Dòng 1–27 (vai trò, 4 nhiệm vụ chính, nguyên tắc thực thi).
2. **Selected Skills (`SKILL.md`):** Dòng 28–73 (`[HƯỚNG DẪN SKILL]` — `admission-consultation`, `trial-consultation`).
3. **Tool Data Rules (`skill_agent_factory.py`):** Dòng 74–76 (`[QUY TẮC DỮ LIỆU TOOL]`).
4. **Common Rules (`common_rules.md`):** Dòng 78–86 (2,739 chars).
5. **Domain A2UI Instruction (`admission/a2ui_agent.xml`):** Dòng 89–252 (12,313 chars).
6. **Runtime Scope (`instruction.py`):** Dòng 255–257 (liệt kê `Agent`, `tools`, `actions`).
7. **Component Schema (`catalog.json` subset):** Dòng 258 (JSON schema của 11 component + `$defs`).
8. **Business DTO Schema (`TbotLeadInput`):** Dòng 258 (nằm trong key `businessInput`).
9. **Agent Identity Suffix (ADK):** Dòng 260 (`You are an agent. Your internal name is "ADMISSION_AGENT"...`).

*Ghi chú: Không có tokenizer cục bộ trong repo nên báo cáo dùng đơn vị ký tự (chars) và dòng từ file thực tế; không gọi LLM để đo token.*

---

## F. Change Impact Matrix

| Thay đổi đề xuất | Chỉ sửa Markdown? | Cần sửa Python? | Cần sửa Frontend? | File liên quan | Lý do |
|---|---|---|---|---|---|
| Bỏ template 9 mục | **Có** | Không | Không | `app/agent/domains/*/a2ui_agent.xml` | Code không parse mode hay heading. |
| Chuyển cấu trúc Markdown sang XML-style | **Có** | Không | Không | `app/agent/domains/*/a2ui_agent.xml` | `agent_a2ui_instruction()` chỉ `read_text()`. |
| Loại bỏ schema trùng lặp | **Có** | Không | Không | `app/agent/domains/*/a2ui_agent.xml` | Schema đã được inject tự động ở `## Runtime scope`. |
| Thiết kế lại Adaptive Response Modes | **Có** | Không | Không | `app/agent/domains/*/a2ui_agent.xml` | Mode nằm hoàn toàn trong Markdown. |
| Bổ sung CTA, clarification và selection | **Có** | Không | Không | `app/agent/domains/*/a2ui_agent.xml` | Dùng `conversation.continue`, `quick_replies`, `action_button` có sẵn. |
| Thay đổi component được phép | Không | **Có** | Không (nếu đã có trong `catalog.json` & FE) | `app/generative_ui/instruction.py` (`DOMAIN_COMPONENTS`, `scoped_components`) | Allowlist nằm ở `DOMAIN_COMPONENTS`. |
| Đơn giản hóa Shorthand JSON (VD: `{"type":"...","data":[...]}`) | Không | **Có** | Không (nếu compiler dịch về `1.0`) | `app/generative_ui/compiler.py` (`compile_response`) | `compile_response` hiện chỉ nhận `{"components":[...],"dataModel":{}}` hoặc wire `1.0`. |
| Bổ sung Custom Component cấp nghiệp vụ | Không | **Có** | **Có** | `catalog.json`, `instruction.py`, `validator.py`, `TaekLink-web` renderer | Phải khai báo schema, allowlist, validation và React component. |

---

## G. Phương án Refactor đề xuất

| Tiêu chí | 1. Prompt-only Refactor | 2. Prompt Refactor + Minimal Code Changes *(Khuyến nghị)* | 3. Prompt Refactor + Business-level Shorthand/Custom Components |
|---|---|---|---|
| **Phạm vi** | Chỉ viết lại 6 file `a2ui_agent.xml` (và tinh gọn `common_rules.md`). | Viết lại `a2ui_agent.xml` + tinh chỉnh nhỏ `DOMAIN_COMPONENTS` (nếu cần) hoặc `instruction.py`. | Thêm lớp dịch shorthand mới trong `compiler.py` + custom component ở BE & FE. |
| **Độ phức tạp & Rủi ro** | Rất thấp. Không chạm runtime/validator/FE. | Thấp. Giữ nguyên contract `{"components":[...],"dataModel":{}}` đã pass E2E. | Cao. Dễ phát sinh bug ở compiler, validator, và đồng bộ FE. |
| **Tiết kiệm token** | Giảm ~40–50% dung lượng `a2ui_agent.xml` nhờ bỏ schema lặp & template 9 mục. | Giảm ~40–50% dung lượng `a2ui_agent.xml`. | Giảm thêm ở output token, nhưng tăng chi phí bảo trì code. |
| **Khuyến nghị** | Phù hợp nếu không cần thêm component nào. | **Phù hợp nhất cho TBot hiện tại.** Đạt được toàn bộ mục tiêu phong cách MB Bank (intent-driven, XML-style, adaptive modes thực chất, CTA rõ ràng) với rủi ro gần như bằng 0. | Chưa cần thiết; chỉ nên làm khi có bằng chứng LLM thường xuyên lỗi ID/binding dù prompt đã tinh gọn. |

---

## H. Recommended Target Structure (Ví dụ cho `ADMISSION_AGENT`)

Cấu trúc đề xuất dùng XML-style tags để tách bạch ranh giới cho LLM, loại bỏ hoàn toàn phần mô tả lại schema và quy tắc chung:

```xml
<domain_a2ui_policy agent="ADMISSION_AGENT">
  <rendering_principles>
    - Chỉ dùng dữ liệu từ tool/skill được cấp; không lặp lại nội dung card/form trong lời thoại.
    - Câu hỏi đơn giản hoặc thiếu dữ liệu: trả lời Text/Markdown trực tiếp, không ép UI.
  </rendering_principles>

  <adaptive_modes>
    <mode name="ELIGIBILITY" trigger="Hỏi điều kiện nhập học, độ tuổi">
      <output>Text/Markdown trực tiếp từ `search_admission_knowledge` (không gọi `recommend_class`).</output>
      <cta>Tùy chọn `quick_replies` gợi ý xem lớp phù hợp hoặc chính sách học thử.</cta>
    </mode>

    <mode name="CLASS_CONSULTATION" trigger="Chủ động nhờ gợi ý/chọn lớp">
      <output>1 câu dẫn + `card_list` từ `recommend_class` (`label`=tên lớp, `value`=ID thật, `description`=lịch/mục tiêu).</output>
      <cta>Thêm `action_button` hoặc `quick_replies` với `conversation.continue` kèm `entityId` nếu cần xem chi tiết/đăng ký.</cta>
    </mode>

    <mode name="TRIAL_POLICY" trigger="Hỏi học thử, thủ tục đăng ký">
      <output>Text hoặc `key_value_list` tóm tắt quy trình từ `search_trial_policy` / `search_registration_process`.</output>
      <cta>Gợi ý `quick_replies` chuyển sang điền form đăng ký nếu phụ huynh muốn ghi danh.</cta>
    </mode>

    <mode name="REGISTRATION_FORM" trigger="Muốn điền form đăng ký/học thử (khi có `register_lead`)">
      <output>1 câu hướng dẫn + `form` (`action`: `admission.register_lead`, `children`: `["fullName","phoneNumber","birthDate"]`, tùy chọn `"email"`).</output>
      <binding>Khởi tạo `dataModel.form` với chuỗi rỗng `""`. Lưu ý `date_picker` có `id="birthDate"`.</binding>
      <guard>Không gọi `register_lead` chỉ để mở form. Guest xem được nhưng phải đăng nhập mới submit được.</guard>
    </mode>

    <mode name="REGISTRATION_RESULT" trigger="Đã có kết quả từ `register_lead`">
      <output>Text xác nhận theo đúng trạng thái tool (`REGISTERED` mới báo thành công).</output>
    </mode>

    <mode name="ZERO_DATA_OR_ERROR" trigger="records rỗng hoặc tool lỗi">
      <output>Text-only nêu rõ phạm vi chưa tra được và gợi ý đổi điều kiện tìm kiếm. Không tạo UI dữ liệu.</output>
    </mode>
  </adaptive_modes>
</domain_a2ui_policy>
```
