from __future__ import annotations

import asyncio
import contextlib
import logging

from app.db.session import AsyncSessionLocal
from app.services.chat.repository import ChatRepository

logger = logging.getLogger(__name__)


class ChatCleanupWorker:
    """Background worker to reconcile stale PENDING messages on startup and purge expired guest chats."""

    def __init__(self, interval_seconds: int = 3600) -> None:
        self._interval_seconds = interval_seconds
        self._task: asyncio.Task[None] | None = None
        self._stopping = asyncio.Event()

    async def start(self) -> None:
        self._stopping.clear()
        await self._reconcile_stale_pending()
        self._task = asyncio.create_task(self._run_loop(), name="chat-cleanup-worker")

    async def stop(self) -> None:
        self._stopping.set()
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None

    async def _reconcile_stale_pending(self) -> None:
        try:
            async with AsyncSessionLocal() as session:
                repo = ChatRepository(session)
                count = await repo.mark_stale_pending_as_failed()
                await session.commit()
                if count > 0:
                    logger.info("[ChatCleanup] Marked %s stale PENDING messages as FAILED", count)
        except Exception:
            logger.exception("[ChatCleanup] Failed to reconcile stale PENDING messages")

    async def run_cleanup_once(self) -> int:
        async with AsyncSessionLocal() as session:
            repo = ChatRepository(session)
            deleted = await repo.delete_expired_guest_conversations()
            await session.commit()
            return deleted

    async def _run_loop(self) -> None:
        while not self._stopping.is_set():
            try:
                deleted = await self.run_cleanup_once()
                if deleted > 0:
                    logger.info("[ChatCleanup] Deleted %s expired guest conversation(s)", deleted)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("[ChatCleanup] Expired guest cleanup failed")

            try:
                await asyncio.wait_for(self._stopping.wait(), timeout=self._interval_seconds)
            except asyncio.TimeoutError:
                continue
