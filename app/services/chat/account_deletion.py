"""Durable write-blocking and idempotent user data deletion for Apple 5.1.1(v)."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from threading import RLock
from typing import Callable

from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db.session import AsyncSessionLocal
from app.models.chat import ChatConversation, UserDeletionBlock
from app.models.ingestion_commit_approval import IngestionCommitApproval
from app.models.knowledge_governance import (
    KnowledgeGovernanceItem,
    KnowledgeTenantProposal,
)
from app.models.ontology_version import OntologyVersion

logger = logging.getLogger(__name__)

DELETED_USER_TOMBSTONE = "deleted-user"

RuntimeEvictor = Callable[[str], int]


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


@dataclass(frozen=True)
class AccountDeletionResult:
    user_id: str
    request_id: str
    status: str
    deleted_conversations: int
    evicted_sessions: int
    anonymized_audit_refs: int


class AccountDeletionService:
    """Coordinates immediate user write-blocking and idempotent cross-tenant data deletion."""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession] = AsyncSessionLocal,
    ) -> None:
        self._session_factory = session_factory
        self._blocked_users: set[str] = set()
        self._lock = RLock()
        self._runtime_evictors: list[RuntimeEvictor] = []

    def register_runtime_evictor(self, evictor: RuntimeEvictor) -> None:
        with self._lock:
            if evictor not in self._runtime_evictors:
                self._runtime_evictors.append(evictor)

    def clear_in_memory_cache(self) -> None:
        with self._lock:
            self._blocked_users.clear()

    def _mark_blocked_in_memory(self, user_id: str) -> None:
        with self._lock:
            self._blocked_users.add(user_id)

    def _is_blocked_in_memory(self, user_id: str) -> bool:
        with self._lock:
            return user_id in self._blocked_users

    def _evict_runtime_state(self, user_id: str) -> int:
        with self._lock:
            evictors = list(self._runtime_evictors)
        evicted_total = 0
        for evictor in evictors:
            try:
                evicted_total += int(evictor(user_id) or 0)
            except Exception:
                logger.exception(
                    "Runtime state eviction failed for userId=%s evictor=%r",
                    user_id,
                    evictor,
                )
        return evicted_total

    async def is_user_blocked(self, user_id: str | None) -> bool:
        normalized = (user_id or "").strip()
        if not normalized:
            return False
        if self._is_blocked_in_memory(normalized):
            return True
        async with self._session_factory() as session:
            stmt = select(UserDeletionBlock.user_id).where(
                UserDeletionBlock.user_id == normalized
            )
            found = (await session.execute(stmt)).scalar_one_or_none()
            if found is not None:
                self._mark_blocked_in_memory(normalized)
                return True
            return False

    async def block_user(self, *, user_id: str, request_id: str) -> bool:
        normalized_user = user_id.strip()
        normalized_req = request_id.strip()
        # Mark in-memory immediately so concurrent in-flight requests are blocked right away.
        self._mark_blocked_in_memory(normalized_user)

        async with self._session_factory() as session:
            existing = await session.get(UserDeletionBlock, normalized_user)
            if existing is None:
                session.add(
                    UserDeletionBlock(
                        user_id=normalized_user,
                        request_id=normalized_req,
                        blocked_at=_utcnow(),
                    )
                )
            await session.commit()

        self._evict_runtime_state(normalized_user)
        logger.info(
            "ACCOUNT_DELETION_BLOCKED | userId=%s | requestId=%s",
            normalized_user,
            normalized_req,
        )
        return True

    async def execute_deletion(
        self,
        *,
        user_id: str,
        request_id: str,
        idempotency_key: str | None = None,
    ) -> AccountDeletionResult:
        normalized_user = user_id.strip()
        normalized_req = request_id.strip()
        normalized_key = (idempotency_key or "").strip() or None

        # Always enforce block before deletion.
        self._mark_blocked_in_memory(normalized_user)

        async with self._session_factory() as session:
            block = await session.get(UserDeletionBlock, normalized_user)
            if block is None:
                block = UserDeletionBlock(
                    user_id=normalized_user,
                    request_id=normalized_req,
                    idempotency_key=normalized_key,
                    blocked_at=_utcnow(),
                )
                session.add(block)

            # 1. Delete all user-owned conversations across all tenants (cascades to chat.message).
            del_stmt = (
                delete(ChatConversation)
                .where(ChatConversation.user_id == normalized_user)
                .returning(ChatConversation.id)
            )
            deleted_conv_ids = list((await session.execute(del_stmt)).scalars().all())
            deleted_conversations = len(deleted_conv_ids)

            # 2. Anonymize actor references in shared ontology/governance records (preserve records).
            anonymized_refs = await self._anonymize_ontology_actor_refs(
                session, normalized_user
            )

            # 3. Record completion metadata on the block row.
            if block.deleted_at is None:
                block.deleted_at = _utcnow()
            if normalized_key and not block.idempotency_key:
                block.idempotency_key = normalized_key

            await session.commit()

        # 4. Evict in-memory ADK sessions/artifacts and Generative UI stores.
        evicted_sessions = self._evict_runtime_state(normalized_user)

        logger.info(
            "ACCOUNT_DELETION_EXECUTED | userId=%s | requestId=%s | deletedConversations=%s | evictedSessions=%s | anonymizedRefs=%s",
            normalized_user,
            normalized_req,
            deleted_conversations,
            evicted_sessions,
            anonymized_refs,
        )
        return AccountDeletionResult(
            user_id=normalized_user,
            request_id=normalized_req,
            status="COMPLETED",
            deleted_conversations=deleted_conversations,
            evicted_sessions=evicted_sessions,
            anonymized_audit_refs=anonymized_refs,
        )

    @staticmethod
    async def _anonymize_ontology_actor_refs(
        session: AsyncSession,
        user_id: str,
    ) -> int:
        total = 0

        res = await session.execute(
            update(KnowledgeGovernanceItem)
            .where(KnowledgeGovernanceItem.author_user_id == user_id)
            .values(author_user_id=DELETED_USER_TOMBSTONE)
        )
        total += res.rowcount or 0

        res = await session.execute(
            update(KnowledgeGovernanceItem)
            .where(KnowledgeGovernanceItem.reviewer_user_id == user_id)
            .values(reviewer_user_id=DELETED_USER_TOMBSTONE)
        )
        total += res.rowcount or 0

        res = await session.execute(
            update(KnowledgeTenantProposal)
            .where(KnowledgeTenantProposal.author_user_id == user_id)
            .values(author_user_id=DELETED_USER_TOMBSTONE)
        )
        total += res.rowcount or 0

        res = await session.execute(
            update(KnowledgeTenantProposal)
            .where(KnowledgeTenantProposal.reviewed_by == user_id)
            .values(reviewed_by=DELETED_USER_TOMBSTONE)
        )
        total += res.rowcount or 0

        res = await session.execute(
            update(IngestionCommitApproval)
            .where(IngestionCommitApproval.user_id == user_id)
            .values(user_id=DELETED_USER_TOMBSTONE)
        )
        total += res.rowcount or 0

        res = await session.execute(
            update(OntologyVersion)
            .where(OntologyVersion.created_by == user_id)
            .values(created_by=DELETED_USER_TOMBSTONE)
        )
        total += res.rowcount or 0

        return total


account_deletion_service = AccountDeletionService()
