from __future__ import annotations

import json
import logging
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.core.config import BASE_DIR, settings
from app.services.inference.features import FEATURE_DIM
from app.services.inference.onnx_runtime import OnnxCpuRuntime
from app.services.inference.runtime_base import BaseInferenceRuntime, ModelMetadata

logger = logging.getLogger(__name__)


def _load_model_metadata(model_dir: Path) -> ModelMetadata:
    onnx_path = model_dir / "model.onnx"
    if not onnx_path.exists():
        raise FileNotFoundError(f"Missing model.onnx in {model_dir}")

    cfg = json.loads((model_dir / "config.json").read_text(encoding="utf-8"))
    if cfg["feat_dim"] != FEATURE_DIM:
        raise ValueError(
            f"Model in {model_dir.name} expects {cfg['feat_dim']} features, "
            f"server computes {FEATURE_DIM}"
        )

    return ModelMetadata(
        model_id=model_dir.name,
        arch=str(cfg["model"]),
        model_path=str(onnx_path.resolve()),
        classes={group: tuple(labels) for group, labels in cfg["classes"].items()},
        sides=tuple(cfg["sides"]),
        phases={group: tuple(labels) for group, labels in cfg.get("phases", {}).items()},
        feature_dim=int(cfg["feat_dim"]),
        delay_frames=int(cfg["delay"]),
        fps=int(cfg["fps"]),
        window_size=int(cfg["window"]),
    )


@dataclass
class RegisteredModel:
    """Isolated runtime + dedicated single-worker executor for one model."""

    metadata: ModelMetadata
    runtime: BaseInferenceRuntime | None
    executor: ThreadPoolExecutor
    load_error: str | None = None

    @property
    def ready(self) -> bool:
        return self.runtime is not None and self.runtime.is_ready and self.load_error is None

    @property
    def backend_name(self) -> str:
        return self.runtime.backend_name if self.runtime is not None else "unavailable"


class InferenceModelRegistry:
    """Discovers, preloads, warms up, and isolates all models inside labs/models."""

    def __init__(
        self,
        models_dir: str | Path | None = None,
        *,
        runtime_backend: str | None = None,
        warmup_iters: int | None = None,
    ) -> None:
        raw_dir = Path(models_dir or settings.INFERENCE_MODELS_DIR)
        self._models_dir = raw_dir if raw_dir.is_absolute() else (BASE_DIR / raw_dir)
        self._runtime_backend = (runtime_backend or settings.INFERENCE_RUNTIME_BACKEND).lower()
        self._warmup_iters = (
            settings.INFERENCE_WARMUP_ITERS if warmup_iters is None else max(0, warmup_iters)
        )
        self._models: dict[str, RegisteredModel] = {}
        self._initialized = False

    def _create_runtime(self, metadata: ModelMetadata) -> BaseInferenceRuntime:
        if self._runtime_backend == "onnx_cpu":
            return OnnxCpuRuntime(
                metadata,
                intra_op_num_threads=settings.INFERENCE_ORT_INTRA_THREADS_DEFAULT,
                inter_op_num_threads=1,
            )
        raise ValueError(
            f"Unsupported INFERENCE_RUNTIME_BACKEND='{self._runtime_backend}'. "
            "Supported in this phase: 'onnx_cpu'."
        )

    def initialize_all(self) -> None:
        if self._initialized:
            return
        if not self._models_dir.exists():
            logger.warning("[Inference] Models directory does not exist: %s", self._models_dir)
            self._initialized = True
            return

        model_dirs = sorted(
            p for p in self._models_dir.iterdir() if p.is_dir() and (p / "config.json").exists()
        )
        for model_dir in model_dirs:
            try:
                metadata = _load_model_metadata(model_dir)
            except Exception:
                logger.exception("[Inference] Failed to load metadata from %s", model_dir)
                continue

            executor = ThreadPoolExecutor(
                max_workers=1,
                thread_name_prefix=f"infer-{metadata.model_id}",
            )
            runtime: BaseInferenceRuntime | None = None
            load_error: str | None = None
            try:
                runtime = self._create_runtime(metadata)
                runtime.load()
                if self._warmup_iters > 0:
                    runtime.warmup(iters=self._warmup_iters)
            except Exception as exc:
                load_error = f"{type(exc).__name__}: {exc}"
                logger.exception("[Inference] Failed to initialize model %s", metadata.model_id)
                if runtime is not None:
                    runtime.close()
                    runtime = None

            self._models[metadata.model_id] = RegisteredModel(
                metadata=metadata,
                runtime=runtime,
                executor=executor,
                load_error=load_error,
            )

        self._initialized = True
        logger.info(
            "[Inference] Registry initialized %d model(s): %s",
            len(self._models),
            list(self._models.keys()),
        )

    def shutdown_all(self) -> None:
        for entry in self._models.values():
            if entry.runtime is not None:
                entry.runtime.close()
            entry.executor.shutdown(wait=False, cancel_futures=True)
        self._models.clear()
        self._initialized = False

    def get_model(self, model_id: str) -> RegisteredModel | None:
        return self._models.get(model_id)

    def list_model_ids(self) -> list[str]:
        return list(self._models.keys())

    def list_metadata(self) -> list[dict[str, Any]]:
        return [
            entry.metadata.to_public_dict(
                runtime_backend=entry.backend_name,
                ready=entry.ready,
                error=entry.load_error,
                max_in_flight_batches=settings.INFERENCE_MAX_IN_FLIGHT_BATCHES,
                recommended_batch_size=8,
            )
            for entry in self._models.values()
        ]


_registry = InferenceModelRegistry()


def get_inference_registry() -> InferenceModelRegistry:
    return _registry


def initialize_inference_registry() -> None:
    if settings.INFERENCE_PRELOAD_ENABLED:
        _registry.initialize_all()


def shutdown_inference_registry() -> None:
    _registry.shutdown_all()
