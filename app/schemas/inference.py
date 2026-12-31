from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class SessionInitPayload(BaseModel):
    model_config = ConfigDict(extra="ignore")

    video_id: str = "uploaded_video"
    video_fps: float = Field(default=30.0, gt=0.0)
    sampling_fps: float = Field(default=30.0, gt=0.0)
    total_estimated_frames: int = Field(default=0, ge=0)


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
