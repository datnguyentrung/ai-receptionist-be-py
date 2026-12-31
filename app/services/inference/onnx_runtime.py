from __future__ import annotations

import logging
import time

import numpy as np
import onnxruntime as ort

from app.services.inference.runtime_base import (
    BaseInferenceRuntime,
    InferenceOutput,
    ModelMetadata,
)

logger = logging.getLogger(__name__)


class OnnxCpuRuntime(BaseInferenceRuntime):
    """ONNX Runtime CPU execution backend with graph optimization and thread isolation."""

    def __init__(
        self,
        metadata: ModelMetadata,
        *,
        intra_op_num_threads: int = 1,
        inter_op_num_threads: int = 1,
    ) -> None:
        super().__init__(metadata)
        self._intra_threads = max(1, int(intra_op_num_threads))
        self._inter_threads = max(1, int(inter_op_num_threads))
        self._session: ort.InferenceSession | None = None
        self._input_name: str = ""

    @property
    def backend_name(self) -> str:
        return "onnx_cpu"

    def load(self) -> None:
        opts = ort.SessionOptions()
        opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        opts.intra_op_num_threads = self._intra_threads
        opts.inter_op_num_threads = self._inter_threads
        opts.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL

        self._session = ort.InferenceSession(
            self._metadata.model_path,
            sess_options=opts,
            providers=["CPUExecutionProvider"],
        )
        self._input_name = self._session.get_inputs()[0].name

        available = {out.name for out in self._session.get_outputs()}
        missing = [name for name in self._metadata.output_names if name not in available]
        if missing:
            raise RuntimeError(
                f"Model {self._metadata.model_id} missing expected ONNX outputs: {missing}"
            )

        self._ready = True
        logger.info(
            "[Inference] Loaded %s (%s) | threads=intra:%d,inter:%d",
            self._metadata.model_id,
            self.backend_name,
            self._intra_threads,
            self._inter_threads,
        )

    def warmup(self, iters: int = 10) -> None:
        if self._session is None:
            raise RuntimeError(f"Runtime for {self._metadata.model_id} is not loaded")
        dummy = np.zeros(
            (1, self._metadata.window_size, self._metadata.feature_dim), dtype=np.float32
        )
        for _ in range(max(1, iters)):
            self._session.run(None, {self._input_name: dummy})

    def predict(self, features: np.ndarray) -> InferenceOutput:
        if self._session is None or not self._ready:
            raise RuntimeError(f"Runtime for {self._metadata.model_id} is not ready")
        if features.ndim != 2 or features.shape[1] != self._metadata.feature_dim:
            raise ValueError(
                f"Model {self._metadata.model_id} expected (T, {self._metadata.feature_dim}), "
                f"got {tuple(features.shape)}"
            )

        inp = np.ascontiguousarray(features[None], dtype=np.float32)
        names = list(self._metadata.output_names)
        t0 = time.perf_counter()
        raw_outputs = self._session.run(names, {self._input_name: inp})
        infer_ms = (time.perf_counter() - t0) * 1000.0

        return InferenceOutput(
            outputs={name: arr[0] for name, arr in zip(names, raw_outputs)},
            inference_ms=infer_ms,
        )

    def close(self) -> None:
        self._session = None
        self._ready = False
