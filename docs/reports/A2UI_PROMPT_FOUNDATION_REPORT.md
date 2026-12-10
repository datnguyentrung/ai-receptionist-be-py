# A2UI PROMPT FOUNDATION & TEMPLATE REPORT

**Ngày thực hiện:** 2026-12-11  
**Phạm vi:** `ai-receptionist-be-py` (TBot) — hoàn thiện nền tảng Agent-scoped Prompt-driven A2UI và tạo template thiết kế `a2ui_agent.xml`.

---

## 1. Danh sách file đã tạo, sửa, xóa

| Trạng thái | Đường dẫn | Lý do |
|---|---|---|
| **Tạo mới** | `app/agent/a2ui/a2ui_prompt_template.md` | Template chuyên biệt, tự chứa để sinh nội dung `a2ui_agent.xml` cho từng Agent Tool theo hướng *Intent → Business Situation → Response Mode → Component → Data Mapping → Action → Final Output*. |
| **Tạo mới** | `docs/reports/A2UI_PROMPT_FOUNDATION_REPORT.md` | Báo cáo tổng kết đợt hoàn thiện nền tảng và template. |
| *Không sửa* | `app/generative_ui/instruction.py`, `app/agent/a2ui/common_rules.md` | Đã tối giản sẵn từ đợt refactor trước; không có lỗi hay abstraction dư thừa cần sửa. |

---

## 2. Rà soát code và instruction dư thừa

- **`app/generative_ui/instruction.py` (72 dòng):** Đã rất gọn. Chỉ giữ `DOMAIN_COMPONENTS`, `scoped_components()`, `agent_a2ui_instruction()` (`@lru_cache(maxsize=32)`), và `compose_instruction()`. `DEFERRED_RENDER_INSTRUCTION = ""` và `compact_a2ui_instruction()` được giữ lại để tương thích với `tests/test_adaptive_hybrid_architecture.py`. Không cần tạo thêm class, wrapper hay registry mới.
- **`app/agent/a2ui/common_rules.md` (9 dòng, 2,739 chars):** Đã cô đọng toàn bộ quy tắc dùng chung (output format `<a2ui-json>`, shorthand `{"components":[...],"dataModel":{}}`, binding `@path`, `conversation.continue`, `quick_replies`, `suggestions`, `truncated=true`). Không cần sửa.

---

## 3. Actual Runtime Flow

```mermaid
flowchart TD
    API[app/api/agent_api.py] -->|state: a2ui:enabled, presentation:preference| RT[app/agent/routing/routing_agent.py]
    RT --> SAF[app/agent/domains/skill_agent_factory.py<br/>create_skill_domain_agent]
    SAF -->|base + SKILL.md + QUY TẮC DỮ LIỆU TOOL| CI[app/generative_ui/instruction.py<br/>compose_instruction]
    CI --> AAI[agent_a2ui_instruction<br/>@lru_cache]
    AAI -->|read_text| CR[app/agent/a2ui/common_rules.md]
    AAI -->|read_text| MD[app/agent/domains/*/a2ui_agent.xml]
    AAI -->|scoped_components + catalog.json| SCH[Runtime Scope + JSON Schema + TbotLeadInput]
    CI --> LLM[ADK Agent Inference]
    LLM --> CON[app/generative_ui/compiler.py<br/>constrain_agent_response -> compile_response]
    CON --> VAL[app/generative_ui/validator.py<br/>validate_a2ui_messages]
    VAL --> SVC[app/generative_ui/service.py<br/>GenerativeUiService.compile_and_remember]
```

---

## 4. Cấu trúc, nguyên tắc thiết kế và hướng dẫn sử dụng `a2ui_prompt_template.md`

- **Nguyên tắc:** Tập trung vào **tình huống nghiệp vụ**, không liệt kê Component Catalog hay lặp lại JSON Schema đã inject; không dùng template 9 mục rập khuôn; dùng `BẮT BUỘC`, `TUYỆT ĐỐI KHÔNG`, `NGOẠI LỆ`, `ƯU TIÊN` để kiểm soát hành vi LLM.
- **Cấu trúc XML-style định hướng:**
  - `<a2ui_instruction domain="...">`
    - `<data_scope_and_rendering_policy>`
    - `<domain_specific_rules>` (`<rule topic="...">`, `CARRIED INTENT`, `EDGE CASES`)
    - `<adaptive_response_modes>` (`<mode name="...">` linh hoạt theo nghiệp vụ)
    - `<FINAL_OUTPUT_GENERATION_RULE>`
- **Cách sử dụng:** Đọc đủ 6 nguồn thực tế (`agent.py`, `SKILL.md`, FunctionTool/DTO, `common_rules.md`, `instruction.py`, `catalog.json`) → sinh duy nhất nội dung cho `app/agent/domains/<domain>/a2ui_agent.xml` → tự rà soát theo Checklist ở mục 5 của template.

---

## 5. Requirement Traceability Matrix

| Yêu cầu | Kết quả thực hiện |
|---|---|
| Rà soát và tối giản nền tảng A2UI (`instruction.py`, `common_rules.md`) | Đã rà soát; xác nhận code hiện tại tối giản, không có abstraction dư thừa, không sửa code khi không có lỗi thực sự. |
| Tạo `app/agent/a2ui/a2ui_prompt_template.md` tự chứa | Đã tạo với đầy đủ quy trình, tư duy thiết kế, cấu trúc XML-style, hướng dẫn policy/rules/modes/actions/CTA/final output và checklist. |
| Giữ nguyên kiến trúc runtime & output contract `{"components":[],"dataModel":{}}` | Đã giữ nguyên 100%. |
| Kiểm tra tối thiểu (không gọi LLM, không E2E) | Đã chạy `pytest tests/test_agent_scoped_a2ui.py -q`: **13 passed in 8.40s**. |

---

## 6. Kết quả kiểm tra, giới hạn và technical debt

- **Kết quả kiểm tra:** `pytest tests/test_agent_scoped_a2ui.py -q` → **13 passed in 8.40s** (xác nhận prompt loading, merging, caching và scoped component/action/schema injection hoạt động bình thường).
- **Giới hạn:** Không chạy LLM thật, không chạy Browser E2E, không test submit form hay tạo Lead theo đúng phạm vi yêu cầu.
- **Technical debt còn lại:** Các file `app/agent/domains/*/a2ui_agent.xml` hiện tại vẫn đang ở format cũ (chứa schema lặp và template 9 mục), sẽ được thiết kế lại ở đợt tiếp theo dựa trên `a2ui_prompt_template.md`.

---

## 7. Xác nhận phạm vi không chỉnh sửa

- **TUYỆT ĐỐI KHÔNG** chỉnh sửa bất kỳ file `a2ui_agent.xml` hiện tại nào, Business Instruction (`agent.py`), `SKILL.md`, FunctionTool, DTO hay Business Contract.

---

## 8. Xác nhận template không được inject vào runtime

- `app/agent/a2ui/a2ui_prompt_template.md` là tài liệu hướng dẫn thiết kế ngoại tuyến; `agent_a2ui_instruction()` trong `app/generative_ui/instruction.py` chỉ đọc `common_rules.md` và `domains/<domain>/a2ui_agent.xml`, hoàn toàn không đọc hay inject `a2ui_prompt_template.md`.
