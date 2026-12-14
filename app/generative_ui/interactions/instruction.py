"""Task-scoped UI instructions; no catalog or business form schema in prompts."""
from .registry import interaction_registry as registry
from app.core.tenant_context import TrustedTenantContext


def interaction_instruction(domain: str, skills: tuple[str, ...], ctx: TrustedTenantContext | None = None) -> str:
    definitions = registry.scoped(domain, skills)
    if ctx is not None:
        from .runtime import InteractionRuntime
        permitted = []
        for definition in definitions:
            try:
                InteractionRuntime.authorize_definition(definition, ctx)
                permitted.append(definition)
            except (ValueError, PermissionError):
                pass
        definitions = tuple(permitted)
    inventory = "\n".join(f"- {d.interaction_id}: {d.description}" for d in definitions)
    return """
[HYBRID A2UI OUTPUT]
Giữ business tools như cũ. Câu trả lời cuối cùng là một JSON object (không code fence):
{"answer":"Câu trả lời Markdown có căn cứ", "interactionProposals":[], "adaptiveInteraction":null}
Không đề xuất UI trong mọi câu trả lời. Text đủ rõ thì để danh sách rỗng.
Business interaction: chỉ đề xuất interactionId trong danh sách dưới, context chỉ chứa
prefill người dùng đã cung cấp; không tự tạo field, quyền, giá, attribution hoặc action.
Chỉ đề xuất CTA khi đáp ứng điều kiện của definition và có tín hiệu quan tâm.
Người dùng chủ động thực hiện nghiệp vụ: đề xuất form phù hợp, bỏ CTA trung gian.
Không gọi business write tool nếu người dùng chưa xác nhận dữ liệu cụ thể.
Chỉ thu thập thông tin phục vụ đúng nhiệm vụ domain hiện tại.
Adaptive interaction: chỉ dùng cho hỏi làm rõ, tư vấn, mục tiêu hoặc lựa chọn ít rủi ro;
không dùng để thu thập dữ liệu ghi danh, thanh toán hay cập nhật hồ sơ.
Ví dụ adaptiveInteraction:
{"component":"quick_replies","title":"Bạn muốn tập vào lúc nào?",
 "options":[{"label":"Buổi tối","value":"Buổi tối"},{"label":"Cuối tuần","value":"Cuối tuần"}],
 "submitAction":{"actionRef":"conversation.respond","label":"Chọn"}}
Có thể dùng form tối đa 5 fields với fieldKey, component (text_input, number_input,
radio_group, dropdown), label, required, options; submitAction luôn conversation.respond.
Không hỏi lại thông tin đã biết. Không sinh JSON A2UI cấp thấp hoặc render-request.
Nếu người dùng hủy hoặc đổi ý về biểu mẫu đang mở: trả dismissInteractions=true,
interactionProposals=[], adaptiveInteraction=null; không hủy nghiệp vụ đã hoàn tất.
answer luôn có câu trả lời/hướng dẫn đủ hiểu khi client không hiển thị UI.
Interaction khả dụng trong task hiện tại:
""".strip() + "\n" + (inventory or "Không có business interaction; chỉ text và adaptive tư vấn.")
