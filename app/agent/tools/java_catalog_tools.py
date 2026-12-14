"""Shared Java API helpers for deterministic catalogue-backed agent tools."""

from __future__ import annotations

import asyncio
import copy
import inspect
import json
import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol

logger = logging.getLogger(__name__)

from app.agent.orchestration.execution_budget import current_execution_budget
from app.clients.java_catalog_client import JavaCatalogClient, JavaCatalogError
from app.core.config import settings
from app.core.tenant_context import get_current_tenant_context


# These resources resolve an active user/person in the Java service layer.
CALLER_SCOPED_RESOURCES = ("/class-sessions", "/course-staff-assignments", "/me/", "/training-plans/registration-catalog")


def requires_caller(path: str) -> bool:
    return any(path == prefix or path.startswith(prefix.rstrip("/") + "/") for prefix in CALLER_SCOPED_RESOURCES)


def java_catalog_client(path: str = "") -> JavaCatalogClient:
    """Keep tenant-scoped internal reads separate from caller-scoped operations."""
    ctx = get_current_tenant_context()
    if ctx is None or not ctx.tenant_id.strip():
        raise JavaCatalogError(path, 401)
    scoped = requires_caller(path)
    caller = ctx.user_access_token.strip()
    if scoped and not caller:
        raise JavaCatalogError(path, 401)
    internal = settings.INTERNAL_GATEWAY_TOKEN.strip()
    # A deployment JWT may belong to another tenant. Never let it override the caller tenant.
    bearer = caller if scoped or not internal else ""
    return JavaCatalogClient(
        settings.JAVA_CLOUD_BASE_URL, settings.JAVA_REQUEST_TIMEOUT_SECONDS,
        bearer, tenant_id=ctx.tenant_id,
        internal_service_token="" if scoped else internal,
    )


