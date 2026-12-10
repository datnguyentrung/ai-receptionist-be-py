"""Explicit registration command. Intake and attribution remain owned by Java."""
from __future__ import annotations

from datetime import date
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field, ValidationError

from app.clients.java_lead_client import JavaLeadClient, JavaLeadError
from app.core.config import settings
from app.core.tenant_context import get_current_tenant_context


class TbotLeadInput(BaseModel):
    fullName: str = Field(min_length=1, max_length=100)
    phoneNumber: str = Field(min_length=1, max_length=20)
    birthDate: date
    email: str | None = Field(default=None, max_length=100)
    acquisitionSource: Literal["FACEBOOK", "TIKTOK", "YOUTUBE", "ZALO", "REFERRAL", "DIRECT", "OTHER", "UNKNOWN"] | None = None
    marketingContentId: UUID | None = None
    referralJourneyToken: str | None = Field(default=None, max_length=2048)
    note: str | None = Field(default=None, max_length=1000)


async def register_lead(full_name: str, phone_number: str, birth_date: str, email: str = "",
                        acquisition_source: str = "", marketing_content_id: str = "",
                        referral_journey_token: str = "", note: str = "", confirmed: bool = False) -> dict:
    """Register only after an explicit registration request and confirmation of these exact details.

    Never infer DOB, advertising source, post IDs or a journey token. Do not register someone
    merely asking for advice. There is no conversation-ID parameter or conversation persistence.
    Any authenticated caller may register, including Google Login users without CRM permissions.
    Java revalidates authentication, tenant and business rules; guests must not create Leads.
    """
    if not confirmed:
        return {"status": "CONFIRMATION_REQUIRED", "message": "Cần xác nhận thông tin trước khi ghi danh."}
    ctx = get_current_tenant_context()
    if ctx is None or not ctx.user_access_token.strip() or not settings.INTERNAL_GATEWAY_TOKEN.strip():
        return {"status": "AUTHENTICATION_REQUIRED", "message": "Vui lòng đăng nhập để ghi danh qua TBot."}
    try:
        request = TbotLeadInput.model_validate({"fullName": full_name.strip(), "phoneNumber": phone_number.strip(),
            "birthDate": birth_date, "email": email.strip() or None, "acquisitionSource": acquisition_source.strip().upper() or None,
            "marketingContentId": marketing_content_id.strip() or None, "referralJourneyToken": referral_journey_token.strip() or None,
            "note": note.strip() or None})
        if request.birthDate > date.today():
            return {"status": "INVALID_INPUT", "message": "Ngày sinh không được ở tương lai."}
    except ValidationError:
        return {"status": "INVALID_INPUT", "message": "Thông tin ghi danh không hợp lệ. Kiểm tra họ tên, số điện thoại, ngày sinh và nguồn tiếp cận."}
    try:
        async with JavaLeadClient(settings.JAVA_CLOUD_BASE_URL, settings.JAVA_REQUEST_TIMEOUT_SECONDS,
                                  ctx.user_access_token, ctx.tenant_id, settings.INTERNAL_GATEWAY_TOKEN) as client:
            result = await client.create(request.model_dump(mode="json", exclude_none=True))
        return {"status": "REGISTERED", **result, "message": "Ghi danh đã được ghi nhận; yêu cầu lặp lại không tạo thêm Lead."}
    except JavaLeadError as exc:
        message = "Không ghi nhận được ghi danh. Vui lòng thử lại hoặc liên hệ nhân viên."
        if exc.status_code in (401, 403):
            message = "Phiên đăng nhập không hợp lệ hoặc không thuộc trung tâm đang chọn. Vui lòng đăng nhập lại."
        return {"status": "FAILED", "statusCode": exc.status_code, "message": message}


