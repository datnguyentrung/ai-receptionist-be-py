"""Internal Java <-> Python endpoints for Apple 5.1.1(v) Account Deletion."""

from __future__ import annotations

import hmac

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field

from app.core.config import settings
from app.services.chat.account_deletion import account_deletion_service

router = APIRouter(
    prefix="/api/v1/internal/account-deletion",
    tags=["Internal Account Deletion"],
)


class BlockAccountDeletionRequest(BaseModel):
    userId: str = Field(..., min_length=1, max_length=128)
    requestId: str = Field(..., min_length=1, max_length=128)


class BlockAccountDeletionResponse(BaseModel):
    blocked: bool
    userId: str
    requestId: str


class ExecuteAccountDeletionRequest(BaseModel):
    userId: str = Field(..., min_length=1, max_length=128)
    requestId: str = Field(..., min_length=1, max_length=128)
    idempotencyKey: str | None = Field(default=None, max_length=128)


class ExecuteAccountDeletionResponse(BaseModel):
    status: str
    deletedConversations: int
    evictedSessions: int


def require_internal_service_token(request: Request) -> None:
    provided = (request.headers.get("X-Internal-Service-Token") or "").strip()
    configured = settings.INTERNAL_GATEWAY_TOKEN.strip()
    if not configured:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Internal service authentication is not configured",
        )
    if not provided or not hmac.compare_digest(provided, configured):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or missing X-Internal-Service-Token",
        )


@router.post(
    "/block",
    response_model=BlockAccountDeletionResponse,
    dependencies=[Depends(require_internal_service_token)],
)
async def block_account_deletion(
    payload: BlockAccountDeletionRequest,
) -> BlockAccountDeletionResponse:
    blocked = await account_deletion_service.block_user(
        user_id=payload.userId,
        request_id=payload.requestId,
    )
    return BlockAccountDeletionResponse(
        blocked=blocked,
        userId=payload.userId.strip(),
        requestId=payload.requestId.strip(),
    )


@router.post(
    "/execute",
    response_model=ExecuteAccountDeletionResponse,
    dependencies=[Depends(require_internal_service_token)],
)
async def execute_account_deletion(
    payload: ExecuteAccountDeletionRequest,
) -> ExecuteAccountDeletionResponse:
    result = await account_deletion_service.execute_deletion(
        user_id=payload.userId,
        request_id=payload.requestId,
        idempotency_key=payload.idempotencyKey,
    )
    return ExecuteAccountDeletionResponse(
        status=result.status,
        deletedConversations=result.deleted_conversations,
        evictedSessions=result.evicted_sessions,
    )
