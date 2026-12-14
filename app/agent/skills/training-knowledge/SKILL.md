---
name: training-knowledge
description: >
  Tư vấn kiến thức chuyên môn Taekwondo (đòn thế, bài quyền, luật thi đấu),
  chương trình đào tạo và lợi ích thể chất – tinh thần của việc tập võ.
metadata:
  adk_additional_tools:
    - search_training_knowledge
    - search_training_curriculum
    - search_training_benefits
---

# Quy trình Tư vấn Kiến thức và Chương trình Đào tạo (Training Knowledge)

Mục tiêu của skill này là giải đáp chuyên môn Taekwondo, lộ trình giáo trình và lợi ích của việc tập luyện võ thuật.

## Lộ trình thực hiện

1. **Phân loại chủ đề câu hỏi**
   - **Kiến thức Taekwondo**: kỹ thuật đá/đấm/gạt, bài quyền Poomsae, luật thi đấu Kyorugi/Poomsae, thuật ngữ võ thuật.
   - **Chương trình đào tạo**: nội dung giảng dạy theo từng cấp độ, phương pháp huấn luyện.
   - **Lợi ích tập võ**: tác dụng đối với sức khỏe, phản xạ, kỷ luật, sự tự tin và tự vệ.

2. **Tra cứu đúng công cụ tương ứng**
   - Gọi `search_training_knowledge(query=...)` cho câu hỏi kỹ thuật, bài quyền, luật thi đấu.
   - Gọi `search_training_curriculum(query=...)` cho câu hỏi về giáo trình, nội dung học theo cấp độ.
   - Gọi `search_training_benefits(query=...)` cho câu hỏi về lợi ích khi tập Taekwondo.

3. **Tổng hợp và giải thích dễ hiểu**
   - Diễn đạt rõ ràng, thân thiện với phụ huynh và người mới (giải thích thuật ngữ tiếng Hàn kèm nghĩa tiếng Việt nếu có).
   - Bám sát dữ liệu tra cứu được, không tự suy diễn thông số kỹ thuật hoặc luật thi đấu.

4. **Gợi ý mở rộng**
   - Nếu người dùng quan tâm đến lộ trình lên đai hoặc kỳ thi thăng cấp, gợi ý chuyển sang skill `belt-progression`.


## Hợp đồng Java hiện tại

Cấu trúc gói lấy từ TrainingPlan thuộc Course với quota REQUIRED/STANDARD; giáo trình chi tiết lấy GraphRAG. Không đồng nhất quota gói với điều kiện độ tuổi.
