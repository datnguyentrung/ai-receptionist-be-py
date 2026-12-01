"""Domain-agnostic, locale-aware value formatters for deterministic A2UI compilation."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any, Protocol
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from app.generative_ui.presentation.models import (
    DisplayValueMapping,
    FormatterSpec,
    FormatterType,
)

_CURRENCY_SYMBOLS: dict[str, str] = {
    "VND": "₫",
    "USD": "$",
    "EUR": "€",
    "JPY": "¥",
    "KRW": "₩",
}


def _to_decimal(value: Any) -> Decimal | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, Decimal):
        return value
    if isinstance(value, (int, float, str)):
        try:
            d = Decimal(str(value).strip())
            if d.is_finite():
                return d
        except (InvalidOperation, ValueError):
            return None
    return None


def _format_grouped_decimal(
    value: Decimal,
    *,
    decimal_places: int,
    locale: str,
) -> str:
    quant = Decimal("1") if decimal_places <= 0 else Decimal(f"1e-{decimal_places}")
    rounded = value.quantize(quant, rounding=ROUND_HALF_UP)
    formatted = f"{rounded:,.{max(0, decimal_places)}f}"
    if locale.lower().startswith("vi"):
        # Convert US 1,200,000.50 -> Vietnamese 1.200.000,50
        return formatted.replace(",", "_").replace(".", ",").replace("_", ".")
    return formatted


def format_number(
    value: Any,
    *,
    decimal_places: int = 0,
    locale: str = "vi-VN",
    prefix: str | None = None,
    suffix: str | None = None,
) -> str:
    dec = _to_decimal(value)
    if dec is None:
        return str(value)
    core = _format_grouped_decimal(dec, decimal_places=decimal_places, locale=locale)
    return f"{prefix or ''}{core}{suffix or ''}"


def format_currency(
    value: Any,
    *,
    currency: str = "VND",
    decimal_places: int | None = None,
    locale: str = "vi-VN",
    prefix: str | None = None,
    suffix: str | None = None,
) -> str:
    dec = _to_decimal(value)
    if dec is None:
        return str(value)
    code = (currency or "VND").strip().upper()
    places = 0 if decimal_places is None and code in {"VND", "JPY", "KRW"} else (
        2 if decimal_places is None else decimal_places
    )
    core = _format_grouped_decimal(dec, decimal_places=places, locale=locale)
    symbol = _CURRENCY_SYMBOLS.get(code, code)
    if code == "VND":
        text = f"{core} {symbol}"
    elif code == "USD":
        text = f"{symbol}{core}"
    else:
        text = f"{core} {symbol}"
    return f"{prefix or ''}{text}{suffix or ''}"


def format_percentage(
    value: Any,
    *,
    decimal_places: int = 1,
    locale: str = "vi-VN",
    scale: str = "points",
    prefix: str | None = None,
    suffix: str | None = None,
) -> str:
    dec = _to_decimal(value)
    if dec is None:
        return str(value)
    if scale == "ratio":
        dec = dec * Decimal("100")
    core = _format_grouped_decimal(dec, decimal_places=decimal_places, locale=locale)
    return f"{prefix or ''}{core}%{suffix or ''}"


def _parse_temporal(value: Any) -> datetime | date | None:
    if isinstance(value, datetime):
        return value
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        raw = value.strip()
        if not raw:
            return None
        normalized = raw[:-1] + "+00:00" if raw.endswith("Z") else raw
        try:
            return datetime.fromisoformat(normalized)
        except ValueError:
            try:
                return date.fromisoformat(raw[:10])
            except ValueError:
                return None
    return None


def format_date(
    value: Any,
    *,
    date_format: str | None = None,
    locale: str = "vi-VN",
) -> str:
    parsed = _parse_temporal(value)
    if parsed is None:
        return str(value)
    fmt = date_format or ("%d/%m/%Y" if locale.lower().startswith("vi") else "%Y-%m-%d")
    return parsed.strftime(fmt)


def format_datetime(
    value: Any,
    *,
    date_format: str | None = None,
    timezone: str | None = None,
    locale: str = "vi-VN",
) -> str:
    parsed = _parse_temporal(value)
    if parsed is None:
        return str(value)
    if isinstance(parsed, datetime) and timezone:
        try:
            tz = ZoneInfo(timezone)
            if parsed.tzinfo is not None:
                parsed = parsed.astimezone(tz)
        except ZoneInfoNotFoundError:
            pass
    fmt = date_format or (
        "%d/%m/%Y %H:%M" if locale.lower().startswith("vi") else "%Y-%m-%d %H:%M"
    )
    return parsed.strftime(fmt)


def format_duration(
    value: Any,
    *,
    suffix: str | None = None,
    prefix: str | None = None,
    locale: str = "vi-VN",
) -> str:
    dec = _to_decimal(value)
    if dec is None:
        return f"{prefix or ''}{value}{suffix or ''}"
    core = _format_grouped_decimal(dec, decimal_places=0, locale=locale)
    return f"{prefix or ''}{core}{suffix or ''}"


def format_boolean(
    value: Any,
    *,
    true_label: str | None = None,
    false_label: str | None = None,
    locale: str = "vi-VN",
) -> str:
    if isinstance(value, bool):
        if value:
            return true_label or ("Có" if locale.lower().startswith("vi") else "Yes")
        return false_label or ("Không" if locale.lower().startswith("vi") else "No")
    return str(value)


class ValueFormatter(Protocol):
    def format(self, value: Any, spec: FormatterSpec, locale: str) -> str: ...


class _CurrencyFormatter:
    def format(self, value: Any, spec: FormatterSpec, locale: str) -> str:
        return format_currency(
            value,
            currency=spec.currency or "VND",
            decimal_places=spec.decimal_places,
            locale=locale,
            prefix=spec.prefix,
            suffix=spec.suffix,
        )


class _IntegerFormatter:
    def format(self, value: Any, spec: FormatterSpec, locale: str) -> str:
        return format_number(
            value,
            decimal_places=0,
            locale=locale,
            prefix=spec.prefix,
            suffix=spec.suffix,
        )


class _DecimalFormatter:
    def format(self, value: Any, spec: FormatterSpec, locale: str) -> str:
        return format_number(
            value,
            decimal_places=2 if spec.decimal_places is None else spec.decimal_places,
            locale=locale,
            prefix=spec.prefix,
            suffix=spec.suffix,
        )


class _PercentageFormatter:
    def format(self, value: Any, spec: FormatterSpec, locale: str) -> str:
        return format_percentage(
            value,
            decimal_places=1 if spec.decimal_places is None else spec.decimal_places,
            locale=locale,
            scale=spec.percentage_scale,
            prefix=spec.prefix,
            suffix=spec.suffix,
        )


class _DateFormatter:
    def format(self, value: Any, spec: FormatterSpec, locale: str) -> str:
        return format_date(value, date_format=spec.date_format, locale=locale)


class _DatetimeFormatter:
    def format(self, value: Any, spec: FormatterSpec, locale: str) -> str:
        return format_datetime(
            value,
            date_format=spec.date_format,
            timezone=spec.timezone,
            locale=locale,
        )


class _DurationFormatter:
    def format(self, value: Any, spec: FormatterSpec, locale: str) -> str:
        return format_duration(
            value, suffix=spec.suffix, prefix=spec.prefix, locale=locale
        )


class _BooleanFormatter:
    def format(self, value: Any, spec: FormatterSpec, locale: str) -> str:
        return format_boolean(
            value,
            true_label=spec.true_label,
            false_label=spec.false_label,
            locale=locale,
        )


class _TextFormatter:
    def format(self, value: Any, spec: FormatterSpec, locale: str) -> str:
        del locale
        return f"{spec.prefix or ''}{value}{spec.suffix or ''}"


class FormatterRegistry:
    """Registry of domain-agnostic formatters keyed by FormatterType."""

    def __init__(self) -> None:
        self._formatters: dict[FormatterType, ValueFormatter] = {
            FormatterType.TEXT: _TextFormatter(),
            FormatterType.INTEGER: _IntegerFormatter(),
            FormatterType.DECIMAL: _DecimalFormatter(),
            FormatterType.CURRENCY: _CurrencyFormatter(),
            FormatterType.PERCENTAGE: _PercentageFormatter(),
            FormatterType.DATE: _DateFormatter(),
            FormatterType.DATETIME: _DatetimeFormatter(),
            FormatterType.DURATION: _DurationFormatter(),
            FormatterType.BOOLEAN: _BooleanFormatter(),
        }

    def format(self, value: Any, spec: FormatterSpec, locale: str = "vi-VN") -> str:
        formatter = self._formatters.get(spec.type)
        if formatter is None:
            return str(value)
        return formatter.format(value, spec, locale)


formatter_registry = FormatterRegistry()


def resolve_display_mapping(
    raw_value: Any,
    mappings: list[DisplayValueMapping],
) -> str | None:
    """Match a raw business value against LLM-supplied semantic display mappings."""
    if not mappings or raw_value is None:
        return None
    for item in mappings:
        src = item.source_value
        if type(src) is bool or type(raw_value) is bool:
            if type(src) is bool and type(raw_value) is bool and src == raw_value:
                return item.display_label
            continue
        if isinstance(src, (int, float)) and isinstance(raw_value, (int, float)):
            if float(src) == float(raw_value):
                return item.display_label
            continue
        if str(src) == str(raw_value):
            return item.display_label
    return None


def safe_display_value(raw_value: Any, *, locale: str = "vi-VN") -> str:
    """Format a scalar safely without losing 0/False or leaking raw objects."""
    if raw_value is None:
        return "—"
    if isinstance(raw_value, bool):
        return format_boolean(raw_value, locale=locale)
    if isinstance(raw_value, (int, float, Decimal)):
        return str(raw_value)
    return str(raw_value)


def project_value(
    raw_value: Any,
    *,
    mapping: list[DisplayValueMapping] | None = None,
    formatter: FormatterSpec | None = None,
    locale: str = "vi-VN",
) -> str | int | float | bool:
    """Apply semantic display mapping first, then generic formatter, preserving primitives."""
    if raw_value is None:
        return "—"
    mapped = resolve_display_mapping(raw_value, mapping or [])
    if mapped is not None:
        return mapped
    if formatter is not None:
        return formatter_registry.format(raw_value, formatter, locale)
    if isinstance(raw_value, (bool, int, float)):
        return raw_value
    return safe_display_value(raw_value, locale=locale)


__all__ = [
    "FormatterRegistry",
    "format_boolean",
    "format_currency",
    "format_date",
    "format_datetime",
    "format_duration",
    "format_number",
    "format_percentage",
    "formatter_registry",
    "project_value",
    "resolve_display_mapping",
    "safe_display_value",
]
