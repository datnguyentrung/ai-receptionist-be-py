"""Independent presentation validation pipeline before deterministic A2UI compilation."""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import urlparse
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from app.generative_ui.catalog import load_catalog
from app.generative_ui.presentation.dataset_registry import (
    DatasetField,
    DatasetRegistry,
    TrustedDataset,
    is_internal_or_technical_field,
    is_sensitive_field,
    is_valid_field_path,
)
from app.generative_ui.presentation.formatters import resolve_display_mapping
from app.generative_ui.presentation.models import (
    ActionReference,
    ChartPresentationPlan,
    CollectionPresentationPlan,
    ComponentIntent,
    CustomPresentationPlan,
    DEFAULT_RESOURCE_LIMITS,
    FieldProjection,
    FormPresentationPlan,
    FormatterSpec,
    FormatterType,
    PresentationPlan,
    PresentationResourceLimits,
    PresentationValidationResult,
    SummaryPresentationPlan,
    TablePresentationPlan,
    ValidationIssue,
)
from app.generative_ui.presentation_policy import PresentationEligibility

_RAW_ENUM_TOKEN_RE = re.compile(r"^[A-Z][A-Z0-9_]{2,}$")
_VALID_CURRENCY_RE = re.compile(r"^[A-Z]{3}$")


def _validate_formatter(
    formatter: FormatterSpec | None,
    field_info: DatasetField | None,
    path: str,
    issues: list[ValidationIssue],
) -> None:
    if formatter is None:
        return
    if formatter.currency is not None and not _VALID_CURRENCY_RE.match(
        formatter.currency.strip().upper()
    ):
        issues.append(
            ValidationIssue(
                code="INVALID_CURRENCY_CODE",
                path=f"{path}.formatter.currency",
                message=f"Unsupported currency code: {formatter.currency}",
            )
        )
    if formatter.timezone is not None:
        try:
            ZoneInfo(formatter.timezone)
        except ZoneInfoNotFoundError:
            issues.append(
                ValidationIssue(
                    code="INVALID_TIMEZONE",
                    path=f"{path}.formatter.timezone",
                    message=f"Invalid timezone: {formatter.timezone}",
                )
            )
    if field_info is None:
        return
    numeric_types = {"integer", "number"}
    if (
        formatter.type
        in {
            FormatterType.INTEGER,
            FormatterType.DECIMAL,
            FormatterType.CURRENCY,
            FormatterType.PERCENTAGE,
            FormatterType.DURATION,
        }
        and field_info.data_type not in numeric_types
    ):
        issues.append(
            ValidationIssue(
                code="FORMATTER_TYPE_MISMATCH",
                path=f"{path}.formatter",
                message=f"Numeric formatter '{formatter.type.value}' incompatible with field type '{field_info.data_type}'",
            )
        )
    if formatter.type == FormatterType.BOOLEAN and field_info.data_type != "boolean":
        issues.append(
            ValidationIssue(
                code="FORMATTER_TYPE_MISMATCH",
                path=f"{path}.formatter",
                message=f"Boolean formatter incompatible with field type '{field_info.data_type}'",
            )
        )
    if formatter.type in {FormatterType.DATE, FormatterType.DATETIME} and (
        field_info.data_type not in {"date", "datetime", "string"}
    ):
        issues.append(
            ValidationIssue(
                code="FORMATTER_TYPE_MISMATCH",
                path=f"{path}.formatter",
                message=f"Temporal formatter incompatible with field type '{field_info.data_type}'",
            )
        )


