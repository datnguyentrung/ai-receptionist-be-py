from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

import numpy as np
from fastapi import WebSocket

from app.core.config import settings
from app.schemas.inference import (
    LandmarkBatchPayload,
    SessionInitPayload,
    SmoothingConfigSchema,
    StreamEosPayload,
)
from app.services.inference.model_registry import RegisteredModel
from app.services.inference.preprocessing import preprocess_window_for_model
from app.services.inference.ring_buffer import LandmarkRingBuffer
from app.services.inference.temporal_smoother import (
    HeadSmoothingConfig,
    SmoothingConfig,
    TemporalPredictionSmoother,
)

logger = logging.getLogger(__name__)


def _to_smoothing_config(schema: SmoothingConfigSchema) -> SmoothingConfig:
    default_cfg = HeadSmoothingConfig(**schema.default.model_dump())
    heads_cfg = {
        name: HeadSmoothingConfig(**cfg.model_dump()) for name, cfg in schema.heads.items()
    }
    return SmoothingConfig(heads=heads_cfg, default=default_cfg)


def _now_ms() -> float:
    return time.time() * 1000.0


class ModelInferenceSession:
    """Isolated per-connection state machine for a single model WebSocket endpoint.

    Never shares mutable ring buffer, smoother state, or queue across connections or models.
    """

    def __init__(self, websocket: WebSocket, registered: RegisteredModel) -> None:
        self._ws = websocket
        self._registered = registered
        self._meta = registered.metadata
        self._session_id = ""
        self._seq_out = 0
        self._stride = self._meta.default_stride if self._meta.default_stride in (4, 8) else 4
        self._include_raw_probs = True
        self._total_estimated_frames = 0
        self._max_in_flight = max(1, settings.INFERENCE_MAX_IN_FLIGHT_BATCHES)

        self._ring = LandmarkRingBuffer(
            capacity=self._meta.window_size,
            num_landmarks=self._meta.num_landmarks,
        )
        self._smoother = TemporalPredictionSmoother(self._meta.heads)

        self._queue_depth = 0
        self._received_frames = 0
        self._processed_frames = 0
        self._windows_emitted = 0
        self._last_inferred_total = 0
        self._started_at = time.perf_counter()
        self._infer_latencies_ms: list[float] = []
        self._server_latencies_ms: list[float] = []
        self._cancelled = False
        self._initialized = False
        self._send_lock = asyncio.Lock()

    def _reset_state(self) -> None:
        self._ring.reset()
        self._smoother.reset()
        self._queue_depth = 0
        self._received_frames = 0
        self._processed_frames = 0
        self._windows_emitted = 0
        self._last_inferred_total = 0
        self._started_at = time.perf_counter()
        self._infer_latencies_ms.clear()
        self._server_latencies_ms.clear()
        self._cancelled = False

    async def _send(self, msg_type: str, payload: dict[str, Any]) -> None:
        self._seq_out += 1
        envelope = {
            "type": msg_type,
            "session_id": self._session_id,
            "model_id": self._meta.model_id,
            "seq": self._seq_out,
            "sent_at_ms": round(_now_ms(), 3),
            "payload": payload,
        }
        async with self._send_lock:
            await self._ws.send_json(envelope)

    async def _send_error(
        self,
        code: str,
        message: str,
        *,
        recoverable: bool = True,
        frame_index: int | None = None,
    ) -> None:
        payload: dict[str, Any] = {
            "code": code,
            "message": message,
            "recoverable": recoverable,
        }
        if frame_index is not None:
            payload["frame_index"] = frame_index
        await self._send("error", payload)

    def _summary_metrics(self) -> dict[str, Any]:
        elapsed_s = max(time.perf_counter() - self._started_at, 1e-6)
        infer = np.asarray(self._infer_latencies_ms, dtype=np.float64)
        server = np.asarray(self._server_latencies_ms, dtype=np.float64)
        return {
            "received_frames": self._received_frames,
            "processed_frames": self._processed_frames,
            "total_windows": self._windows_emitted,
            "avg_infer_ms": round(float(infer.mean()), 3) if len(infer) else 0.0,
            "p50_infer_ms": round(float(np.percentile(infer, 50)), 3) if len(infer) else 0.0,
            "p95_infer_ms": round(float(np.percentile(infer, 95)), 3) if len(infer) else 0.0,
            "p99_infer_ms": round(float(np.percentile(infer, 99)), 3) if len(infer) else 0.0,
            "avg_server_total_ms": round(float(server.mean()), 3) if len(server) else 0.0,
            "avg_throughput_fps": round(self._processed_frames / elapsed_s, 2),
        }

    async def handle_init(self, session_id: str, raw_payload: dict[str, Any]) -> None:
        self._session_id = session_id
        if not self._registered.ready or self._registered.runtime is None:
            await self._send_error(
                "MODEL_NOT_READY",
                self._registered.load_error or f"Model {self._meta.model_id} is not ready",
                recoverable=False,
            )
            return

        init = SessionInitPayload.model_validate(raw_payload)
        self._stride = init.stride
        self._include_raw_probs = init.include_raw_probs
        self._total_estimated_frames = init.total_estimated_frames
        self._smoother.update_config(_to_smoothing_config(init.smoothing_config))
        self._reset_state()
        self._initialized = True

        metadata_payload = self._meta.to_public_dict(
            runtime_backend=self._registered.backend_name,
            ready=self._registered.ready,
            error=self._registered.load_error,
            max_in_flight_batches=self._max_in_flight,
            recommended_batch_size=8,
        )
        metadata_payload["stride"] = self._stride
        await self._send("model.metadata", metadata_payload)

    def _run_window_inference_sync(
        self,
        raw_lm: np.ndarray,
        timestamps_ms: np.ndarray,
    ) -> tuple[dict[str, np.ndarray], float, float, float]:
        t0 = time.perf_counter()
        tensor, missing_ratio = preprocess_window_for_model(raw_lm, timestamps_ms, self._meta)
        preprocess_ms = (time.perf_counter() - t0) * 1000.0
        runtime = self._registered.runtime
        if runtime is None:
            raise RuntimeError(f"Runtime for {self._meta.model_id} is unavailable")
        out = runtime.predict(tensor)
        return out.logits_by_head, preprocess_ms, out.inference_ms, missing_ratio

    async def _emit_window_prediction(
        self,
        *,
        covered_start_frame: int,
        client_sent_at_ms: float | None,
    ) -> None:
        raw_lm, ts, frame_indices, _ = self._ring.snapshot()
        window_start_frame = int(frame_indices[0])
        window_end_frame = int(frame_indices[-1])
        window_start_ms = float(ts[0])
        window_end_ms = float(ts[-1])

        loop = asyncio.get_running_loop()
        t_server_start = time.perf_counter()
        logits_by_head, preprocess_ms, inference_ms, missing_ratio = await loop.run_in_executor(
            self._registered.executor,
            self._run_window_inference_sync,
            raw_lm,
            ts,
        )
        t_smooth_start = time.perf_counter()
        heads_result = self._smoother.process_logits(
            logits_by_head,
            include_raw_probs=self._include_raw_probs,
        )
        smoothing_ms = (time.perf_counter() - t_smooth_start) * 1000.0
        server_total_ms = (time.perf_counter() - t_server_start) * 1000.0

        self._windows_emitted += 1
        self._last_inferred_total = self._ring.total_pushed
        self._infer_latencies_ms.append(inference_ms)
        self._server_latencies_ms.append(server_total_ms)

        await self._send(
            "prediction.result",
            {
                "status": "ok",
                "window_index": self._windows_emitted - 1,
                "frame_index": window_end_frame,
                "window_start_frame": window_start_frame,
                "window_end_frame": window_end_frame,
                "covered_frame_range": [covered_start_frame, window_end_frame],
                "timestamp_ms": round(window_end_ms, 3),
                "window_start_ms": round(window_start_ms, 3),
                "window_end_ms": round(window_end_ms, 3),
                "warmup_progress": 1.0,
                "missing_ratio": round(missing_ratio, 5),
                "latency": {
                    "preprocess_ms": round(preprocess_ms, 3),
                    "inference_ms": round(inference_ms, 3),
                    "smoothing_ms": round(smoothing_ms, 3),
                    "server_total_ms": round(server_total_ms, 3),
                    "client_sent_at_ms": client_sent_at_ms,
                },
                "heads": heads_result,
            },
        )

    async def handle_landmark_batch(
        self,
        raw_payload: dict[str, Any],
        client_sent_at_ms: float | None,
    ) -> None:
        if not self._initialized:
            await self._send_error(
                "INVALID_PAYLOAD",
                "Session must be initialized with 'session.init' before sending landmarks.",
                recoverable=True,
            )
            return

        if self._cancelled:
            return

        batch = LandmarkBatchPayload.model_validate(raw_payload)
        self._queue_depth += 1

        try:
            accepted = 0
            window_size = self._meta.window_size
            warmup_emitted = False

            for item in batch.frames:
                if self._cancelled:
                    break
                self._ring.push(
                    frame_index=item.frame_index,
                    source_frame_index=item.source_frame_index,
                    timestamp_ms=item.timestamp_ms,
                    world_landmarks=item.world_landmarks if item.pose_detected else None,
                )
                self._received_frames += 1
                self._processed_frames += 1
                accepted += 1

                total = self._ring.total_pushed
                if total < window_size:
                    # Emit compact warmup status on the first frame, every stride, and frame 63
                    if total == 1 or total % self._stride == 0 or total == window_size - 1:
                        warmup_emitted = True
                        await self._send(
                            "prediction.result",
                            {
                                "status": "warmup",
                                "window_index": None,
                                "frame_index": item.frame_index,
                                "window_start_frame": None,
                                "window_end_frame": item.frame_index,
                                "covered_frame_range": [item.frame_index, item.frame_index],
                                "timestamp_ms": round(item.timestamp_ms, 3),
                                "window_start_ms": None,
                                "window_end_ms": round(item.timestamp_ms, 3),
                                "warmup_progress": round(total / window_size, 4),
                                "missing_ratio": 0.0,
                                "latency": {
                                    "preprocess_ms": 0.0,
                                    "inference_ms": 0.0,
                                    "smoothing_ms": 0.0,
                                    "server_total_ms": 0.0,
                                    "client_sent_at_ms": client_sent_at_ms,
                                },
                                "heads": None,
                            },
                        )
                    continue

                should_emit = (
                    total == window_size
                    or (total - self._last_inferred_total) >= self._stride
                )
                if should_emit:
                    covered_start = (
                        item.frame_index
                        if total == window_size
                        else max(0, item.frame_index - self._stride + 1)
                    )
                    await self._emit_window_prediction(
                        covered_start_frame=covered_start,
                        client_sent_at_ms=client_sent_at_ms,
                    )

            self._queue_depth = max(0, self._queue_depth - 1)
            credits_remaining = max(0, self._max_in_flight - self._queue_depth)
            backpressure = (
                "ok"
                if self._queue_depth < self._max_in_flight
                else ("slow" if self._queue_depth < settings.INFERENCE_MAX_QUEUE_BATCHES else "pause")
            )
            await self._send(
                "batch.ack",
                {
                    "batch_id": batch.batch_id,
                    "accepted_frames": accepted,
                    "buffered_frames": self._ring.count,
                    "queue_depth": self._queue_depth,
                    "credits_remaining": credits_remaining,
                    "backpressure": backpressure,
                },
            )

            if accepted > 0 and (self._windows_emitted > 0 or warmup_emitted):
                elapsed_s = max(time.perf_counter() - self._started_at, 1e-6)
                infer_arr = self._infer_latencies_ms
                percent = (
                    min(100.0, round((self._processed_frames / self._total_estimated_frames) * 100.0, 2))
                    if self._total_estimated_frames > 0
                    else 0.0
                )
                await self._send(
                    "processing.progress",
                    {
                        "received_frames": self._received_frames,
                        "processed_frames": self._processed_frames,
                        "windows_emitted": self._windows_emitted,
                        "avg_infer_ms": round(float(np.mean(infer_arr)), 3) if infer_arr else 0.0,
                        "p95_infer_ms": round(float(np.percentile(infer_arr, 95)), 3)
                        if infer_arr
                        else 0.0,
                        "throughput_fps": round(self._processed_frames / elapsed_s, 2),
                        "percent": percent,
                    },
                )
        except Exception as exc:
            self._queue_depth = max(0, self._queue_depth - 1)
            logger.exception("[%s] Batch inference error", self._meta.model_id)
            await self._send_error("INFERENCE_FAILED", f"{type(exc).__name__}: {exc}")

    async def handle_eos(self, raw_payload: dict[str, Any]) -> None:
        _ = StreamEosPayload.model_validate(raw_payload)
        if not self._cancelled and self._ring.is_full and self._ring.total_pushed > self._last_inferred_total:
            _, _, frame_indices, _ = self._ring.snapshot()
            remainder = self._ring.total_pushed - self._last_inferred_total
            end_frame = int(frame_indices[-1])
            covered_start = max(0, end_frame - remainder + 1)
            await self._emit_window_prediction(
                covered_start_frame=covered_start,
                client_sent_at_ms=None,
            )

        await self._send("stream.completed", self._summary_metrics())

    async def handle_cancel(self) -> None:
        self._cancelled = True
        self._reset_state()
        self._cancelled = True
        await self._send("session.acked", {"action": "cancel", "status": "cancelled"})

    async def handle_reset(self) -> None:
        self._reset_state()
        await self._send("session.acked", {"action": "reset", "status": "ready"})

    def cleanup(self) -> None:
        self._cancelled = True
        self._ring.reset()
        self._smoother.reset()
