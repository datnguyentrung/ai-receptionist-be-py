# Directory cơ sở và log latency — 05/12/2026

## Thay đổi hành vi

Nhận diện query liệt kê/đếm directory, gồm `Có mấy cơ sở ?`, `danh sách cơ sở phòng tập trung tâm` và `cơ sở địa chỉ phòng tập`. Directory chỉ lấy `/branches`, không hydrate từng cơ sở; tên, số cơ sở và bộ lọc địa điểm vẫn được xử lý riêng. Giữ kiểm tra tenant và fail-closed khi cơ sở cụ thể không tồn tại.

Projection của collection rỗng trả `records=[]`, `totalCount=0`, bảo toàn `missingEntities`; metadata không còn bị xem là một cơ sở. Fingerprint của records rỗng không đổi khi model chỉ đổi cách diễn đạt query.

Với request một domain, root đặt `preserveDomainAnswer=true`. Backend giữ nguyên đáp án domain khi lập UI thành công hoặc composer lỗi. Composer chỉ sinh presentation plan và phần giới thiệu ngắn; schema không yêu cầu `fullTextAnswer`. TEXT_ONLY tiếp tục dùng fast path không gọi composer LLM. Request nhiều domain vẫn cần tổng hợp. Thay đổi này giảm output trùng lặp, không loại bỏ lượt lập UI khi cần; chưa có benchmark provider live sau sửa để cam kết số giây tiết kiệm.

## Đọc log thời gian

`logs/log.txt` có cặp `[STEP START]` / `[STEP END]`, `step`, `durationMs`, `outcome` và correlation request/invocation hiện có. Thời gian dùng monotonic clock; timing không ghi prompt, header hay khóa API.

| Step / trường | Ý nghĩa |
| --- | --- |
| `request.agentic` | Wall time chạy root, gồm thời gian consumer xử lý event đã yield |
| `routing.clef.total` | Tổng CLEF, gồm chờ thread và observability |
| `routing.clef.http` | Thời gian gọi HTTP CLEF, có statusCode |
| `llm.rate_limit` | Thời gian chờ limiter thật, gồm chờ lock; reportedWaitMs là số limiter tự báo |
| MODEL CALL REQUEST: `preparationMs`, `beforeModelMs` | Chuẩn bị callback và tổng before_model callback |
| `llm.sdk.prepare` | ADK Gemini preprocess request |
| `llm.sdk` | SDK call: firstResponseMs, sdkActiveMs và token usage khi có |
| `tool.execute`, `java.http` | Thực thi business tool và từng request Java, kể cả auth fallback |
| `composer.prepare`, `composer.llm`, `composer.total` | Chuẩn bị prompt/schema, gọi SDK lập UI và tổng composition; planOnly=true khi giữ đáp án domain |

Nếu `llm.rate_limit` cao: chờ hàng đợi local. Nếu `llm.sdk.prepare` cao: preprocess ADK. Nếu prepare thấp nhưng `firstResponseMs`/`sdkActiveMs` cao: khoảng chờ nằm trong SDK/provider I/O và sinh output. Các trường này chưa tách DNS/TLS/server queue riêng.

Với `stream=false`, firstResponseMs là lúc nhận response đầy đủ, không phải TTFT. sdkActiveMs loại thời gian ADK consumer xử lý response đã yield; durationMs vẫn là wall time toàn generator. Các step lồng nhau nên không cộng tất cả durationMs với nhau. Log có errorType khi step lỗi/hủy; không ghi nội dung exception vào bản ghi timing.

## Kiểm chứng

58 test liên quan đã qua: directory, fail-closed/tenant, empty projection, giữ đáp án, UI composer/fallback, timing, logger, catalog grounding, routing và hybrid root. Test dùng stub, không gọi provider live.

Hai bộ test cũ có vấn đề độc lập: `test_domain_agents_architecture.py` import `DIRECT_ROUTES` đã không còn; `test_java_catalog_tools.py` gọi business tool async theo kiểu sync. Chưa sửa các bộ test cũ trong thay đổi này.
