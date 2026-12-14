"""Declarative Semantic Presentation Plan models and typed validation contracts."""

from __future__ import annotations

from enum import Enum
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class ComposerPresentationMode(str, Enum):
    TEXT = "TEXT"
    UI = "UI"


class FormatterType(str, Enum):
    TEXT = "text"
    INTEGER = "integer"
    DECIMAL = "decimal"
    CURRENCY = "currency"
    PERCENTAGE = "percentage"
    DATE = "date"
    DATETIME = "datetime"
    DURATION = "duration"
    BOOLEAN = "boolean"


class FormatterSpec(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="forbid")

    type: FormatterType
    currency: str | None = Field(default=None, max_length=12)
    prefix: str | None = Field(default=None, max_length=40)
    suffix: str | None = Field(default=None, max_length=40)
    decimal_places: int | None = Field(
        default=None, alias="decimalPlaces", ge=0, le=6
    )
    date_format: str | None = Field(default=None, alias="dateFormat", max_length=40)
    timezone: str | None = Field(default=None, max_length=64)
    true_label: str | None = Field(default=None, alias="trueLabel", max_length=80)
    false_label: str | None = Field(default=None, alias="falseLabel", max_length=80)
    percentage_scale: Literal["ratio", "points"] = Field(
        default="points", alias="percentageScale"
    )


class DisplayValueMapping(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="forbid")

    source_value: str | int | float | bool = Field(alias="sourceValue")
    display_label: str = Field(alias="displayLabel", min_length=1, max_length=240)


class FieldProjection(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="forbid")

    source_path: str = Field(alias="sourcePath", min_length=1, max_length=120)
    label: str = Field(min_length=1, max_length=160)
    formatter: FormatterSpec | None = None
    display_values: list[DisplayValueMapping] = Field(
        default_factory=list, alias="displayValues"
    )
    alignment: Literal["start", "center", "end"] | None = None


class ActionReference(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="forbid")

    action_ref: str = Field(alias="actionRef", min_length=1, max_length=120)
    label: str = Field(min_length=1, max_length=240)
    variant: Literal["primary", "secondary", "outline", "ghost"] | None = None


class SelectOptionSpec(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="forbid")

    value: str = Field(min_length=1, max_length=160)
    label: str = Field(min_length=1, max_length=240)
    description: str | None = Field(default=None, max_length=800)
    disabled: bool | None = None


class PresentationPlanBase(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="forbid")

    plan_version: Literal["1.0"] = Field(default="1.0", alias="planVersion")
    component: str
    title: str | None = Field(default=None, max_length=240)
    description: str | None = Field(default=None, max_length=2000)
    locale: str = Field(default="vi-VN", max_length=24)


class TablePresentationPlan(PresentationPlanBase):
    component: Literal["data_table", "comparison_table"]
    dataset_ref: str = Field(alias="datasetRef", min_length=1, max_length=120)
    columns: list[FieldProjection] = Field(min_length=1, max_length=20)
    max_rows: int | None = Field(default=None, alias="maxRows", ge=1, le=100)


class CollectionPresentationPlan(PresentationPlanBase):
    component: Literal[
        "card_list",
        "card_grid",
        "carousel",
        "key_value_list",
        "schedule_list",
        "timeline",
        "stepper",
        "calendar",
        "accordion",
        "tabs",
    ]
    dataset_ref: str = Field(alias="datasetRef", min_length=1, max_length=120)
    primary_field: FieldProjection = Field(alias="primaryField")
    secondary_fields: list[FieldProjection] = Field(
        default_factory=list, alias="secondaryFields", max_length=15
    )
    date_field: FieldProjection | None = Field(default=None, alias="dateField")
    time_field: FieldProjection | None = Field(default=None, alias="timeField")
    end_time_field: FieldProjection | None = Field(default=None, alias="endTimeField")
    location_field: FieldProjection | None = Field(
        default=None, alias="locationField"
    )
    status_field: FieldProjection | None = Field(default=None, alias="statusField")
    image_field: str | None = Field(default=None, alias="imageField", max_length=120)
    orientation: Literal["vertical", "horizontal"] | None = None
    grid_columns: int | None = Field(default=None, alias="gridColumns", ge=1, le=6)
    max_items: int | None = Field(default=None, alias="maxItems", ge=1, le=100)


class ChartSeriesSpec(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="forbid")

    source_path: str = Field(alias="sourcePath", min_length=1, max_length=120)
    label: str = Field(min_length=1, max_length=160)
    formatter: FormatterSpec | None = None


