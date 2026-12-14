from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field


class ChatMessageOut(BaseModel):
    id: str
    conversationId: str
    role: str
    content: str
    uiPayload: dict[str, Any] | list[Any] | None = None
    status: str
    sequenceNo: int
    clientMessageId: str | None = None
    requestId: str | None = None
    errorCode: str | None = None
    errorMessage: str | None = None
    createdAt: datetime
    updatedAt: datetime


class ChatConversationOut(BaseModel):
    id: str
    tenantId: str
    userId: str | None = None
    guestId: str | None = None
    title: str
    expiresAt: datetime | None = None
    createdAt: datetime
    updatedAt: datetime


class ChatConversationListOut(BaseModel):
    items: list[ChatConversationOut]
    total: int
    hasMore: bool
    nextOffset: int | None = None


class ChatConversationDetailOut(BaseModel):
    conversation: ChatConversationOut
    messages: list[ChatMessageOut]
    hasMore: bool
    nextOffset: int | None = None


class CreateConversationRequest(BaseModel):
    title: str | None = Field(default=None, max_length=255)


class RenameConversationRequest(BaseModel):
    title: str = Field(min_length=1, max_length=255)


class ClaimGuestConversationsRequest(BaseModel):
    guestToken: str = Field(min_length=10, max_length=2048)


class ClaimGuestConversationsResponse(BaseModel):
    claimedCount: int
    conversationIds: list[str]
