"""Semantic capabilities layered over the canonical 66-component catalog."""

from __future__ import annotations

from app.generative_ui.catalog import load_catalog
from app.generative_ui.contracts import PresentationCapability

CAPABILITY_COMPONENTS: dict[PresentationCapability, tuple[str, ...]] = {
    "COMPARISON": ("comparison_table", "data_table", "card_grid", "stack"),
    "COLLECTION": ("card_list", "card_grid", "data_table", "carousel"),
    "DETAIL": ("key_value_list", "info_card", "section", "tabs"),
    "SELECTION": ("selectable_card_group", "radio_group", "dropdown", "quick_replies",
                  "checkbox_group", "multi_select", "segmented_control"),
    "FORM": ("form", "form_field", "text_input", "multi_step_form", "textarea",
             "number_input", "phone_input", "email_input", "date_picker", "time_picker",
             "action_button", "button_group", "cta_card", "confirmation", "feedback"),
    "VISUALIZATION": (
        "bar_chart",
        "line_chart",
        "area_chart",
        "pie_chart",
        "stat_card",
    ),
    "TIMELINE": ("timeline", "schedule_list", "calendar", "stepper"),
    "CUSTOM": ("section", "stack", "grid", "markdown"),
}


def candidates(capability: PresentationCapability) -> tuple[str, ...]:
    available = load_catalog().document["components"]
    return tuple(
        name for name in CAPABILITY_COMPONENTS[capability] if name in available
    )


def ensure_component_types(component_types: list[str]) -> None:
    available = load_catalog().document["components"]
    missing = [name for name in component_types if name not in available]
    if missing:
        raise ValueError(f"Unsupported catalog components: {', '.join(missing)}")


__all__ = ["CAPABILITY_COMPONENTS", "candidates", "ensure_component_types"]