class ChartPresentationPlan(PresentationPlanBase):
    component: Literal[
        "bar_chart",
        "line_chart",
        "pie_chart",
        "donut_chart",
        "area_chart",
    ]
    dataset_ref: str = Field(alias="datasetRef", min_length=1, max_length=120)
    category_field: FieldProjection = Field(alias="categoryField")
    series: list[ChartSeriesSpec] = Field(min_length=1, max_length=5)
    max_points: int | None = Field(default=None, alias="maxPoints", ge=1, le=100)


class SummaryPresentationPlan(PresentationPlanBase):
    component: Literal["info_card", "stat_card", "alert", "badge", "progress_bar"]
    dataset_ref: str | None = Field(default=None, alias="datasetRef", max_length=120)
    value_field: FieldProjection | None = Field(default=None, alias="valueField")
    label: str | None = Field(default=None, max_length=240)
    unit: str | None = Field(default=None, max_length=80)
    trend: str | None = Field(default=None, max_length=160)
    tone: Literal["info", "success", "warning", "error", "brand", "neutral"] | None = (
        None
    )


class FormFieldIntent(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="forbid")

    field_key: str = Field(alias="fieldKey", min_length=1, max_length=80, pattern=r"^[A-Za-z][A-Za-z0-9_]*$")
    component: Literal[
        "text_input",
        "textarea",
        "number_input",
        "phone_input",
        "email_input",
        "date_picker",
        "time_picker",
        "date_range_picker",
        "file_upload",
        "image_upload",
        "radio_group",
        "checkbox_group",
        "dropdown",
        "multi_select",
        "segmented_control",
        "toggle_switch",
        "slider",
        "range_slider",
        "selectable_card_group",
        "rating",
        "search_input",
    ]
    label: str = Field(min_length=1, max_length=240)
    placeholder: str | None = Field(default=None, max_length=240)
    helper_text: str | None = Field(default=None, alias="helperText", max_length=400)
    required: bool = False
    options: list[SelectOptionSpec] = Field(default_factory=list, max_length=100)
    min_value: float | None = Field(default=None, alias="minValue")
    max_value: float | None = Field(default=None, alias="maxValue")
    step: float | None = None
    unit: str | None = Field(default=None, max_length=80)
    use_field_wrapper: bool = Field(default=False, alias="useFieldWrapper")
    default_value: str | int | float | bool | None = Field(default=None, alias="defaultValue")


class FormPresentationPlan(PresentationPlanBase):
    component: Literal[
        "form",
        "multi_step_form",
        "quick_replies",
        "action_button",
        "button_group",
        "cta_card",
        "confirmation",
        "feedback",
        "radio_group",
        "checkbox_group",
        "dropdown",
        "multi_select",
        "segmented_control",
        "selectable_card_group",
    ]
    fields: list[FormFieldIntent] = Field(default_factory=list, max_length=30)
    options: list[SelectOptionSpec] = Field(default_factory=list, max_length=50)
    submit_action: ActionReference | None = Field(default=None, alias="submitAction")
    actions: list[ActionReference] = Field(default_factory=list, max_length=12)
    confirm_label: str | None = Field(
        default=None, alias="confirmLabel", max_length=120
    )
    cancel_label: str | None = Field(
        default=None, alias="cancelLabel", max_length=120
    )
    total_steps: int | None = Field(default=None, alias="totalSteps", ge=1, le=20)


class ComponentIntent(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="forbid")

    component: str = Field(min_length=1, max_length=80)
    properties: dict[str, Any] = Field(default_factory=dict)
    action: ActionReference | None = None
    children: list["ComponentIntent"] = Field(default_factory=list, max_length=30)


class CustomPresentationPlan(PresentationPlanBase):
    component: Literal[
        "section",
        "stack",
        "grid",
        "divider",
        "markdown",
        "code_block",
        "link_button",
        "map",
        "image",
        "image_gallery",
        "video",
        "audio",
        "file_card",
        "link_preview",
        "text_input",
        "textarea",
        "number_input",
        "phone_input",
        "email_input",
        "date_picker",
        "time_picker",
        "date_range_picker",
        "file_upload",
        "image_upload",
        "toggle_switch",
        "slider",
        "range_slider",
        "rating",
        "search_input",
        "form_field",
    ]
    root: ComponentIntent


ComponentIntent.model_rebuild()

