from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any

import numpy as np


@dataclass(frozen=True)
class ModelHeadSpec:
    """Metadata for a single classification head loaded from onnx_metadata.json."""

    name: str
    output_name: str
    num_classes: int
    classes: tuple[str, ...]
    id_to_label: dict[int, str]
    label_to_id: dict[str, int]
    none_id: int = 0


@dataclass(frozen=True)
class NormStats:
    """Feature normalization statistics exported alongside the model."""

    mean: np.ndarray  # shape (num_all_features,)
    std: np.ndarray  # shape (num_all_features,)
    feature_names: tuple[str, ...]


@dataclass(frozen=True)
class ModelMetadata:
    """Immutable metadata loaded strictly from model config & onnx_metadata.json."""

    model_id: str
    display_name: str
    arch: str
    version: str
    model_path: str
    input_shape: tuple[int, int, int, int]  # (N, C, T, V)
    window_size: int  # T
    num_landmarks: int  # V
    channels: tuple[int, ...]
    feature_names: tuple[str, ...]
    outputs: tuple[str, ...]
    heads: dict[str, ModelHeadSpec]
    norm_stats: NormStats
    ignore_index: int = -100
    dataset_fp: str = ""
    split_fp: str = ""
    coord_mode: str = "world"
    max_interp_gap: int = 6
    low_vis_thr: float = 0.2
    apply_smoothing: bool = True
    low_conf_threshold: float = 0.45
    default_stride: int = 4
    benchmark: dict[str, Any] = field(default_factory=dict)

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
            "display_name": self.display_name,
            "arch": self.arch,
            "version": self.version,
            "runtime_backend": runtime_backend,
            "ready": ready,
            "error": error,
            "input_shape": list(self.input_shape),
            "window_size": self.window_size,
            "num_landmarks": self.num_landmarks,
            "channels": list(self.channels),
            "feature_names": list(self.feature_names),
            "outputs": list(self.outputs),
            "coord_mode": self.coord_mode,
            "default_stride": self.default_stride,
            "low_conf_threshold": self.low_conf_threshold,
            "max_in_flight_batches": max_in_flight_batches,
            "recommended_batch_size": recommended_batch_size,
            "heads": {
                head_name: {
                    "name": spec.name,
                    "output_name": spec.output_name,
                    "num_classes": spec.num_classes,
                    "classes": list(spec.classes),
                    "none_id": spec.none_id,
                }
                for head_name, spec in self.heads.items()
            },
            "benchmark": {
                "params": self.benchmark.get("params"),
                "model_size_mb": self.benchmark.get("model_size_mb"),
                "flops_m": self.benchmark.get("flops_m"),
                "onnx_cpu_p50_ms": (self.benchmark.get("onnx_cpu") or {}).get("median_ms"),
                "onnx_cpu_p95_ms": (self.benchmark.get("onnx_cpu") or {}).get("p95_ms"),
                "onnx_cpu_throughput_seq_s": (self.benchmark.get("onnx_cpu") or {}).get(
                    "throughput_seq_s"
                ),
            },
        }


@dataclass(frozen=True)
class InferenceOutput:
    """Raw model logits keyed by head name (e.g. 'arm', 'stance', 'kick')."""

    logits_by_head: dict[str, np.ndarray]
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
    def predict(self, tensor: np.ndarray) -> InferenceOutput:
        """Run synchronous single-window inference returning per-head logits and latency."""

    @abstractmethod
    def close(self) -> None:
        """Release runtime resources cleanly."""
