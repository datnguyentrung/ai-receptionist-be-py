"""Trusted dataset registry and field profiling for presentation compilation."""

from __future__ import annotations

import json
import re
from datetime import date, datetime
from decimal import Decimal
from typing import Any
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field

from app.core.observability import _is_sensitive_key

_INTERNAL_EXACT_KEYS = frozenset(
    {
        "id",
        "tenantid",
        "tenant_id",
        "createdat",
        "created_at",
        "updatedat",
        "updated_at",
        "deletedat",
        "deleted_at",
        "version",
        "internalstatus",
        "internalmetadata",
        "auditlog",
        "rawpayload",
    }
)

_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_ISO_DATETIME_RE = re.compile(
    r"^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:?\d{2})?$"
)
_FIELD_PATH_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*){0,2}$")


def is_internal_or_technical_field(key: str) -> bool:
    """Return True for technical IDs and audit metadata that must not be displayed."""
    stripped = key.strip()
    if not stripped:
        return True
    lowered = stripped.lower()
    if lowered in _INTERNAL_EXACT_KEYS:
        return True
    return lowered.endswith("_id") or (len(stripped) > 2 and stripped.endswith("Id"))


def is_sensitive_field(key: str) -> bool:
    """Return True for credentials, secrets, or sensitive PII field names."""
    return _is_sensitive_key(key)


def is_valid_field_path(path: str) -> bool:
    """Allow only simple dot-separated identifier paths (no index/expression syntax)."""
    return bool(_FIELD_PATH_RE.match(path.strip()))


def resolve_record_field(record: dict[str, Any], path: str) -> tuple[bool, Any]:
    """Safely resolve a validated field path against a trusted record."""
    if not is_valid_field_path(path):
        return False, None
    current: Any = record
    for segment in path.split("."):
        if not isinstance(current, dict) or segment not in current:
            return False, None
        current = current[segment]
    return True, current


def extract_records_from_payload(payload: Any) -> list[dict[str, Any]]:
    """Extract normalized business entity dictionaries from tool payloads."""
    if isinstance(payload, list):
        return [item for item in payload if isinstance(item, dict)]
    if not isinstance(payload, dict):
        return []
    resources = payload.get("resources")
    if isinstance(resources, dict):
        flattened: list[dict[str, Any]] = []
        for key, nested in resources.items():
            if key in {"graphKnowledge", "missing_entities"}:
                continue
            if isinstance(nested, list):
                flattened.extend(item for item in nested if isinstance(item, dict))
            elif isinstance(nested, dict):
                flattened.append(nested)
        # An explicit empty collection is not a metadata record.
        return flattened
    for key in ("branches", "trainingPlans", "courses", "items", "records"):
        candidate = payload.get(key)
        if isinstance(candidate, list) and any(isinstance(x, dict) for x in candidate):
            return [x for x in candidate if isinstance(x, dict)]
    # GraphRAG / non-tabular payloads without entity rows should stay empty for UI tables
    if set(payload.keys()) <= {
        "passages",
        "facts",
        "status",
        "abstention_message",
        "citations",
        "scope_key",
        "scopeKey",
        "abstentionMessage",
        "query",
        "source",
        "message",
    }:
        return []
    return [payload]


def _infer_scalar_type(values: list[Any]) -> tuple[str, str | None]:
    non_null = [v for v in values if v is not None]
    if not non_null:
        return "null", None
    if all(isinstance(v, bool) for v in non_null):
        return "boolean", None
    if all(isinstance(v, int) and not isinstance(v, bool) for v in non_null):
        return "integer", None
    if all(
        isinstance(v, (int, float, Decimal)) and not isinstance(v, bool)
        for v in non_null
    ):
        return "number", None
    if all(isinstance(v, (date, datetime)) for v in non_null):
        has_time = any(isinstance(v, datetime) for v in non_null)
        return ("datetime" if has_time else "date"), None
    if all(isinstance(v, str) for v in non_null):
        str_vals = [str(v).strip() for v in non_null if str(v).strip()]
        if str_vals and all(_ISO_DATE_RE.match(s) for s in str_vals):
            return "string", "date"
        if str_vals and all(_ISO_DATETIME_RE.match(s) for s in str_vals):
            return "string", "datetime"
        if str_vals and all(
            re.match(r"^[A-Z][A-Z0-9_]{1,40}$", s) is not None for s in str_vals
        ):
            return "string", "enum_code"
        return "string", None
    if all(isinstance(v, list) for v in non_null):
        return "array", None
    if all(isinstance(v, dict) for v in non_null):
        return "object", None
    return "mixed", None