PresentationPlan = Annotated[
    TablePresentationPlan
    | CollectionPresentationPlan
    | ChartPresentationPlan
    | SummaryPresentationPlan
    | FormPresentationPlan
    | CustomPresentationPlan,
    Field(discriminator="component"),
]


class ComposerOutput(BaseModel):
    """Validated structured output produced by UnifiedResponseComposer."""

    model_config = ConfigDict(populate_by_name=True, extra="forbid")

    presentation_mode: ComposerPresentationMode = Field(alias="presentationMode")
    full_text_answer: str = Field(alias="fullTextAnswer", min_length=1, max_length=24000)
    supplementary_text: str | None = Field(
        default=None, alias="supplementaryText", max_length=8000
    )
    presentation_plan: PresentationPlan | None = Field(
        default=None, alias="presentationPlan"
    )
    additional_plans: list[PresentationPlan] = Field(
        default_factory=list, alias="additionalPlans", max_length=4
    )

    @model_validator(mode="after")
    def validate_mode(self) -> "ComposerOutput":
        if not self.full_text_answer.strip():
            raise ValueError("full_text_answer is required")
        if self.presentation_mode == ComposerPresentationMode.TEXT:
            if self.presentation_plan is not None or self.additional_plans:
                raise ValueError("TEXT mode cannot contain presentation_plan")
        elif self.presentation_mode == ComposerPresentationMode.UI:
            if self.presentation_plan is None:
                raise ValueError("UI mode requires presentation_plan")
        return self


class ValidationIssue(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="forbid")

    code: str
    path: str | None = None
    message: str


class PresentationValidationResult(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="forbid")

    valid: bool
    validated_plan: PresentationPlan | None = Field(
        default=None, alias="validatedPlan"
    )
    issues: list[ValidationIssue] = Field(default_factory=list)


class PresentationStatus(str, Enum):
    SUCCESS = "SUCCESS"
    NOT_REQUIRED = "NOT_REQUIRED"
    DISABLED = "DISABLED"
    BUDGET_EXHAUSTED = "BUDGET_EXHAUSTED"
    DEADLINE_EXCEEDED = "DEADLINE_EXCEEDED"
    MODEL_ERROR = "MODEL_ERROR"
    INVALID_OUTPUT = "INVALID_OUTPUT"
    INVALID_PLAN = "INVALID_PLAN"
    DATASET_NOT_FOUND = "DATASET_NOT_FOUND"
    SEMANTIC_INVALID = "SEMANTIC_INVALID"
    COMPILATION_ERROR = "COMPILATION_ERROR"
    CATALOG_INVALID = "CATALOG_INVALID"
    UNSUPPORTED_COMPONENT = "UNSUPPORTED_COMPONENT"


class PresentationResult(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="forbid")

    status: PresentationStatus
    messages: list[dict[str, Any]] = Field(default_factory=list)
    surface_ids: list[str] = Field(default_factory=list, alias="surfaceIds")
    component_types: list[str] = Field(default_factory=list, alias="componentTypes")
    simplified: bool = False
    issues: list[ValidationIssue] = Field(default_factory=list)


class PresentationResourceLimits(BaseModel):
    """Centralized structural and data resource bounds for presentation plans."""

    max_plan_nodes: int = 80
    max_plan_depth: int = 8
    max_surfaces: int = 8
    max_table_columns: int = 16
    max_table_rows: int = 100
    max_collection_items: int = 50
    max_text_length: int = 4000
    max_chart_points: int = 100
    max_actions: int = 12


DEFAULT_RESOURCE_LIMITS = PresentationResourceLimits()


__all__ = [
    "ActionReference",
    "ChartPresentationPlan",
    "ChartSeriesSpec",
    "CollectionPresentationPlan",
    "ComponentIntent",
    "ComposerOutput",
    "ComposerPresentationMode",
    "CustomPresentationPlan",
    "DEFAULT_RESOURCE_LIMITS",
    "DisplayValueMapping",
    "FieldProjection",
    "FormFieldIntent",
    "FormPresentationPlan",
    "FormatterSpec",
    "FormatterType",
    "PresentationPlan",
    "PresentationPlanBase",
    "PresentationResourceLimits",
    "PresentationResult",
    "PresentationStatus",
    "PresentationValidationResult",
    "SelectOptionSpec",
    "SummaryPresentationPlan",
    "TablePresentationPlan",
    "ValidationIssue",
]
