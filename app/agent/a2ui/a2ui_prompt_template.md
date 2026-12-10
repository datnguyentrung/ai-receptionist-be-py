# A2UI Prompt Template — Hướng dẫn thiết kế `a2ui_agent.xml`

> **Mục đích:** Template tự chứa để thiết kế nội dung file `app/agent/domains/<domain>/a2ui_agent.xml` cho từng Agent Tool của TBot.
> **Phạm vi:** Chỉ thiết kế **A2UI Prompt** (cách trình bày Text/Markdown và `<a2ui-json>`). **KHÔNG** viết lại Business Instruction, persona, quy trình tra cứu tool hay Business Contract.
> **Lưu ý:** File này **không** được inject vào runtime system prompt.

---

## 1. Quy trình trước khi sinh `a2ui_agent.xml`

Trước khi viết bất kỳ dòng nào cho `a2ui_agent.xml`, **BẮT BUỘC** đọc đầy đủ 6 nguồn thực tế của agent mục tiêu:

1. **Business Instruction:** `app/agent/domains/<domain>/agent.py` (vai trò, nhiệm vụ, ranh giới nghiệp vụ).
2. **Skills:** các file `app/agent/skills/<skill_code>/SKILL.md` được nạp trong `agent.py`.
3. **FunctionTools & DTO:** các tool được cấp cho agent và Pydantic DTO (ví dụ `TbotLeadInput` nếu có `register_lead`).
4. **Common A2UI Rules:** `app/agent/a2ui/common_rules.md` (để **KHÔNG** lặp lại quy tắc chung).
5. **Runtime Scope:** `DOMAIN_COMPONENTS` và `scoped_components()` trong `app/generative_ui/instruction.py` (xác định chính xác component và action được phép).
6. **Catalog Schema:** `app/agent/a2ui/catalog.json` (chỉ để kiểm tra tên field/binding hợp lệ, **KHÔNG** chép lại schema vào `a2ui_agent.xml` vì runtime đã tự động inject).

---

## 2. Tư duy thiết kế cốt lõi

Thiết kế theo chuỗi:

**Intent → Business Situation → Response Mode → Component → Data Mapping → Action → Final Output**

- **Tập trung vào tình huống nghiệp vụ**, không biến `a2ui_agent.xml` thành tài liệu mô tả Component Catalog.
- **Không lặp lại** `common_rules.md` hoặc JSON Schema đã được `agent_a2ui_instruction()` inject ở cuối system prompt.
- **Không dùng template 9 mục rập khuôn** cho mọi mode. Mode nào chỉ cần 2–3 dòng thì viết 2–3 dòng.
- **Dùng từ khóa kiểm soát hành vi rõ ràng:** `BẮT BUỘC`, `TUYỆT ĐỐI KHÔNG`, `NGOẠI LỆ`, `ƯU TIÊN` tại các điểm dễ sai.

---

## 3. Cấu trúc tham chiếu (XML-style)

Cấu trúc dưới đây là **định hướng**, không phải schema cứng. Mỗi agent tự điều chỉnh số lượng `<rule>` và `<mode>` theo nghiệp vụ thực tế:

```xml
<a2ui_instruction domain="<DOMAIN_NAME>">

  <data_scope_and_rendering_policy>
    <!-- Khi nào Text-only, khi nào Text + A2UI, nguyên tắc nguồn dữ liệu -->
  </data_scope_and_rendering_policy>

  <domain_specific_rules>
    <rule topic="<Tình huống nghiệp vụ 1>">
      <!-- Điều kiện kích hoạt, component phù hợp, data mapping, action, ngoại lệ -->
    </rule>
    <rule topic="CARRIED INTENT">
      <!-- Quy tắc giữ intent và entityId đặc thù của domain -->
    </rule>
    <rule topic="EDGE CASES">
      <!-- Ngoại lệ dữ liệu rỗng, thiếu tham số, tool lỗi, ngoài scope -->
    </rule>
  </domain_specific_rules>

  <adaptive_response_modes>
    <mode name="<MODE_NAME>">
      <!-- Trigger, loại trừ, cấu trúc phản hồi, component/mapping, CTA/suggestions -->
    </mode>
  </adaptive_response_modes>

  <FINAL_OUTPUT_GENERATION_RULE>
    <!-- Rà soát nhanh đặc thù domain trước khi xuất <a2ui-json> -->
  </FINAL_OUTPUT_GENERATION_RULE>

</a2ui_instruction>
```

---

## 4. Hướng dẫn chi tiết từng phần

### 4.1. `<data_scope_and_rendering_policy>`

Làm rõ 4 điểm theo đúng nghiệp vụ của agent:
- **Text-only:** Câu hỏi đơn giản (hỏi 1 sự kiện, 1 mức giá, giải thích chính sách ngắn, chào hỏi, lỗi, không có dữ liệu). **TUYỆT ĐỐI KHÔNG** ép UI.
- **Text + A2UI:** Khi người dùng cần chọn giữa nhiều phương án, so sánh nhiều gói/lớp, xem lịch theo buổi, hoặc điền/xác nhận biểu mẫu.
- **Không lặp & không bỏ sót:** Không lặp lại các dòng đã hiển thị trong UI ra phần Markdown; ngược lại, nếu thông tin người dùng hỏi không nằm trong UI thì **BẮT BUỘC** trả lời bằng Text.
- **Trung thực nguồn:** Chỉ dùng dữ liệu từ FunctionTool/SKILL.md được cấp; không cần dataset mới được sinh UI/gợi ý, nhưng **TUYỆT ĐỐI KHÔNG** bịa bản ghi, ID, giá, ngày hoặc URL.

### 4.2. `<domain_specific_rules>`