class DatasetField(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="forbid")

    path: str
    data_type: str = Field(alias="dataType")
    nullable: bool = False
    description: str | None = None
    semantic_type: str | None = Field(default=None, alias="semanticType")
    displayable: bool = False
    sensitive: bool = False
    distinct_values: list[str | int | float | bool] = Field(
        default_factory=list, alias="distinctValues"
    )


class TrustedDataset(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="forbid")

    dataset_id: str = Field(alias="datasetId")
    request_id: str = Field(alias="requestId")
    tenant_id: str = Field(alias="tenantId")
    user_id: str = Field(default="", alias="userId")
    session_id: str = Field(default="", alias="sessionId")
    source_tool: str = Field(alias="sourceTool")
    entity_type: str = Field(default="BUSINESS_DATA", alias="entityType")
    branch_id: str = Field(default="single", alias="branchId")
    fields: list[DatasetField] = Field(default_factory=list)
    records: list[dict[str, Any]] = Field(default_factory=list)
    total_count: int = Field(alias="totalCount")
    truncated: bool = False
    metadata: dict[str, Any] = Field(default_factory=dict)

    def field_map(self) -> dict[str, DatasetField]:
        return {f.path: f for f in self.fields}

    def displayable_field_paths(self) -> list[str]:
        return [f.path for f in self.fields if f.displayable and not f.sensitive]


def profile_dataset_fields(
    records: list[dict[str, Any]],
    *,
    max_scan_rows: int = 100,
) -> list[DatasetField]:
    """Build deterministic field profiles and displayability flags from records."""
    sample = records[:max_scan_rows]
    seen_keys: list[str] = []
    for row in sample:
        for key in row:
            if key not in seen_keys:
                seen_keys.append(key)

    fields: list[DatasetField] = []
    for key in seen_keys:
        if not is_valid_field_path(key):
            continue
        values = [row.get(key) for row in sample if key in row]
        nullable = any(v is None for v in values) or any(key not in row for row in sample)
        data_type, semantic_type = _infer_scalar_type(values)
        sensitive = is_sensitive_field(key)
        internal = is_internal_or_technical_field(key)
        is_scalar = data_type in {
            "string",
            "integer",
            "number",
            "boolean",
            "date",
            "datetime",
        }
        displayable = bool(is_scalar and not sensitive and not internal)

        distinct: list[str | int | float | bool] = []
        if displayable and data_type in {"string", "boolean", "integer"}:
            for val in values:
                if isinstance(val, (str, int, float, bool)) and val not in distinct:
                    if isinstance(val, str) and len(val) > 80:
                        continue
                    distinct.append(val)
                if len(distinct) > 20:
                    distinct = []
                    break

        fields.append(
            DatasetField(
                path=key,
                dataType=data_type,
                nullable=nullable,
                semanticType=semantic_type,
                displayable=displayable,
                sensitive=sensitive,
                distinctValues=distinct,
            )
        )
    return fields


