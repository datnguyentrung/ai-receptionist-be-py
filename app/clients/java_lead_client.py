"""TBot Lead writes: caller JWT + internal token, never the catalogue service account."""
from __future__ import annotations

import json
import logging
from typing import Any

import httpx

from app.core.observability import request_log_metadata, scrub_sensitive_data

logger = logging.getLogger(__name__)

class JavaLeadError(RuntimeError):
    def __init__(self, status_code: int | None = None, message: str = "Không kết nối được dịch vụ ghi danh. Vui lòng thử lại.", code: str | None = None) -> None:
        self.status_code = status_code
        self.message = message
        self.code = code
        super().__init__("Unable to register Lead with Java backend")


class JavaLeadClient:
    def __init__(self, base_url: str, timeout_seconds: float, bearer_token: str,
                 tenant_id: str, internal_token: str, client: httpx.AsyncClient | None = None) -> None:
        if not bearer_token.strip() or not internal_token.strip() or not tenant_id.strip():
            raise ValueError("Authenticated caller and TBot service credentials are required")
        self._headers = {"Authorization": f"Bearer {bearer_token.strip()}",
                         "X-Tenant-Id": tenant_id, "X-Internal-Service-Token": internal_token.strip()}
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(base_url=base_url.rstrip("/"), timeout=timeout_seconds)

    async def create(self, payload: dict[str, Any]) -> dict[str, Any]:
        # Do not fall back to internal-only read credentials or log customer payloads.
        try:
            response = await self._client.post("/api/v1/leads/tbot", json=payload, headers=self._headers)
            response.raise_for_status()
            result = response.json()
            if not isinstance(result, dict) or not result.get("leadId"):
                logger.warning("JAVA_LEAD_INVALID_RECEIPT | status=%s | reason=missing_leadId | context=%s",
                               response.status_code, request_log_metadata())
                raise JavaLeadError(502, "Dịch vụ ghi danh trả về kết quả không hợp lệ.")
            if not all(isinstance(result.get(key), str) and result[key] for key in ("status", "message", "code")):
                raise JavaLeadError(502, "Dịch vụ ghi danh trả về kết quả không hợp lệ.")
            return {key: result.get(key) for key in ("leadId", "intakeChannel", "status", "message", "code")}
        except httpx.HTTPStatusError as exc:
            try:
                body = exc.response.json()
            except ValueError:
                body = {"detail": "Non-JSON error response", "contentType": exc.response.headers.get("content-type")}
            if isinstance(body, dict):
                body = {key: body[key] for key in ("code", "title", "detail", "message", "errors", "correlationId") if key in body}
            # No headers/request payload; redact credentials even if Java echoes them.
            encoded = json.dumps(body, ensure_ascii=False)
            for secret in (self._headers["Authorization"].removeprefix("Bearer "),
                           self._headers["X-Internal-Service-Token"]):
                encoded = encoded.replace(json.dumps(secret, ensure_ascii=False)[1:-1], "[REDACTED]")
            logger.warning("JAVA_LEAD_HTTP_ERROR | status=%s | error=%s | context=%s",
                           exc.response.status_code, scrub_sensitive_data(json.loads(encoded)),
                           request_log_metadata())
            safe_body = json.loads(encoded)
            message = safe_body.get("message") or safe_body.get("detail") if isinstance(safe_body, dict) else None
            # Do not expose upstream internal errors or non-text error payloads.
            if exc.response.status_code >= 500 or not isinstance(message, str):
                message = "Dịch vụ ghi danh chưa xử lý được yêu cầu. Vui lòng thử lại."
            raise JavaLeadError(exc.response.status_code, message,
                                str(safe_body.get("code", "")) if isinstance(safe_body, dict) else None) from exc
        except (httpx.HTTPError, ValueError) as exc:
            logger.warning("JAVA_LEAD_REQUEST_ERROR | errorType=%s | context=%s",
                           type(exc).__name__, request_log_metadata())
            raise JavaLeadError() from exc

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    async def __aenter__(self) -> JavaLeadClient:
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.aclose()