def _validate_field_projection(
    projection: FieldProjection,
    dataset: TrustedDataset,
    path: str,
    issues: list[ValidationIssue],
) -> None:
    if not projection.label.strip():
        issues.append(
            ValidationIssue(
                code="EMPTY_FIELD_LABEL",
                path=f"{path}.label",
                message="Field label must not be blank",
            )
        )
    if not is_valid_field_path(projection.source_path):
        issues.append(
            ValidationIssue(
                code="INVALID_FIELD_PATH",
                path=f"{path}.sourcePath",
                message=f"Disallowed field path syntax: {projection.source_path}",
            )
        )
        return
    if is_sensitive_field(projection.source_path) or is_internal_or_technical_field(
        projection.source_path
    ):
        issues.append(
            ValidationIssue(
                code="FIELD_NOT_DISPLAYABLE",
                path=f"{path}.sourcePath",
                message=f"Internal or sensitive field is forbidden: {projection.source_path}",
            )
        )
        return

    field_map = dataset.field_map()
    field_info = field_map.get(projection.source_path)
    if field_info is None:
        issues.append(
            ValidationIssue(
                code="FIELD_NOT_FOUND",
                path=f"{path}.sourcePath",
                message=f"Field '{projection.source_path}' does not exist in dataset '{dataset.dataset_id}'",
            )
        )
        return
    if not field_info.displayable or field_info.sensitive:
        issues.append(
            ValidationIssue(
                code="FIELD_NOT_DISPLAYABLE",
                path=f"{path}.sourcePath",
                message=f"Field '{projection.source_path}' is not displayable",
            )
        )
        return

    _validate_formatter(projection.formatter, field_info, path, issues)

    # Validate display_values against observed dataset values
    observed_values = [
        row.get(projection.source_path)
        for row in dataset.records
        if projection.source_path in row and row.get(projection.source_path) is not None
    ]
    if projection.display_values:
        seen_sources: list[Any] = []
        distinct_labels: dict[str, set[str]] = {}
        for idx, mapping in enumerate(projection.display_values):
            if any(
                (type(s) is type(mapping.source_value) and s == mapping.source_value)
                or (
                    not isinstance(s, bool)
                    and not isinstance(mapping.source_value, bool)
                    and str(s) == str(mapping.source_value)
                )
                for s in seen_sources
            ):
                issues.append(
                    ValidationIssue(
                        code="DUPLICATE_DISPLAY_MAPPING",
                        path=f"{path}.displayValues[{idx}]",
                        message=f"Duplicate display mapping for sourceValue '{mapping.source_value}'",
                    )
                )
            seen_sources.append(mapping.source_value)
            if observed_values and not any(
                (
                    type(v) is bool
                    and type(mapping.source_value) is bool
                    and v == mapping.source_value
                )
                or (
                    not isinstance(v, bool)
                    and not isinstance(mapping.source_value, bool)
                    and str(v) == str(mapping.source_value)
                )
                for v in observed_values
            ):
                issues.append(
                    ValidationIssue(
                        code="UNKNOWN_DISPLAY_SOURCE_VALUE",
                        path=f"{path}.displayValues[{idx}].sourceValue",
                        message=f"Source value '{mapping.source_value}' not present in dataset '{dataset.dataset_id}'",
                    )
                )
            distinct_labels.setdefault(mapping.display_label.strip().lower(), set()).add(
                str(mapping.source_value)
            )
        # Reject collapsing distinct business values into one ambiguous label
        for label_key, sources in distinct_labels.items():
            if len(sources) > 1:
                issues.append(
                    ValidationIssue(
                        code="COLLAPSED_DISPLAY_MAPPING",
                        path=f"{path}.displayValues",
                        message=f"Multiple distinct values {sorted(sources)} collapsed into '{label_key}'",
                    )
                )

    # Enum-like technical codes must have semantic display mapping
    if field_info.semantic_type == "enum_code" and observed_values:
        unmapped = [
            str(v)
            for v in observed_values
            if isinstance(v, str)
            and _RAW_ENUM_TOKEN_RE.match(v)
            and resolve_display_mapping(v, projection.display_values) is None
        ]
        if unmapped:
            issues.append(
                ValidationIssue(
                    code="UNMAPPED_ENUM_VALUE",
                    path=f"{path}.displayValues",
                    message=f"Enum field '{projection.source_path}' missing display mapping for {sorted(set(unmapped))}",
                )
            )


