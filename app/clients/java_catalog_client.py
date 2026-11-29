"""Synchronous read-only adapter for the Java catalogue APIs used by ADK tools."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

import httpx

from app.core.observability import observe_span, set_span_output


class JavaCatalogError(RuntimeError):
    """A safe, user-facing failure from the Java catalogue service."""

    def __init__(self, path: str, status_code: int | None = None) -> None:
        self.path = path
        self.status_code = status_code
        super().__init__(f"Unable to read Java catalogue resource: {path}")


class JavaCatalogClient:
    """Small, stateless HTTP client for read-only Java catalogue endpoints."""

    def __init__(
        self,
        base_url: str,
        timeout_seconds: float,
        bearer_token: str = "",
        tenant_id: str | None = None,
        internal_service_token: str = "",
        client: httpx.Client | None = None,
    ) -> None:
        headers = {"Accept": "application/json"}
        if bearer_token.strip():
            headers["Authorization"] = f"Bearer {bearer_token.strip()}"
        if internal_service_token.strip():
            headers["X-Internal-Service-Token"] = internal_service_token.strip()
        if tenant_id and tenant_id.strip():
            headers["X-Tenant-Id"] = tenant_id.strip()
        self._owns_client = client is None
        self._client = client or httpx.Client(
            base_url=base_url.rstrip("/"), timeout=timeout_seconds, headers=headers
        )

    def get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        with observe_span(
            "java_backend.catalog.get",
            as_type="span",
            attributes={"http.method": "GET", "http.path": path},
            input_data={"path": path, "params": params},
        ) as span:
            try:
                response = self._client.get(path, params=params)
                if (
                    response.status_code == 401
                    and "Authorization" in self._client.headers
                    and "X-Internal-Service-Token" in self._client.headers
                ):
                    fallback_headers = {
                        k: v
                        for k, v in self._client.headers.items()
                        if k.lower() != "authorization"
                    }
                    response = self._client.get(path, params=params, headers=fallback_headers)
                response.raise_for_status()
                set_span_output(span, {"status_code": response.status_code})
                return response.json()
            except httpx.HTTPStatusError as exc:
                raise JavaCatalogError(path, exc.response.status_code) from exc
            except (httpx.HTTPError, ValueError) as exc:
                raise JavaCatalogError(path) from exc

    def get_page(self, path: str, params: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        payload = self.get(path, {"page": 0, "size": 100, **(params or {})})
        if isinstance(payload, dict) and isinstance(payload.get("content"), list):
            items = [item for item in payload["content"] if isinstance(item, dict)]
            page = int((params or {}).get("page", 0))
            total_pages = int(payload.get("totalPages", page + 1))
            while page + 1 < total_pages:
                page += 1
                next_page = self.get(path, {"size": 100, **(params or {}), "page": page})
                if not isinstance(next_page, dict) or not isinstance(next_page.get("content"), list):
                    raise JavaCatalogError(path, 502)
                items.extend(item for item in next_page["content"] if isinstance(item, dict))
            return items
        return payload if isinstance(payload, list) else []

    def get_many(self, paths: Iterable[str]) -> dict[str, Any]:
        return {path: self.get(path) for path in paths}

    def close(self) -> None:
        if self._owns_client:
            self._client.close()


__all__ = ["JavaCatalogClient", "JavaCatalogError"]
