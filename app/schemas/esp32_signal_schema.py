"""Request schemas for ESP32 presence signal API."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, field_validator

SignalLevel = Literal["LOW", "HIGH"]


class Esp32PresenceRequest(BaseModel):
    signal: SignalLevel

    @field_validator("signal", mode="before")
    @classmethod
    def normalize_signal(cls, value: object) -> str:
        if isinstance(value, bool):
            return "HIGH" if value else "LOW"
        if isinstance(value, (int, float)):
            return "HIGH" if value != 0 else "LOW"
        if isinstance(value, str):
            normalized = value.strip().upper()
            if normalized in {"1", "TRUE", "HIGH"}:
                return "HIGH"
            if normalized in {"0", "FALSE", "LOW"}:
                return "LOW"
        raise ValueError("signal must be LOW or HIGH")