def _validate_actions(
    actions: list[ActionReference],
    eligibility: PresentationEligibility,
    limits: PresentationResourceLimits,
    issues: list[ValidationIssue],
) -> None:
    if len(actions) > limits.max_actions:
        issues.append(
            ValidationIssue(
                code="ACTION_LIMIT_EXCEEDED",
                path="actions",
                message=f"Too many actions ({len(actions)} > {limits.max_actions})",
            )
        )
    allowed = set(eligibility.available_action_refs)
    for idx, act in enumerate(actions):
        if act.action_ref not in allowed:
            issues.append(
                ValidationIssue(
                    code="UNAUTHORIZED_ACTION_REF",
                    path=f"actions[{idx}].actionRef",
                    message=f"Action '{act.action_ref}' is not allowlisted for this request",
                )
            )


def _validate_custom_tree(
    node: ComponentIntent,
    *,
    depth: int,
    counter: list[int],
    catalog_components: dict[str, Any],
    allowed_components: set[str],
    eligibility: PresentationEligibility,
    limits: PresentationResourceLimits,
    path: str,
    issues: list[ValidationIssue],
) -> None:
    counter[0] += 1
    if counter[0] > limits.max_plan_nodes:
        issues.append(
            ValidationIssue(
                code="PLAN_NODE_LIMIT_EXCEEDED",
                path=path,
                message=f"Plan exceeds maximum nodes ({limits.max_plan_nodes})",
            )
        )
        return
    if depth > limits.max_plan_depth:
        issues.append(
            ValidationIssue(
                code="PLAN_DEPTH_LIMIT_EXCEEDED",
                path=path,
                message=f"Plan exceeds maximum depth ({limits.max_plan_depth})",
            )
        )
        return
    if node.component not in catalog_components:
        issues.append(
            ValidationIssue(
                code="UNKNOWN_COMPONENT",
                path=f"{path}.component",
                message=f"Component '{node.component}' not in catalog",
            )
        )
        return
    if allowed_components and node.component not in allowed_components:
        issues.append(
            ValidationIssue(
                code="COMPONENT_NOT_ALLOWED",
                path=f"{path}.component",
                message=f"Component '{node.component}' not permitted by presentation policy",
            )
        )
    schema = catalog_components[node.component]
    allowed_props = set(schema.get("properties", {}).keys()) - {"component", "children", "id"}
    for prop_key, prop_val in node.properties.items():
        if prop_key not in allowed_props:
            issues.append(
                ValidationIssue(
                    code="UNSUPPORTED_COMPONENT_PROP",
                    path=f"{path}.properties.{prop_key}",
                    message=f"Property '{prop_key}' is not supported by '{node.component}'",
                )
            )
        if prop_key.lower() in {"url", "src", "href", "thumbnailurl"} and isinstance(
            prop_val, str
        ):
            parsed = urlparse(prop_val)
            if parsed.scheme not in {"http", "https"} or not parsed.netloc:
                issues.append(
                    ValidationIssue(
                        code="UNSAFE_URL",
                        path=f"{path}.properties.{prop_key}",
                        message=f"Unsafe URL in '{prop_key}'",
                    )
                )
        if isinstance(prop_val, str) and len(prop_val) > limits.max_text_length:
            issues.append(
                ValidationIssue(
                    code="TEXT_LENGTH_EXCEEDED",
                    path=f"{path}.properties.{prop_key}",
                    message=f"Text exceeds {limits.max_text_length} chars",
                )
            )
    if node.action is not None:
        _validate_actions([node.action], eligibility, limits, issues)

    allowed_children = set(schema.get("allowedChildren") or [])
    for idx, child in enumerate(node.children):
        if allowed_children and child.component not in allowed_children:
            issues.append(
                ValidationIssue(
                    code="INVALID_CHILD_COMPONENT",
                    path=f"{path}.children[{idx}]",
                    message=f"Child '{child.component}' not allowed inside '{node.component}'",
                )
            )
        _validate_custom_tree(
            child,
            depth=depth + 1,
            counter=counter,
            catalog_components=catalog_components,
            allowed_components=allowed_components,
            eligibility=eligibility,
            limits=limits,
            path=f"{path}.children[{idx}]",
            issues=issues,
        )


