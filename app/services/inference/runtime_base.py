from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any

import numpy as np


@dataclass(frozen=True)
class ModelMetadata:
    """Đọc từ `config.json` mà notebook train xuất kèm model."""

    model_id: str
    arch: str
    model_path: str
    classes: dict[str, tuple[str, ...]]  # theo nhóm: stance, arm, kick
    sides: tuple[str, ...]
    feature_dim: int
    delay_frames: int  # đầu ra tại frame t là kết quả cho frame t - delay_frames
    fps: int
    window_size: int  # số frame lịch sử giữ lại cho mỗi lần chạy
    # theo nhóm, rỗng với model không có head phase
    phases: dict[str, tuple[str, ...]] = field(default_factory=dict)

    @property
    def output_names(self) -> tuple[str, ...]:
        heads = [f"{group}{suffix}" for suffix in ("", "_side", "_bnd") for group in self.classes]
        return (*heads, *(f"{group}_phase" for group in self.phases))

    def to_public_dict(
        self,
        *,
        runtime_backend: str,
        ready: bool,
        error: str | None = None,
        max_in_flight_batches: int = 4,
        recommended_batch_size: int = 8,
    ) -> dict[str, Any]:
        return {
            "model_id": self.model_id,
            "display_name": f"{self.model_id} ({self.arch.upper()})",
            "arch": self.arch,
            "runtime_backend": runtime_backend,
            "ready": ready,
            "error": error,
            "fps": self.fps,
            "delay_frames": self.delay_frames,
            "window_size": self.window_size,
            "feature_dim": self.feature_dim,
            "classes": {group: list(labels) for group, labels in self.classes.items()},
            "sides": list(self.sides),
            "phases": {group: list(labels) for group, labels in self.phases.items()},
            "max_in_flight_batches": max_in_flight_batches,
            "recommended_batch_size": recommended_batch_size,
        }


@dataclass(frozen=True)
class InferenceOutput:
    """Đầu ra thô theo tên, mỗi mảng có dạng (T, số lớp)."""

    outputs: dict[str, np.ndarray]
    inference_ms: float


class BaseInferenceRuntime(ABC):
    """Dual-backend runtime contract (ONNX CPU default; extensible to ONNX CUDA / PyTorch)."""

    def __init__(self, metadata: ModelMetadata) -> None:
        self._metadata = metadata
        self._ready = False

    @property
    def metadata(self) -> ModelMetadata:
        return self._metadata

    @property
    def is_ready(self) -> bool:
        return self._ready

    @property
    @abstractmethod
    def backend_name(self) -> str:
        """Human-readable runtime backend identifier (e.g. 'onnx_cpu')."""

    @abstractmethod
    def load(self) -> None:
        """Load model weights/session into memory."""

    @abstractmethod
    def warmup(self, iters: int = 10) -> None:
        """Run dummy forward passes to stabilize lazy allocations and caches."""

    @abstractmethod
    def predict(self, features: np.ndarray) -> InferenceOutput:
        """Run causal inference over a (T, feature_dim) sequence."""

    @abstractmethod
    def close(self) -> None:
        """Release runtime resources cleanly."""