class DatasetRegistry:
    """Request-scoped trusted dataset store with tenant/invocation isolation."""

    def __init__(
        self,
        *,
        request_id: str,
        tenant_id: str,
        user_id: str = "",
        session_id: str = "",
    ) -> None:
        self.request_id = request_id
        self.tenant_id = tenant_id
        self.user_id = user_id
        self.session_id = session_id
        self._datasets: dict[str, TrustedDataset] = {}
        self._aliases: dict[str, str] = {}
        self._counter = 0

    def register(
        self,
        dataset: TrustedDataset | None = None,
        *,
        source: str = "",
        records: list[dict[str, Any]] | None = None,
        entity_type: str = "BUSINESS_DATA",
        branch_id: str = "single",
        dataset_id: str | None = None,
        alias_ref: str | None = None,
        metadata: dict[str, Any] | None = None,
        max_stored_records: int = 200,
    ) -> str:
        """Register a TrustedDataset and return its canonical datasetRef."""
        if dataset is None:
            raw_records = list(records or [])
            total = len(raw_records)
            truncated = total > max_stored_records
            bounded_records = raw_records[:max_stored_records]
            self._counter += 1
            resolved_id = dataset_id or f"dataset_{self._counter:02d}_{uuid4().hex[:6]}"
            fields = profile_dataset_fields(bounded_records)
            dataset = TrustedDataset(
                datasetId=resolved_id,
                requestId=self.request_id,
                tenantId=self.tenant_id,
                userId=self.user_id,
                sessionId=self.session_id,
                sourceTool=source or "unknown_tool",
                entityType=entity_type,
                branchId=branch_id,
                fields=fields,
                records=bounded_records,
                totalCount=total,
                truncated=truncated,
                metadata=dict(metadata or {}),
            )
        else:
            if (
                dataset.tenant_id != self.tenant_id
                or dataset.request_id != self.request_id
            ):
                raise PermissionError(
                    "Cannot register dataset belonging to another tenant or request"
                )
        self._datasets[dataset.dataset_id] = dataset
        if alias_ref:
            self._aliases[alias_ref] = dataset.dataset_id
        return dataset.dataset_id

    def resolve(
        self,
        dataset_ref: str,
        *,
        tenant_id: str | None = None,
        request_id: str | None = None,
    ) -> TrustedDataset:
        """Resolve a datasetRef with strict tenant and request ownership checks."""
        canonical = self._aliases.get(dataset_ref, dataset_ref)
        dataset = self._datasets.get(canonical)
        if dataset is None:
            raise KeyError(f"Unknown or expired datasetRef: {dataset_ref}")
        expected_tenant = self.tenant_id if tenant_id is None else tenant_id
        expected_request = self.request_id if request_id is None else request_id
        if dataset.tenant_id != expected_tenant:
            raise PermissionError("Dataset tenant mismatch")
        if dataset.request_id != expected_request:
            raise PermissionError("Dataset request mismatch")
        return dataset

    def describe(
        self,
        dataset_ref: str,
        *,
        max_preview_rows: int = 20,
        max_preview_bytes: int = 24_000,
    ) -> dict[str, Any]:
        """Project a safe, model-visible summary of one dataset."""
        dataset = self.resolve(dataset_ref)
        allowed_paths = dataset.displayable_field_paths()
        projected_rows: list[dict[str, Any]] = []
        preview_bytes = 0
        for row in dataset.records[:max_preview_rows]:
            projected_row = {
                path: row.get(path)
                for path in allowed_paths
                if path in row and row.get(path) is not None
            }
            if projected_row:
                encoded_size = len(
                    json.dumps(projected_row, ensure_ascii=False, default=str).encode()
                )
                if projected_rows and preview_bytes + encoded_size > max_preview_bytes:
                    break
                projected_rows.append(projected_row)
                preview_bytes += encoded_size
        sample_truncated = dataset.truncated or (
            len(dataset.records) > len(projected_rows)
        )
        present_paths = {k for row in projected_rows for k in row}
        projected_fields = []
        for f in dataset.fields:
            if not (f.displayable and not f.sensitive):
                continue
            if projected_rows and f.path not in present_paths:
                continue
            field_dict = f.model_dump(by_alias=True, exclude_none=True)
            if projected_rows and sample_truncated and f.data_type in {"string", "boolean", "integer"}:
                preview_distinct: list[str | int | float | bool] = []
                for row in projected_rows:
                    val = row.get(f.path)
                    if isinstance(val, (str, int, float, bool)) and val not in preview_distinct:
                        if isinstance(val, str) and len(val) > 80:
                            continue
                        preview_distinct.append(val)
                    if len(preview_distinct) > 20:
                        preview_distinct = []
                        break
                field_dict["distinctValues"] = preview_distinct
            projected_fields.append(field_dict)
        return {
            "datasetRef": dataset.dataset_id,
            "source": dataset.source_tool,
            "entityType": dataset.entity_type,
            "branchId": dataset.branch_id,
            "fields": projected_fields,
            "records": projected_rows,
            "sampleCount": len(projected_rows),
            "totalCount": dataset.total_count,
            "truncated": sample_truncated,
        }

    def list_available_datasets(self, *, max_preview_rows: int = 20) -> list[dict[str, Any]]:
        """List model-visible projections for all non-empty displayable datasets."""
        descriptions: list[dict[str, Any]] = []
        for dataset_id, dataset in self._datasets.items():
            if not dataset.records or not dataset.displayable_field_paths():
                continue
            descriptions.append(
                self.describe(dataset_id, max_preview_rows=max_preview_rows)
            )
        return descriptions

    def clear(self) -> None:
        self._datasets.clear()
        self._aliases.clear()


__all__ = [
    "DatasetField",
    "DatasetRegistry",
    "TrustedDataset",
    "extract_records_from_payload",
    "is_internal_or_technical_field",
    "is_sensitive_field",
    "is_valid_field_path",
    "profile_dataset_fields",
    "resolve_record_field",
]
