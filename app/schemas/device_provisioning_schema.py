"""Request schemas for device provisioning APIs."""

from __future__ import annotations

from pydantic import BaseModel, Field


class Esp32ClaimRequest(BaseModel):
    code: str = Field(min_length=8, max_length=256)
    hardwareId: str = Field(min_length=4, max_length=128)
    firmwareVersion: str | None = Field(default=None, max_length=100)
    hardwareVersion: str | None = Field(default=None, max_length=100)


class FogClaimRequest(BaseModel):
    code: str = Field(min_length=8, max_length=256)


class Esp32PairingStartRequest(BaseModel):
    hardwareId: str = Field(min_length=4, max_length=128)
    firmwareVersion: str | None = Field(default=None, max_length=100)
    hardwareVersion: str | None = Field(default=None, max_length=100)


class Esp32PairingApprovalRequest(BaseModel):
    code: str = Field(min_length=8, max_length=256)
