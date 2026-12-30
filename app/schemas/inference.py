from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class HeadSmoothingConfigSchema(BaseModel):
    model_config = ConfigDict(extra="ignore")

    ema_enabled: bool = True
    ema_alpha: float = Field(default=0.6, ge=0.01, le=1.0)
    threshold_enabled: bool = True
    low_conf_threshold: float = Field(default=0.45, ge=0.0, le=1.0)
    debounce_enabled: bool = True
    debounce_steps: int = Field(default=2, ge=1, le=16)
    hysteresis_enabled: bool = True
    hysteresis_margin: float = Field(default=0.10, ge=0.0, le=1.0)
    max_low_conf_hold: int = Field(default=3, ge=1, le=32)


class SmoothingConfigSchema(BaseModel):
    model_config = ConfigDict(extra="ignore")

    default: HeadSmoothingConfigSchema = Field(default_factory=HeadSmoothingConfigSchema)
    heads: dict[str, HeadSmoothingConfigSchema] = Field(default_factory=dict)


class SessionInitPayload(BaseModel):
    model_config = ConfigDict(extra="ignore")

    video_id: str = "uploaded_video"
    video_fps: float = Field(default=30.0, gt=0.0)
    sampling_fps: float = Field(default=30.0, gt=0.0)
    total_estimated_frames: int = Field(default=0, ge=0)
    stride: Literal[4, 8] = 4
    include_raw_probs: bool = True
    smoothing_config: SmoothingConfigSchema = Field(default_factory=SmoothingConfigSchema)


class LandmarkFrameItem(BaseModel):
    model_config = ConfigDict(extra="ignore")

    frame_index: int = Field(ge=0)
    source_frame_index: int = Field(default=0, ge=0)
    timestamp_ms: float = Field(ge=0.0)
    pose_detected: bool = True
    # 33 x 4 [world_x, world_y, world_z, visibility] or None if pose not detected
    world_landmarks: list[list[float | None]] | None = None


class LandmarkBatchPayload(BaseModel):
    model_config = ConfigDict(extra="ignore")

    batch_id: int = Field(ge=0)
    frames: list[LandmarkFrameItem] = Field(default_factory=list, max_length=64)


class StreamEosPayload(BaseModel):
    model_config = ConfigDict(extra="ignore")

    total_frames_sent: int = Field(default=0, ge=0)


class WsEnvelope(BaseModel):
    model_config = ConfigDict(extra="ignore")

    type: str
    session_id: str
    model_id: str | None = None
    seq: int = 0
    sent_at_ms: float | None = None
    payload: dict[str, Any] = Field(default_factory=dict)


class ModelsListResponse(BaseModel):
    runtime_backend: str
    models: list[dict[str, Any]]