async def list_resource(path: str, params: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    cache_key = "catalog:list:" + json.dumps(
        {"path": path, "params": params or {}}, sort_keys=True, ensure_ascii=False
    )
    budget = current_execution_budget.get()
    if budget is not None:
        hit, cached = await budget.get_resource_cache(cache_key)
        if hit:
            logger.info("JAVA_CATALOG_CACHE_HIT | kind=list | path=%s", path)
            return copy.deepcopy(cached)
    async with java_catalog_client(path) as client:
        result = await client.get_page(f"/api/v1{path}", params)
    if budget is not None:
        await budget.store_resource_cache(cache_key, copy.deepcopy(result))
    return result


async def get_resource(path: str) -> Any:
    cache_key = "catalog:get:" + path
    budget = current_execution_budget.get()
    if budget is not None:
        hit, cached = await budget.get_resource_cache(cache_key)
        if hit:
            logger.info("JAVA_CATALOG_CACHE_HIT | kind=get | path=%s", path)
            return copy.deepcopy(cached)
    async with java_catalog_client(path) as client:
        result = await client.get(f"/api/v1{path}")
    if budget is not None:
        await budget.store_resource_cache(cache_key, copy.deepcopy(result))
    return result


class CatalogReader(Protocol):
    async def list(
        self, path: str, params: dict[str, Any] | None = None
    ) -> list[dict[str, Any]]: ...

    async def get(self, path: str) -> Any: ...


class HttpCatalogReader:
    """Production adapter using the invocation-scoped cached HTTP helpers."""

    async def list(
        self, path: str, params: dict[str, Any] | None = None
    ) -> list[dict[str, Any]]:
        return await list_resource(path, params)

    async def get(self, path: str) -> Any:
        return await get_resource(path)


@dataclass(frozen=True, slots=True)
class FunctionCatalogReader:
    """Adapter for domain modules and in-memory tests."""

    list_fn: Callable[..., Any]
    get_fn: Callable[..., Any]

    async def list(
        self, path: str, params: dict[str, Any] | None = None
    ) -> list[dict[str, Any]]:
        value = self.list_fn(path, params) if params is not None else self.list_fn(path)
        return await value if inspect.isawaitable(value) else value

    async def get(self, path: str) -> Any:
        value = self.get_fn(path)
        return await value if inspect.isawaitable(value) else value


@dataclass(frozen=True, slots=True)
class CatalogCollectionSpec:
    path: str
    id_field: str
    detail_path: str | None = None
    required_fields: frozenset[str] = frozenset()
    max_items: int = 10


async def resolve_collection(
    spec: CatalogCollectionSpec,
    query: str,
    *,
    reader: CatalogReader | None = None,
) -> list[dict[str, Any]]:
    """List, filter and hydrate only records missing the promised fields."""
    active_reader = reader or HttpCatalogReader()
    listed = filter_by_query(await active_reader.list(spec.path), query)
    selected = listed[: max(0, spec.max_items)]
    missing_indexes = [
        index
        for index, item in enumerate(selected)
        if spec.detail_path
        and item.get(spec.id_field) is not None
        and any(item.get(field) is None for field in spec.required_fields)
    ]
    if not missing_indexes:
        logger.info(
            "JAVA_CATALOG_RESOLVE | path=%s | listed=%s | hydrated=0",
            spec.path,
            len(selected),
        )
        return selected

    detail_results = await asyncio.gather(
        *(
            active_reader.get(
                spec.detail_path.format(id=selected[index][spec.id_field])
            )
            for index in missing_indexes
        )
    )
    resolved = [dict(item) for item in selected]
    for index, detail in zip(missing_indexes, detail_results):
        if isinstance(detail, dict):
            resolved[index] = detail
    logger.info(
        "JAVA_CATALOG_RESOLVE | path=%s | listed=%s | hydrated=%s",
        spec.path,
        len(selected),
        len(missing_indexes),
    )
    return resolved


def calendar_window() -> dict[str, str]:
    start = datetime.now(tz=UTC).date()
    return {"fromDate": start.isoformat(), "toDate": (start + timedelta(days=60)).isoformat()}


def filter_by_query(items: list[dict[str, Any]], query: str) -> list[dict[str, Any]]:
    terms = [term.casefold() for term in query.split() if term.strip()]
    if not terms:
        return items
    matched = [
        item
        for item in items
        if all(term in json.dumps(item, ensure_ascii=False).casefold() for term in terms)
    ]
    return matched or items


from pydantic import BaseModel


class CatalogToolResponse(BaseModel):
    """Uniform response contract for Java catalog tools."""

    source: str = "java-api"
    query: str
    resources: dict[str, Any] | None = None
    message: str | None = None
    error: str | None = None
    status_code: int | None = None


_NOISY_METADATA_KEYS = frozenset(
    {
        "createdAt",
        "updatedAt",
        "createdBy",
        "updatedBy",
        "tenantId",
        "deleted",
        "isDeleted",
        "version",
        "etag",
        "sort",
        "pageable",
    }
)


def compact_payload(value: Any) -> Any:
    """Recursively strip noisy audit/null fields to keep tool JSON compact for the LLM."""
    if isinstance(value, dict):
        compacted: dict[str, Any] = {}
        for key, item in value.items():
            if key in _NOISY_METADATA_KEYS:
                continue
            cleaned = compact_payload(item)
            if cleaned is None or cleaned == {} or cleaned == []:
                continue
            compacted[key] = cleaned
        return compacted
    if isinstance(value, list):
        return [compact_payload(item) for item in value if item is not None]
    return value


def tool_result(query: str, resources: dict[str, Any], message: str | None = None) -> dict[str, Any]:
    """Return a compact, LLM-friendly success/failure contract for every Java tool."""
    compacted_resources = {
        key: compact_payload(val) for key, val in resources.items()
    }
    return CatalogToolResponse(
        query=query,
        resources=compacted_resources,
        message=message or None,
    ).model_dump(exclude_none=True)


def tool_error(query: str, exc: JavaCatalogError) -> dict[str, Any]:
    ctx = get_current_tenant_context()
    logger.warning(
        "JAVA_CATALOG_TOOL_ERROR | path=%s | statusCode=%s | query=%r | tenantId=%s | hasAgentToken=%s",
        exc.path,
        exc.status_code,
        query,
        ctx.tenant_id if ctx else None,
        bool(settings.JAVA_AGENT_API_TOKEN.strip()),
    )
    message = "Không thể lấy dữ liệu từ hệ thống quản lý lớp học. Vui lòng thử lại sau."
    if exc.status_code == 401:
        message = "Dịch vụ agent chưa được cấu hình quyền truy cập dữ liệu Java."
    elif exc.status_code == 403:
        message = "Tài khoản dịch vụ agent chưa có quyền đọc dữ liệu này."
    return CatalogToolResponse(
        query=query,
        error=message,
        status_code=exc.status_code,
    ).model_dump(exclude_none=True)


__all__ = [
    "CatalogCollectionSpec", "CatalogReader", "CatalogToolResponse", "FunctionCatalogReader", "HttpCatalogReader",
    "calendar_window", "filter_by_query", "get_resource", "list_resource",
    "resolve_collection", "tool_error", "tool_result",
]
