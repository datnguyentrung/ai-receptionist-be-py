from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import and_, delete, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.chat import ChatConversation, ChatMessage, ChatMessageStatus


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _owner_filter(
    tenant_id: str,
    user_id: str | None,
    guest_id: str | None,
):
    if user_id:
        owner_clause = ChatConversation.user_id == user_id
    elif guest_id:
        owner_clause = ChatConversation.guest_id == guest_id
    else:
        raise ValueError("Either user_id or guest_id must be provided")

    now = _utcnow()
    return and_(
        ChatConversation.tenant_id == tenant_id,
        owner_clause,
        or_(
            ChatConversation.expires_at.is_(None),
            ChatConversation.expires_at > now,
        ),
    )


class ChatRepository:
    """Async SQLAlchemy repository for chat.conversation and chat.message."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def create_conversation(
        self,
        *,
        tenant_id: str,
        user_id: str | None,
        guest_id: str | None,
        title: str,
        expires_at: datetime | None,
        conversation_id: uuid.UUID | None = None,
    ) -> ChatConversation:
        conv = ChatConversation(
            id=conversation_id or uuid.uuid4(),
            tenant_id=tenant_id,
            user_id=user_id,
            guest_id=guest_id,
            title=title[:255] if title else "Cuộc trò chuyện mới",
            expires_at=expires_at,
        )
        self._session.add(conv)
        await self._session.flush()
        return conv

    async def get_conversation(
        self,
        *,
        conversation_id: uuid.UUID,
        tenant_id: str,
        user_id: str | None,
        guest_id: str | None,
    ) -> ChatConversation | None:
        stmt = select(ChatConversation).where(
            ChatConversation.id == conversation_id,
            _owner_filter(tenant_id, user_id, guest_id),
        )
        result = await self._session.execute(stmt)
        return result.scalar_one_or_none()

    async def list_conversations(
        self,
        *,
        tenant_id: str,
        user_id: str | None,
        guest_id: str | None,
        q: str | None = None,
        limit: int = 30,
        offset: int = 0,
    ) -> tuple[list[ChatConversation], int]:
        where_clause = _owner_filter(tenant_id, user_id, guest_id)
        if q and q.strip():
            where_clause = and_(
                where_clause,
                ChatConversation.title.ilike(f"%{q.strip()}%"),
            )

        count_stmt = select(func.count()).select_from(ChatConversation).where(where_clause)
        total = int((await self._session.execute(count_stmt)).scalar_one() or 0)

        items_stmt = (
            select(ChatConversation)
            .where(where_clause)
            .order_by(ChatConversation.updated_at.desc(), ChatConversation.created_at.desc())
            .limit(limit)
            .offset(offset)
        )
        rows = list((await self._session.execute(items_stmt)).scalars().all())
        return rows, total

    async def rename_conversation(
        self,
        *,
        conversation_id: uuid.UUID,
        tenant_id: str,
        user_id: str | None,
        guest_id: str | None,
        title: str,
    ) -> ChatConversation | None:
        conv = await self.get_conversation(
            conversation_id=conversation_id,
            tenant_id=tenant_id,
            user_id=user_id,
            guest_id=guest_id,
        )
        if conv is None:
            return None
        conv.title = title.strip()[:255]
        conv.updated_at = _utcnow()
        await self._session.flush()
        return conv

    async def delete_conversation(
        self,
        *,
        conversation_id: uuid.UUID,
        tenant_id: str,
        user_id: str | None,
        guest_id: str | None,
    ) -> bool:
        stmt = (
            delete(ChatConversation)
            .where(
                ChatConversation.id == conversation_id,
                _owner_filter(tenant_id, user_id, guest_id),
            )
            .returning(ChatConversation.id)
        )
        deleted_id = (await self._session.execute(stmt)).scalar_one_or_none()
        return deleted_id is not None

    async def get_messages(
        self,
        *,
        conversation_id: uuid.UUID,
        limit: int = 100,
        offset: int = 0,
    ) -> list[ChatMessage]:
        stmt = (
            select(ChatMessage)
            .where(ChatMessage.conversation_id == conversation_id)
            .order_by(ChatMessage.sequence_no.asc())
            .limit(limit)
            .offset(offset)
        )
        return list((await self._session.execute(stmt)).scalars().all())

    async def get_recent_messages(
        self,
        *,
        conversation_id: uuid.UUID,
        limit: int = 20,
    ) -> list[ChatMessage]:
        stmt = (
            select(ChatMessage)
            .where(
                ChatMessage.conversation_id == conversation_id,
                ChatMessage.status == ChatMessageStatus.COMPLETED.value,
            )
            .order_by(ChatMessage.sequence_no.desc())
            .limit(limit)
        )
        rows = list((await self._session.execute(stmt)).scalars().all())
        rows.reverse()
        return rows

    async def find_message_by_client_id(
        self,
        *,
        conversation_id: uuid.UUID,
        role: str,
        client_message_id: str,
    ) -> ChatMessage | None:
        stmt = select(ChatMessage).where(
            ChatMessage.conversation_id == conversation_id,
            ChatMessage.role == role,
            ChatMessage.client_message_id == client_message_id,
        )
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def find_assistant_reply_for_request(
        self,
        *,
        conversation_id: uuid.UUID,
        request_id: str,
    ) -> ChatMessage | None:
        stmt = (
            select(ChatMessage)
            .where(
                ChatMessage.conversation_id == conversation_id,
                ChatMessage.role == "ASSISTANT",
                ChatMessage.request_id == request_id,
            )
            .order_by(ChatMessage.sequence_no.desc())
            .limit(1)
        )
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def append_message(
        self,
        *,
        conversation_id: uuid.UUID,
        role: str,
        content: str,
        status: str,
        ui_payload: dict[str, Any] | list[Any] | None = None,
        client_message_id: str | None = None,
        request_id: str | None = None,
        error_code: str | None = None,
        error_message: str | None = None,
    ) -> ChatMessage:
        # Lock conversation row to serialize sequence_no assignment
        conv_stmt = (
            select(ChatConversation)
            .where(ChatConversation.id == conversation_id)
            .with_for_update()
        )
        conv = (await self._session.execute(conv_stmt)).scalar_one()

        max_seq_stmt = select(func.coalesce(func.max(ChatMessage.sequence_no), 0)).where(
            ChatMessage.conversation_id == conversation_id
        )
        max_seq = int((await self._session.execute(max_seq_stmt)).scalar_one() or 0)

        msg = ChatMessage(
            id=uuid.uuid4(),
            conversation_id=conversation_id,
            role=role,
            content=content,
            ui_payload=ui_payload,
            status=status,
            sequence_no=max_seq + 1,
            client_message_id=client_message_id,
            request_id=request_id,
            error_code=error_code,
            error_message=error_message,
        )
        self._session.add(msg)
        conv.updated_at = _utcnow()
        await self._session.flush()
        return msg

    async def update_message(
        self,
        *,
        message_id: uuid.UUID,
        content: str | None = None,
        ui_payload: dict[str, Any] | list[Any] | None = None,
        status: str | None = None,
        error_code: str | None = None,
        error_message: str | None = None,
    ) -> ChatMessage | None:
        msg = await self._session.get(ChatMessage, message_id)
        if msg is None:
            return None
        if content is not None:
            msg.content = content
        if ui_payload is not None:
            msg.ui_payload = ui_payload
        if status is not None:
            msg.status = status
        if error_code is not None:
            msg.error_code = error_code
        if error_message is not None:
            msg.error_message = error_message
        msg.updated_at = _utcnow()
        await self._session.flush()
        return msg

    async def claim_guest_conversations(
        self,
        *,
        tenant_id: str,
        guest_id: str,
        user_id: str,
    ) -> list[uuid.UUID]:
        now = _utcnow()
        stmt = (
            update(ChatConversation)
            .where(
                ChatConversation.tenant_id == tenant_id,
                ChatConversation.guest_id == guest_id,
                or_(
                    ChatConversation.expires_at.is_(None),
                    ChatConversation.expires_at > now,
                ),
            )
            .values(
                user_id=user_id,
                guest_id=None,
                expires_at=None,
                updated_at=now,
            )
            .returning(ChatConversation.id)
        )
        return list((await self._session.execute(stmt)).scalars().all())

    async def delete_expired_guest_conversations(self) -> int:
        now = _utcnow()
        stmt = (
            delete(ChatConversation)
            .where(
                ChatConversation.guest_id.is_not(None),
                ChatConversation.expires_at.is_not(None),
                ChatConversation.expires_at <= now,
            )
            .returning(ChatConversation.id)
        )
        deleted = list((await self._session.execute(stmt)).scalars().all())
        return len(deleted)

    async def mark_stale_pending_as_failed(self) -> int:
        now = _utcnow()
        stmt = (
            update(ChatMessage)
            .where(ChatMessage.status == ChatMessageStatus.PENDING.value)
            .values(
                status=ChatMessageStatus.FAILED.value,
                error_code="SERVICE_RESTARTED",
                error_message="Phiên xử lý bị gián đoạn do hệ thống khởi động lại.",
                updated_at=now,
            )
            .returning(ChatMessage.id)
        )
        updated = list((await self._session.execute(stmt)).scalars().all())
        return len(updated)
