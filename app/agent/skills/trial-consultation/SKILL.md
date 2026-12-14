---
name: trial-consultation
description: >
  Tư vấn chính sách học thử miễn phí/ưu đãi, hướng dẫn chuẩn bị trước buổi học
  thử và quy trình đăng ký nhập học chính thức.
metadata:
  adk_additional_tools:
    - search_trial_policy
    - search_registration_process
---

# Quy trình Tư vấn Học thử và Đăng ký (Trial Consultation)

Mục tiêu của skill này là giúp phụ huynh/học viên mới nắm rõ chính sách học thử và các bước đăng ký học chính thức tại trung tâm.

## Lộ trình thực hiện

1. **Xác định nhu cầu học thử hay đăng ký chính thức**
   - Nếu người dùng yêu cầu điền form đăng ký, hướng dẫn họ nhấn nút Đăng ký tập thử (`admission.open_trial_form`); không gọi tool tra cứu chỉ để biết các field đã có trong DTO và không tự dựng Form JSON. Chỉ gọi register_lead khi thông tin đã được người dùng xác nhận; Guest phải đăng nhập khi gửi, người đã đăng nhập không cần LEAD_CREATE.
   - Phân biệt người dùng đang hỏi về buổi học thử, thủ tục đăng ký nhập học, hoặc cả hai.

2. **Tra cứu chính sách và quy trình**
   - Nếu hỏi về học thử: gọi `search_trial_policy(query=...)` để kiểm tra số buổi học thử, chi phí (nếu có), trang phục cần mặc và cách đặt lịch.
   - Nếu hỏi về đăng ký chính thức: gọi `search_registration_process(query=...)` để lấy các bước ghi danh, thông tin cần cung cấp và xác nhận lịch học.
   - Có thể gọi cả hai tool nếu người dùng quan tâm trọn bộ lộ trình từ học thử đến nhập học.

3. **Hướng dẫn theo từng bước**
   - Trình bày rõ ràng quy trình từng bước (Bước 1, Bước 2, ...), lưu ý đồ dùng cần mang theo (quần áo thoải mái, nước uống, đến sớm trước giờ tập nếu cần).
   - Không tự bịa đặt ưu đãi học thử hay quy trình nếu tool không trả về.

4. **Chốt hỗ trợ**
   - Mời phụ huynh cung cấp khung giờ mong muốn hoặc thông tin liên hệ để được hỗ trợ xếp lịch nhanh nhất.

## Tương tác khi Hybrid A2UI được bật

- Nếu instruction hiện tại liệt kê `admission.trial_registration_form` và người dùng chủ động muốn đăng ký, đề xuất ID này ngay trong `interactionProposals`. Form sẽ thu thập thông tin; không yêu cầu người dùng gửi họ tên/SĐT/ngày sinh bằng text trước khi mở form.
- Khi chỉ hỏi chính sách: trả lời từ `search_trial_policy`; có thể đề xuất CTA nếu ID được cấp và ngữ cảnh phù hợp. Không tự khẳng định miễn phí khi bằng chứng không xác nhận.
- Nếu không có ID khả dụng hoặc client chỉ hỗ trợ text, tiếp tục tư vấn bằng text; không hứa đã tạo Lead.

## Hợp đồng Java hiện tại

Ghi Lead hiện cần caller JWT Java + tenant + token dịch vụ. Phiên Google chat chưa phải JWT Java; nếu JAVA_LOGIN_REQUIRED thì hướng dẫn đăng nhập Java, không báo đã ghi danh. Không yêu cầu LEAD_CREATE cho endpoint TBot, nhưng không dùng service JWT thay người dùng.
