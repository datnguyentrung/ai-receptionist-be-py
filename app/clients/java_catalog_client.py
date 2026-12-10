"""Asynchronous read-only adapter for the Java catalogue APIs used by ADK tools."""

from __future__ import annotations

import asyncio
from collections.abc import Iterable
from typing import Any

import httpx

from app.core.observability import observe_span, set_span_error, set_span_output
from app.core.latency import measure_step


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
        client: httpx.AsyncClient | None = None,
    ) -> None:
        headers = {"Accept": "application/json"}
        if bearer_token.strip():
            headers["Authorization"] = f"Bearer {bearer_token.strip()}"
        if internal_service_token.strip():
            headers["X-Internal-Service-Token"] = internal_service_token.strip()
        if tenant_id and tenant_id.strip():
            headers["X-Tenant-Id"] = tenant_id.strip()
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(
            base_url=base_url.rstrip("/"), timeout=timeout_seconds, headers=headers
        )

    async def get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        with observe_span(
            "java_backend.catalog.get",
            as_type="span",
            attributes={"http.method": "GET", "http.path": path},
            input_data={"path": path, "params": params},
        ) as span:
            try:
                with measure_step("java.http", path=path) as timing:
                    response = await self._client.get(path, params=params)
                    timing["statusCode"] = response.status_code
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
                    with measure_step("java.http", path=path, authFallback=True) as timing:
                        response = await self._client.get(path, params=params, headers=fallback_headers)
                        timing["statusCode"] = response.status_code
                response.raise_for_status()
                payload = response.json()
                set_span_output(span, {"status_code": response.status_code, "body": payload})
                return payload
            except httpx.HTTPStatusError as exc:
                set_span_error(span, exc, status_code=exc.response.status_code)
                raise JavaCatalogError(path, exc.response.status_code) from exc
            except (httpx.HTTPError, ValueError) as exc:
                set_span_error(span, exc)
                raise JavaCatalogError(path) from exc

    async def get_page(self, path: str, params: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        payload = await self.get(path, {"page": 0, "size": 100, **(params or {})})
        if isinstance(payload, dict) and isinstance(payload.get("content"), list):
            items = [item for item in payload["content"] if isinstance(item, dict)]
            page = int((params or {}).get("page", 0))
            total_pages = int(payload.get("totalPages", page + 1))
            if page + 1 < total_pages:
                remaining_pages = await asyncio.gather(
                    *(
                        self.get(path, {"size": 100, **(params or {}), "page": next_page_idx})
                        for next_page_idx in range(page + 1, total_pages)
                    )
                )
                for next_page in remaining_pages:
                    if not isinstance(next_page, dict) or not isinstance(next_page.get("content"), list):
                        raise JavaCatalogError(path, 502)
                    items.extend(item for item in next_page["content"] if isinstance(item, dict))
            return items
        return payload if isinstance(payload, list) else []

    async def get_many(self, paths: Iterable[str]) -> dict[str, Any]:
        path_list = list(paths)
        results = await asyncio.gather(*(self.get(path) for path in path_list))
        return dict(zip(path_list, results))

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    async def __aenter__(self) -> JavaCatalogClient:
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.aclose()


__all__ = ["JavaCatalogClient", "JavaCatalogError"]
