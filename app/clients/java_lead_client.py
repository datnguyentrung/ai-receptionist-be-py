"""TBot Lead writes: caller JWT + internal token, never the catalogue service account."""
from __future__ import annotations

from typing import Any

import httpx


class JavaLeadError(RuntimeError):
    def __init__(self, status_code: int | None = None) -> None:
        self.status_code = status_code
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
                raise JavaLeadError()
            return {"leadId": result["leadId"], "intakeChannel": result.get("intakeChannel")}
        except httpx.HTTPStatusError as exc:
            raise JavaLeadError(exc.response.status_code) from exc
        except (httpx.HTTPError, ValueError) as exc:
            raise JavaLeadError() from exc

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    async def __aenter__(self) -> JavaLeadClient:
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.aclose()