class PresentationValidator:
    """Validate PresentationPlan structure, policy eligibility, datasets, fields, and actions."""

    def __init__(self, limits: PresentationResourceLimits | None = None) -> None:
        self.limits = limits or DEFAULT_RESOURCE_LIMITS

    def validate(
        self,
        plan: PresentationPlan,
        *,
        registry: DatasetRegistry,
        eligibility: PresentationEligibility,
        tenant_id: str,
        request_id: str,
    ) -> PresentationValidationResult:
        issues: list[ValidationIssue] = []

        if not eligibility.enabled:
            issues.append(
                ValidationIssue(
                    code="PRESENTATION_DISABLED",
                    path="component",
                    message=eligibility.reason or "Presentation is disabled by policy",
                )
            )
            return PresentationValidationResult(valid=False, issues=issues)

        catalog_components = load_catalog().document["components"]
        if plan.component not in catalog_components:
            issues.append(
                ValidationIssue(
                    code="UNSUPPORTED_COMPONENT",
                    path="component",
                    message=f"Component '{plan.component}' is not in the catalog",
                )
            )
            return PresentationValidationResult(valid=False, issues=issues)

        allowed_components = set(eligibility.allowed_components)
        if allowed_components and plan.component not in allowed_components:
            issues.append(
                ValidationIssue(
                    code="COMPONENT_NOT_ELIGIBLE",
                    path="component",
                    message=f"Component '{plan.component}' is outside policy allowed components",
                )
            )
            return PresentationValidationResult(valid=False, issues=issues)

        dataset: TrustedDataset | None = None
        dataset_ref = getattr(plan, "dataset_ref", None)
        if dataset_ref is not None:
            if (
                eligibility.available_dataset_refs
                and dataset_ref not in eligibility.available_dataset_refs
            ):
                issues.append(
                    ValidationIssue(
                        code="DATASET_NOT_ELIGIBLE",
                        path="datasetRef",
                        message=f"Dataset '{dataset_ref}' is not in eligible datasets",
                    )
                )
                return PresentationValidationResult(valid=False, issues=issues)
            try:
                dataset = registry.resolve(
                    dataset_ref, tenant_id=tenant_id, request_id=request_id
                )
            except (KeyError, PermissionError) as exc:
                issues.append(
                    ValidationIssue(
                        code="DATASET_NOT_FOUND",
                        path="datasetRef",
                        message=str(exc),
                    )
                )
                return PresentationValidationResult(valid=False, issues=issues)
            if not dataset.records:
                issues.append(
                    ValidationIssue(
                        code="EMPTY_DATASET",
                        path="datasetRef",
                        message=f"Dataset '{dataset_ref}' has no records",
                    )
                )
                return PresentationValidationResult(valid=False, issues=issues)

        if isinstance(plan, TablePresentationPlan):
            assert dataset is not None
            if len(plan.columns) > self.limits.max_table_columns:
                issues.append(
                    ValidationIssue(
                        code="TABLE_COLUMN_LIMIT_EXCEEDED",
                        path="columns",
                        message=f"Too many columns ({len(plan.columns)} > {self.limits.max_table_columns})",
                    )
                )
            if plan.max_rows is not None and plan.max_rows > self.limits.max_table_rows:
                issues.append(
                    ValidationIssue(
                        code="TABLE_ROW_LIMIT_EXCEEDED",
                        path="maxRows",
                        message=f"maxRows exceeds limit ({self.limits.max_table_rows})",
                    )
                )
            for idx, col in enumerate(plan.columns):
                _validate_field_projection(col, dataset, f"columns[{idx}]", issues)

        elif isinstance(plan, CollectionPresentationPlan):
            assert dataset is not None
            if (
                plan.max_items is not None
                and plan.max_items > self.limits.max_collection_items
            ):
                issues.append(
                    ValidationIssue(
                        code="COLLECTION_ITEM_LIMIT_EXCEEDED",
                        path="maxItems",
                        message=f"maxItems exceeds limit ({self.limits.max_collection_items})",
                    )
                )
            _validate_field_projection(plan.primary_field, dataset, "primaryField", issues)
            for idx, sec in enumerate(plan.secondary_fields):
                _validate_field_projection(
                    sec, dataset, f"secondaryFields[{idx}]", issues
                )
            for attr, field_proj in (
                ("dateField", plan.date_field),
                ("timeField", plan.time_field),
                ("endTimeField", plan.end_time_field),
                ("locationField", plan.location_field),
                ("statusField", plan.status_field),
            ):
                if field_proj is not None:
                    _validate_field_projection(field_proj, dataset, attr, issues)

        elif isinstance(plan, ChartPresentationPlan):
            assert dataset is not None
            if (
                plan.max_points is not None
                and plan.max_points > self.limits.max_chart_points
            ):
                issues.append(
                    ValidationIssue(
                        code="CHART_POINT_LIMIT_EXCEEDED",
                        path="maxPoints",
                        message=f"maxPoints exceeds limit ({self.limits.max_chart_points})",
                    )
                )
            _validate_field_projection(
                plan.category_field, dataset, "categoryField", issues
            )
            field_map = dataset.field_map()
            for idx, series in enumerate(plan.series):
                info = field_map.get(series.source_path)
                if info is None or not info.displayable or info.sensitive:
                    issues.append(
                        ValidationIssue(
                            code="FIELD_NOT_DISPLAYABLE",
                            path=f"series[{idx}].sourcePath",
                            message=f"Chart series field '{series.source_path}' is missing or not displayable",
                        )
                    )
                    continue
                if info.data_type not in {"integer", "number"}:
                    issues.append(
                        ValidationIssue(
                            code="CHART_SERIES_NOT_NUMERIC",
                            path=f"series[{idx}].sourcePath",
                            message=f"Chart series '{series.source_path}' must be numeric, got '{info.data_type}'",
                        )
                    )

        elif isinstance(plan, SummaryPresentationPlan):
            if plan.value_field is not None:
                if dataset is None:
                    issues.append(
                        ValidationIssue(
                            code="DATASET_REQUIRED",
                            path="datasetRef",
                            message="datasetRef is required when valueField is set",
                        )
                    )
                else:
                    _validate_field_projection(
                        plan.value_field, dataset, "valueField", issues
                    )

        elif isinstance(plan, FormPresentationPlan):
            actions_to_check: list[ActionReference] = list(plan.actions)
            if plan.submit_action is not None:
                actions_to_check.append(plan.submit_action)
            _validate_actions(actions_to_check, eligibility, self.limits, issues)
            if plan.component in {"form", "multi_step_form"} and plan.submit_action is None:
                issues.append(
                    ValidationIssue(
                        code="MISSING_SUBMIT_ACTION",
                        path="submitAction",
                        message="Form requires an allowlisted submitAction",
                    )
                )
            # Check option value uniqueness
            opt_values = [opt.value for opt in plan.options]
            if len(opt_values) != len(set(opt_values)):
                issues.append(
                    ValidationIssue(
                        code="DUPLICATE_OPTION_VALUE",
                        path="options",
                        message="Option values must be unique",
                    )
                )
            for idx, field in enumerate(plan.fields):
                f_vals = [opt.value for opt in field.options]
                if len(f_vals) != len(set(f_vals)):
                    issues.append(
                        ValidationIssue(
                            code="DUPLICATE_OPTION_VALUE",
                            path=f"fields[{idx}].options",
                            message=f"Option values in '{field.field_key}' must be unique",
                        )
                    )

        elif isinstance(plan, CustomPresentationPlan):
            _validate_custom_tree(
                plan.root,
                depth=1,
                counter=[0],
                catalog_components=catalog_components,
                allowed_components=allowed_components,
                eligibility=eligibility,
                limits=self.limits,
                path="root",
                issues=issues,
            )

        return PresentationValidationResult(
            valid=len(issues) == 0,
            validatedPlan=plan if len(issues) == 0 else None,
            issues=issues,
        )


__all__ = ["PresentationValidator"]