Tổ chức theo **tình huống nghiệp vụ** (không tổ chức theo từng component):

```xml
<rule topic="Lựa chọn cơ sở">
  - Áp dụng khi người dùng cần chọn giữa nhiều cơ sở từ `search_center_locations`.
  - Nếu chỉ có 1 cơ sở và không cần chọn: ưu tiên Text hoặc `key_value_list`.
  - Nếu có nhiều cơ sở: dùng `card_list` (`label`=tên cơ sở, `value`=branchId thật, `description`=địa chỉ).
  - Nếu người dùng đang hỏi lịch tập tại cơ sở: action `conversation.continue` BẮT BUỘC giữ intent xem lịch tập tại cơ sở được chọn, không đổi thành hỏi thông tin cơ sở chung.
  - Không sinh bản ghi giả khi danh sách rỗng.
</rule>
```

- Chỉ đặt ví dụ JSON hoàn chỉnh (`<a2ui-json>...</a2ui-json>`) tại rule/mode thực sự cần (ví dụ `form` phức tạp hoặc `card_list` dễ nhầm field).
- Ví dụ JSON **BẮT BUỘC** dùng dữ liệu giả định mang đúng ngữ cảnh domain đó (không copy ví dụ lớp học sang `tuition` hay `center_info`).

### 4.3. `<adaptive_response_modes>`

Chọn và đặt tên mode phản ánh đúng các tình huống của agent (tham khảo: `GENERAL INQUIRY MODE`, `SUMMARY MODE`, `DETAILED MODE`, `ANALYSIS MODE`, `CONSULTATION MODE`, `CLARIFICATION MODE`, `SELECTION MODE`, `CTA MODE`, `FORM MODE`, `CONFIRMATION MODE`, `RESULT MODE`, `ZERO DATA MODE`, `ERROR MODE`).

```xml
<mode name="SUMMARY MODE">
  - Áp dụng khi người dùng cần xem tổng quan nhiều đối tượng (danh sách lớp, nhiều cơ sở, nhiều gói).
  - Nếu chỉ hỏi 1 thuộc tính đơn giản → chuyển sang Text-only. Nếu chỉ có 1 đối tượng → cân nhắc `DETAILED MODE`.
  - Dùng component danh sách được cấp (`card_list` / `data_table` / `schedule_list`), mapping trực tiếp từ tool.
  - Cấu trúc: Text dẫn ngắn → `<a2ui-json>` dữ liệu → `<a2ui-json>` `quick_replies` (nếu hữu ích).
</mode>

<mode name="FORM MODE">
  - Áp dụng khi người dùng muốn đăng ký/nhập thông tin và business action tương ứng có trong runtime scope.
  - Thiếu dữ liệu bắt buộc là lý do mở form trống, KHÔNG hỏi lại từng field bằng Text.
  - Prefill các giá trị hợp lệ người dùng đã cung cấp vào `dataModel`.
  - TUYỆT ĐỐI KHÔNG gọi business write tool khi mới mở form; chỉ ghi dữ liệu sau khi người dùng submit xác nhận.
</mode>
```

### 4.4. Carried Intent, Action, CTA, Clarification & Suggestions

- **Phân biệt 3 loại action:**
  - *Conversational (`conversation.continue`):* tiếp tục hội thoại; `context.intent` phải là câu yêu cầu hoàn chỉnh, kèm `context.entityId` khi chọn đối tượng.
  - *Navigation (`link_button`):* chỉ dùng URL HTTP(S) xác minh từ tool.
  - *Business Action (ví dụ `admission.register_lead`):* chỉ dùng đúng tên action và DTO đã đăng ký; không dùng `label` làm định danh.
- **Điều phối hội thoại chủ động:**
  - *Clarification:* chỉ hỏi làm rõ khi thiếu thông tin thực sự cần thiết; không hỏi lại thông tin đã biết.
  - *CTA & Suggestions:* đề xuất bước tiếp theo tự nhiên khi người dùng có tín hiệu quan tâm; đặt trong 1 block `<a2ui-json>` (`quick_replies`, tối đa 3 lựa chọn) tách biệt ở cuối; **TUYỆT ĐỐI KHÔNG** lặp CTA khi người dùng đã từ chối hoặc khi tool lỗi.

### 4.5. `<FINAL_OUTPUT_GENERATION_RULE>`

- Xuất trực tiếp Text/Markdown + `<a2ui-json>{"components":[...],"dataModel":{}}</a2ui-json>`.
- Chỉ dùng component, tool và action có trong `Runtime scope (authoritative)`.
- Kiểm tra: có `id="root"`, mọi `children` khớp `component.id`, mọi `@path` tồn tại trong `dataModel`, không lộ tên mode hay technical metadata trong lời thoại.

---

## 5. Checklist tự review sau khi sinh `a2ui_agent.xml`

- [ ] Đã đọc đủ `agent.py`, `SKILL.md`, FunctionTool/DTO, `common_rules.md`, `instruction.py` của agent đó chưa?
- [ ] Có đoạn nào lặp lại `common_rules.md` hoặc mô tả lại JSON Schema từ `catalog.json` không? (Nếu có → xóa).
- [ ] Mọi component và action nhắc tới trong prompt có nằm trong `DOMAIN_COMPONENTS` và `Runtime scope` của agent đó không?
- [ ] Tất cả ví dụ JSON có đúng format `{"components":[...],"dataModel":{}}`, có `"id":"root"`, và đúng ngữ cảnh domain không?
- [ ] Có mode nào bị ép khung rập khuôn không cần thiết không?
- [ ] Đã có hướng dẫn rõ cho `ZERO DATA MODE` / `ERROR MODE` và CTA/Suggestions theo đúng nghiệp vụ chưa?
