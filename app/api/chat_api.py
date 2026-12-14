"""FastAPI Router quản lý lịch sử hội thoại (Chat Persistence CRUD).

Cung cấp các API liệt kê, tạo, xem chi tiết, đổi tên, xóa cuộc trò chuyện và claim lịch sử từ guest sang user.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status

from app.schemas.chat_schema import (
    ChatConversationDetailOut,
    ChatConversationListOut,
    ChatConversationOut,
    ChatMessageOut,
    ClaimGuestConversationsRequest,
    ClaimGuestConversationsResponse,
    CreateConversationRequest,
    RenameConversationRequest,
)
from app.services.chat.auth import (
    GUEST_TOKEN_PREFIX,
    ChatIdentity,
    resolve_chat_identity,
    verify_signed_token,
)
from app.services.chat.service import chat_persistence_service

router = APIRouter(prefix="/api/v1/chat", tags=["Chat Persistence"])


def _to_conversation_out(conv) -> ChatConversationOut:
    return ChatConversationOut(
        id=str(conv.id),
        tenantId=conv.tenant_id,
        userId=conv.user_id,
        guestId=conv.guest_id,
        title=conv.title,
        expiresAt=conv.expires_at,
        createdAt=conv.created_at,
        updatedAt=conv.updated_at,
    )


def _to_message_out(msg) -> ChatMessageOut:
    return ChatMessageOut(
        id=str(msg.id),
        conversationId=str(msg.conversation_id),
        role=msg.role,
        content=msg.content,
        uiPayload=msg.ui_payload,
        status=msg.status,
        sequenceNo=msg.sequence_no,
        clientMessageId=msg.client_message_id,
        requestId=msg.request_id,
        errorCode=msg.error_code,
        errorMessage=msg.error_message,
        createdAt=msg.created_at,
        updatedAt=msg.updated_at,
    )


"""
GET /api/v1/chat/conversations

Lấy danh sách cuộc trò chuyện của user hoặc guest hiện tại, hỗ trợ tìm kiếm (`q`) và phân trang (`limit`, `offset`).
"""
@router.get("/conversations", response_model=ChatConversationListOut)
async def list_conversations(
    q: str | None = Query(default=None),
    limit: int = Query(default=30, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    identity: ChatIdentity = Depends(resolve_chat_identity),
) -> ChatConversationListOut:
    rows, total = await chat_persistence_service.list_conversations(
        identity,
        q=q,
        limit=limit,
        offset=offset,
    )
    has_more = offset + len(rows) < total
    return ChatConversationListOut(
        items=[_to_conversation_out(row) for row in rows],
        total=total,
        hasMore=has_more,
        nextOffset=(offset + len(rows)) if has_more else None,
    )


"""
POST /api/v1/chat/conversations

Tạo mới một cuộc trò chuyện (kèm `title` tùy chọn) gắn với tenant và user/guest hiện tại.
"""
@router.post(
    "/conversations",
    response_model=ChatConversationOut,
    status_code=status.HTTP_201_CREATED,
)
async def create_conversation(
    payload: CreateConversationRequest,
    identity: ChatIdentity = Depends(resolve_chat_identity),
) -> ChatConversationOut:
    conv = await chat_persistence_service.create_conversation(
        identity,
        title=payload.title,
    )
    return _to_conversation_out(conv)


"""
GET /api/v1/chat/conversations/{conversation_id}

Lấy chi tiết cuộc trò chuyện và danh sách tin nhắn đã lưu bên trong (có phân trang `limit`, `offset`).
"""
@router.get("/conversations/{conversation_id}", response_model=ChatConversationDetailOut)
async def get_conversation(
    conversation_id: str,
    limit: int = Query(default=100, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    identity: ChatIdentity = Depends(resolve_chat_identity),
) -> ChatConversationDetailOut:
    conv, messages = await chat_persistence_service.get_conversation_detail(
        identity,
        conversation_id,
        limit=limit + 1,
        offset=offset,
    )
    has_more = len(messages) > limit
    page = messages[:limit]
    return ChatConversationDetailOut(
        conversation=_to_conversation_out(conv),
        messages=[_to_message_out(m) for m in page],
        hasMore=has_more,
        nextOffset=(offset + len(page)) if has_more else None,
    )


"""
PATCH /api/v1/chat/conversations/{conversation_id}

Đổi tên (`title`) của một cuộc trò chuyện.
"""
@router.patch("/conversations/{conversation_id}", response_model=ChatConversationOut)
async def rename_conversation(
    conversation_id: str,
    payload: RenameConversationRequest,
    identity: ChatIdentity = Depends(resolve_chat_identity),
) -> ChatConversationOut:
    conv = await chat_persistence_service.rename_conversation(
        identity,
        conversation_id,
        payload.title,
    )
    return _to_conversation_out(conv)


"""
DELETE /api/v1/chat/conversations/{conversation_id}

Xóa một cuộc trò chuyện (trả về `204 No Content`).
"""
@router.delete("/conversations/{conversation_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_conversation(
    conversation_id: str,
    identity: ChatIdentity = Depends(resolve_chat_identity),
) -> Response:
    await chat_persistence_service.delete_conversation(identity, conversation_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


"""
POST /api/v1/chat/conversations/claim

Sau khi user đăng nhập, dùng `guestToken` để chuyển toàn bộ hội thoại lúc còn là guest sang tài khoản user đó (cùng tenant).
"""
@router.post("/conversations/claim", response_model=ClaimGuestConversationsResponse)
async def claim_guest_conversations(
    payload: ClaimGuestConversationsRequest,
    identity: ChatIdentity = Depends(resolve_chat_identity),
) -> ClaimGuestConversationsResponse:
    if identity.is_guest or not identity.user_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Chỉ tài khoản đã đăng nhập mới có thể tiếp nhận lịch sử khách.",
        )

    parsed_guest = verify_signed_token(payload.guestToken, GUEST_TOKEN_PREFIX)
    if parsed_guest is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Guest token không hợp lệ hoặc đã hết hạn.",
        )

    guest_tenant_id, guest_id, _ = parsed_guest
    if guest_tenant_id != identity.tenant_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Guest token không thuộc tenant hiện tại.",
        )

    claimed_ids = await chat_persistence_service.claim_guest_conversations(
        tenant_id=identity.tenant_id,
        guest_id=guest_id,
        user_id=identity.user_id,
    )
    return ClaimGuestConversationsResponse(
        claimedCount=len(claimed_ids),
        conversationIds=claimed_ids,
    )
