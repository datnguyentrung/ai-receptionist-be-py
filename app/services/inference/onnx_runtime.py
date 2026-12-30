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
        self._output_names: list[str] = []
        self._output_name_to_head: dict[str, str] = {}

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

        inputs = self._session.get_inputs()
        if not inputs:
            raise RuntimeError(f"Model {self._metadata.model_id} has no ONNX inputs")
        self._input_name = inputs[0].name

        session_outputs = [out.name for out in self._session.get_outputs()]
        self._output_names = session_outputs
        self._output_name_to_head = {
            spec.output_name: head_name for head_name, spec in self._metadata.heads.items()
        }
        missing = [
            spec.output_name
            for spec in self._metadata.heads.values()
            if spec.output_name not in session_outputs
        ]
        if missing:
            raise RuntimeError(
                f"Model {self._metadata.model_id} missing expected ONNX outputs: {missing}"
            )

        self._ready = True
        logger.info(
            "[Inference] Loaded %s (%s) | input=%s shape=%s | threads=intra:%d,inter:%d",
            self._metadata.model_id,
            self.backend_name,
            self._input_name,
            list(self._metadata.input_shape),
            self._intra_threads,
            self._inter_threads,
        )

    def warmup(self, iters: int = 10) -> None:
        if self._session is None:
            raise RuntimeError(f"Runtime for {self._metadata.model_id} is not loaded")
        dummy = np.zeros(self._metadata.input_shape, dtype=np.float32)
        for _ in range(max(1, iters)):
            self._session.run(self._output_names, {self._input_name: dummy})

    def predict(self, tensor: np.ndarray) -> InferenceOutput:
        if self._session is None or not self._ready:
            raise RuntimeError(f"Runtime for {self._metadata.model_id} is not ready")

        if tuple(tensor.shape) != self._metadata.input_shape:
            raise ValueError(
                f"Model {self._metadata.model_id} expected input shape "
                f"{self._metadata.input_shape}, got {tuple(tensor.shape)}"
            )

        inp = np.ascontiguousarray(tensor, dtype=np.float32)
        t0 = time.perf_counter()
        raw_outputs = self._session.run(self._output_names, {self._input_name: inp})
        infer_ms = (time.perf_counter() - t0) * 1000.0

        logits_by_head: dict[str, np.ndarray] = {}
        for out_name, arr in zip(self._output_names, raw_outputs):
            head_name = self._output_name_to_head.get(out_name)
            if head_name is not None:
                logits_by_head[head_name] = np.asarray(arr[0], dtype=np.float32)

        return InferenceOutput(logits_by_head=logits_by_head, inference_ms=infer_ms)

    def close(self) -> None:
        self._session = None
        self._ready = False
