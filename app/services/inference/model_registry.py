from __future__ import annotations

import json
import logging
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np

from app.core.config import BASE_DIR, settings
from app.services.inference.onnx_runtime import OnnxCpuRuntime
from app.services.inference.runtime_base import (
    BaseInferenceRuntime,
    ModelHeadSpec,
    ModelMetadata,
    NormStats,
)

logger = logging.getLogger(__name__)


def _build_display_name(model_id: str, arch: str) -> str:
    arch_labels = {
        "lstm": "LSTM",
        "transformer": "Transformer",
        "stgcn": "STGCN",
        "hybrid": "STGCN+Transformer",
    }
    pretty_arch = arch_labels.get(arch.lower(), arch.upper())
    return f"{model_id} ({pretty_arch})"


def _load_model_metadata(model_dir: Path) -> ModelMetadata:
    onnx_path = model_dir / "model.onnx"
    meta_path = model_dir / "onnx_metadata.json"
    cfg_path = model_dir / "config.json"
    bench_path = model_dir / "benchmark.json"

    if not onnx_path.exists():
        raise FileNotFoundError(f"Missing model.onnx in {model_dir}")
    if not meta_path.exists():
        raise FileNotFoundError(f"Missing onnx_metadata.json in {model_dir}")

    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    exp_cfg: dict[str, Any] = {}
    if cfg_path.exists():
        exp_cfg = (json.loads(cfg_path.read_text(encoding="utf-8"))).get("config") or {}
    bench: dict[str, Any] = {}
    if bench_path.exists():
        bench = json.loads(bench_path.read_text(encoding="utf-8"))

    model_id = str(meta["experiment_id"])
    arch = str(meta["arch"])
    raw_shape = meta["input_shape"]
    if len(raw_shape) != 4:
        raise ValueError(f"Model {model_id} expected 4D input_shape, got {raw_shape}")
    input_shape = (int(raw_shape[0]), int(raw_shape[1]), int(raw_shape[2]), int(raw_shape[3]))

    outputs = tuple(str(o) for o in meta["outputs"])
    label_registry = meta["label_registry"]
    tasks = label_registry["tasks"]

    heads: dict[str, ModelHeadSpec] = {}
    for head_name, task_info in tasks.items():
        output_name = f"{head_name}_logits"
        if output_name not in outputs:
            raise ValueError(f"Model {model_id} head '{head_name}' missing output '{output_name}'")
        id_to_label = {int(k): str(v) for k, v in task_info["id_to_label"].items()}
        label_to_id = {str(k): int(v) for k, v in task_info["label_to_id"].items()}
        classes = tuple(str(c) for c in task_info["classes"])
        heads[head_name] = ModelHeadSpec(
            name=head_name,
            output_name=output_name,
            num_classes=int(task_info["num_classes"]),
            classes=classes,
            id_to_label=id_to_label,
            label_to_id=label_to_id,
            none_id=int(task_info.get("none_id", 0)),
        )

    ns = meta["norm_stats"]
    norm_stats = NormStats(
        mean=np.asarray(ns["mean"], dtype=np.float32),
        std=np.asarray(ns["std"], dtype=np.float32),
        feature_names=tuple(str(f) for f in ns["feature_names"]),
    )

    streaming_strides = exp_cfg.get("streaming_strides") or [settings.INFERENCE_DEFAULT_STRIDE]
    default_stride = int(
        settings.INFERENCE_DEFAULT_STRIDE
        if settings.INFERENCE_DEFAULT_STRIDE in streaming_strides
        else streaming_strides[0]
    )

    return ModelMetadata(
        model_id=model_id,
        display_name=_build_display_name(model_id, arch),
        arch=arch,
        version=str(meta.get("version", "")),
        model_path=str(onnx_path.resolve()),
        input_shape=input_shape,
        window_size=input_shape[2],
        num_landmarks=input_shape[3],
        channels=tuple(int(c) for c in meta["channels"]),
        feature_names=tuple(str(f) for f in meta["feature_names"]),
        outputs=outputs,
        heads=heads,
        norm_stats=norm_stats,
        ignore_index=int(label_registry.get("ignore_index", -100)),
        dataset_fp=str(meta.get("dataset_fp", "")),
        split_fp=str(meta.get("split_fp", "")),
        coord_mode=str(exp_cfg.get("coord_mode", "world")),
        max_interp_gap=int(exp_cfg.get("max_interp_gap", 6)),
        low_vis_thr=float(exp_cfg.get("low_vis_thr", 0.2)),
        apply_smoothing=bool(exp_cfg.get("apply_smoothing", True)),
        low_conf_threshold=float(exp_cfg.get("low_conf_threshold", 0.45)),
        default_stride=default_stride,
        benchmark=bench,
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
            intra = (
                settings.INFERENCE_ORT_INTRA_THREADS_HYBRID
                if metadata.arch.lower() == "hybrid"
                else settings.INFERENCE_ORT_INTRA_THREADS_DEFAULT
            )
            return OnnxCpuRuntime(
                metadata,
                intra_op_num_threads=intra,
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
            p for p in self._models_dir.iterdir() if p.is_dir() and (p / "onnx_metadata.json").exists()
        )
        for model_dir in model_dirs:
            try:
                metadata = _load_model_metadata(model_dir)
            except Exception as exc:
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
