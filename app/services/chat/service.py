from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import HTTPException, status
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db.session import AsyncSessionLocal
from app.models.chat import ChatConversation, ChatMessage, ChatMessageStatus, ChatRole
from app.services.chat.account_deletion import account_deletion_service
from app.services.chat.auth import ChatIdentity, ensure_chat_identity_not_blocked
from app.services.chat.repository import ChatRepository

GUEST_TTL_DAYS = 30
DEFAULT_TITLE = "Cuộc trò chuyện mới"


def _derive_title(text: str) -> str:
    cleaned = " ".join((text or "").strip().split())
    if not cleaned:
        return DEFAULT_TITLE
    if len(cleaned) <= 60:
        return cleaned
    return f"{cleaned[:57]}..."


@dataclass(frozen=True)
class PreparedTurn:
    conversation_id: str
    user_message_id: str
    assistant_message_id: str
    already_completed: bool = False
    existing_assistant_content: str = ""
    existing_ui_payload: dict[str, Any] | list[Any] | None = None


class ChatPersistenceService:
    """High-level persistence orchestrator for chat conversations and messages."""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession] = AsyncSessionLocal,
    ) -> None:
        self._session_factory = session_factory

    def _guest_expiry(self, identity: ChatIdentity) -> datetime | None:
        if identity.is_guest:
            return datetime.now(timezone.utc) + timedelta(days=GUEST_TTL_DAYS)
        return None

    async def create_conversation(
        self,
        identity: ChatIdentity,
        title: str | None = None,
    ) -> ChatConversation:
        await ensure_chat_identity_not_blocked(identity)
        async with self._session_factory() as session:
            repo = ChatRepository(session)
            conv = await repo.create_conversation(
                tenant_id=identity.tenant_id,
                user_id=identity.user_id,
                guest_id=identity.guest_id,
                title=_derive_title(title or "") if title else DEFAULT_TITLE,
                expires_at=self._guest_expiry(identity),
            )
            await session.commit()
            await session.refresh(conv)
            return conv

    async def list_conversations(
        self,
        identity: ChatIdentity,
        *,
        q: str | None = None,
        limit: int = 30,
        offset: int = 0,
    ) -> tuple[list[ChatConversation], int]:
        async with self._session_factory() as session:
            repo = ChatRepository(session)
            return await repo.list_conversations(
                tenant_id=identity.tenant_id,
                user_id=identity.user_id,
                guest_id=identity.guest_id,
                q=q,
                limit=limit,
                offset=offset,
            )

    async def get_conversation_detail(
        self,
        identity: ChatIdentity,
        conversation_id: str,
        *,
        limit: int = 100,
        offset: int = 0,
    ) -> tuple[ChatConversation, list[ChatMessage]]:
        conv_uuid = self._parse_uuid(conversation_id, "conversation_id")
        async with self._session_factory() as session:
            repo = ChatRepository(session)
            conv = await repo.get_conversation(
                conversation_id=conv_uuid,
                tenant_id=identity.tenant_id,
                user_id=identity.user_id,
                guest_id=identity.guest_id,
            )
            if conv is None:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail="Hội thoại không tồn tại hoặc đã hết hạn.",
                )
            messages = await repo.get_messages(
                conversation_id=conv_uuid,
                limit=limit,
                offset=offset,
            )
            return conv, messages

    async def rename_conversation(
        self,
        identity: ChatIdentity,
        conversation_id: str,
        title: str,
    ) -> ChatConversation:
        conv_uuid = self._parse_uuid(conversation_id, "conversation_id")
        async with self._session_factory() as session:
            repo = ChatRepository(session)
            conv = await repo.rename_conversation(
                conversation_id=conv_uuid,
                tenant_id=identity.tenant_id,
                user_id=identity.user_id,
                guest_id=identity.guest_id,
                title=title,
            )
            if conv is None:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail="Hội thoại không tồn tại hoặc đã hết hạn.",
                )
            await session.commit()
            await session.refresh(conv)
            return conv

    async def delete_conversation(
        self,
        identity: ChatIdentity,
        conversation_id: str,
    ) -> None:
        conv_uuid = self._parse_uuid(conversation_id, "conversation_id")
        async with self._session_factory() as session:
            repo = ChatRepository(session)
            deleted = await repo.delete_conversation(
                conversation_id=conv_uuid,
                tenant_id=identity.tenant_id,
                user_id=identity.user_id,
                guest_id=identity.guest_id,
            )
            if not deleted:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail="Hội thoại không tồn tại hoặc đã hết hạn.",
                )
            await session.commit()

    async def claim_guest_conversations(
        self,
        *,
        tenant_id: str,
        guest_id: str,
        user_id: str,
    ) -> list[str]:
        if await account_deletion_service.is_user_blocked(user_id):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail={
                    "code": "ACCOUNT_DELETION_IN_PROGRESS",
                    "message": "Account deletion is in progress.",
                },
            )
        async with self._session_factory() as session:
            repo = ChatRepository(session)
            claimed_ids = await repo.claim_guest_conversations(
                tenant_id=tenant_id,
                guest_id=guest_id,
                user_id=user_id,
            )
            await session.commit()
            return [str(cid) for cid in claimed_ids]

    async def prepare_turn(
        self,
        *,
        identity: ChatIdentity,
        conversation_id: str | None,
        user_content: str,
        client_message_id: str | None,
        request_id: str,
    ) -> PreparedTurn:
        await ensure_chat_identity_not_blocked(identity)
        async with self._session_factory() as session:
            repo = ChatRepository(session)
            if conversation_id:
                conv_uuid = self._parse_uuid(conversation_id, "conversation_id")
                conv = await repo.get_conversation(
                    conversation_id=conv_uuid,
                    tenant_id=identity.tenant_id,
                    user_id=identity.user_id,
                    guest_id=identity.guest_id,
                )
                if conv is None:
                    raise HTTPException(
                        status_code=status.HTTP_404_NOT_FOUND,
                        detail="Hội thoại không tồn tại hoặc đã hết hạn.",
                    )
            else:
                conv = await repo.create_conversation(
                    tenant_id=identity.tenant_id,
                    user_id=identity.user_id,
                    guest_id=identity.guest_id,
                    title=_derive_title(user_content),
                    expires_at=self._guest_expiry(identity),
                )

            if client_message_id:
                existing_user = await repo.find_message_by_client_id(
                    conversation_id=conv.id,
                    role=ChatRole.USER.value,
                    client_message_id=client_message_id,
                )
                if existing_user is not None:
                    existing_reply = None
                    if existing_user.request_id:
                        existing_reply = await repo.find_assistant_reply_for_request(
                            conversation_id=conv.id,
                            request_id=existing_user.request_id,
                        )
                    if (
                        existing_reply is not None
                        and existing_reply.status == ChatMessageStatus.COMPLETED.value
                    ):
                        return PreparedTurn(
                            conversation_id=str(conv.id),
                            user_message_id=str(existing_user.id),
                            assistant_message_id=str(existing_reply.id),
                            already_completed=True,
                            existing_assistant_content=existing_reply.content,
                            existing_ui_payload=existing_reply.ui_payload,
                        )
                    if (
                        existing_reply is not None
                        and existing_reply.status == ChatMessageStatus.PENDING.value
                    ):
                        raise HTTPException(
                            status_code=status.HTTP_409_CONFLICT,
                            detail="Tin nhắn này đang được xử lý.",
                        )
                    # Previous attempt failed or was cancelled; create a fresh PENDING assistant message
                    assistant_msg = await repo.append_message(
                        conversation_id=conv.id,
                        role=ChatRole.ASSISTANT.value,
                        content="",
                        status=ChatMessageStatus.PENDING.value,
                        request_id=request_id,
                    )
                    await session.commit()
                    return PreparedTurn(
                        conversation_id=str(conv.id),
                        user_message_id=str(existing_user.id),
                        assistant_message_id=str(assistant_msg.id),
                    )

            try:
                user_msg = await repo.append_message(
                    conversation_id=conv.id,
                    role=ChatRole.USER.value,
                    content=user_content,
                    status=ChatMessageStatus.COMPLETED.value,
                    client_message_id=client_message_id,
                    request_id=request_id,
                )
                assistant_msg = await repo.append_message(
                    conversation_id=conv.id,
                    role=ChatRole.ASSISTANT.value,
                    content="",
                    status=ChatMessageStatus.PENDING.value,
                    request_id=request_id,
                )
                await session.commit()
                return PreparedTurn(
                    conversation_id=str(conv.id),
                    user_message_id=str(user_msg.id),
                    assistant_message_id=str(assistant_msg.id),
                )
            except IntegrityError:
                await session.rollback()
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="Yêu cầu trùng lặp đang được xử lý.",
                )

    async def complete_assistant_message(
        self,
        *,
        message_id: str,
        content: str,
        ui_payload: dict[str, Any] | list[Any] | None,
    ) -> None:
        msg_uuid = self._parse_uuid(message_id, "message_id")
        async with self._session_factory() as session:
            msg = await session.get(ChatMessage, msg_uuid)
            if msg is None:
                return
            conv = await session.get(ChatConversation, msg.conversation_id)
            if conv is not None and conv.user_id and await account_deletion_service.is_user_blocked(conv.user_id):
                return
            repo = ChatRepository(session)
            await repo.update_message(
                message_id=msg_uuid,
                content=content,
                ui_payload=ui_payload,
                status=ChatMessageStatus.COMPLETED.value,
            )
            await session.commit()

    async def fail_assistant_message(
        self,
        *,
        message_id: str,
        error_code: str,
        error_message: str,
    ) -> None:
        msg_uuid = self._parse_uuid(message_id, "message_id")
        async with self._session_factory() as session:
            repo = ChatRepository(session)
            await repo.update_message(
                message_id=msg_uuid,
                status=ChatMessageStatus.FAILED.value,
                error_code=error_code[:64],
                error_message=error_message,
            )
            await session.commit()

    async def cancel_assistant_message(
        self,
        *,
        message_id: str,
        partial_content: str = "",
    ) -> None:
        msg_uuid = self._parse_uuid(message_id, "message_id")
        async with self._session_factory() as session:
            repo = ChatRepository(session)
            await repo.update_message(
                message_id=msg_uuid,
                content=partial_content,
                status=ChatMessageStatus.CANCELLED.value,
            )
            await session.commit()

    async def load_recent_context_messages(
        self,
        conversation_id: str,
        limit: int = 20,
    ) -> list[ChatMessage]:
        conv_uuid = self._parse_uuid(conversation_id, "conversation_id")
        async with self._session_factory() as session:
            repo = ChatRepository(session)
            return await repo.get_recent_messages(
                conversation_id=conv_uuid,
                limit=limit,
            )

    @staticmethod
    def _parse_uuid(raw: str, field_name: str) -> uuid.UUID:
        try:
            return uuid.UUID(str(raw).strip())
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Invalid {field_name}",
            ) from exc


chat_persistence_service = ChatPersistenceService()
