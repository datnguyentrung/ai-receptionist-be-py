from __future__ import annotations

import asyncio
import logging
import time
from collections import deque
from typing import Any

import numpy as np
from fastapi import WebSocket
from pydantic import ValidationError

from app.core.config import settings
from app.schemas.inference import (
    LandmarkBatchPayload,
    LandmarkFrameItem,
    SessionInitPayload,
    StreamEosPayload,
)
from app.services.inference.features import FEATURE_DIM, NUM_LANDMARKS, FrameFeaturizer
from app.services.inference.model_registry import RegisteredModel
from app.services.inference.segmenter import FrameOutput, OnlineSegmenter, SegmentEvent

logger = logging.getLogger(__name__)

# Đặc trưng và vận tốc được học theo từng frame ở fps này.
FPS_TOLERANCE = 0.5
# Số nhãn xác suất cao nhất gửi kèm mỗi head.
TOP_K = 3


def _now_ms() -> float:
    return time.time() * 1000.0


def _softmax(logits: np.ndarray) -> np.ndarray:
    exp = np.exp(logits - logits.max(axis=-1, keepdims=True))
    return exp / exp.sum(axis=-1, keepdims=True)


def _to_landmarks(item: LandmarkFrameItem) -> np.ndarray | None:
    if not item.pose_detected or item.world_landmarks is None:
        return None
    arr = np.asarray(item.world_landmarks, dtype=np.float32)
    if arr.shape != (NUM_LANDMARKS, 4):
        raise ValueError(f"Expected landmarks shape ({NUM_LANDMARKS}, 4), got {arr.shape}")
    return arr


class ModelInferenceSession:
    """Isolated per-connection state machine for the pose WebSocket.

    Model là causal và trả nhãn từng frame: mỗi batch chỉ chạy một lần trên
    (lịch sử đặc trưng + frame mới) rồi lấy đầu ra của các frame mới.
    """

    def __init__(self, websocket: WebSocket, registered: RegisteredModel) -> None:
        self._ws = websocket
        self._registered = registered
        self._meta = registered.metadata
        self._session_id = ""
        self._seq_out = 0
        self._total_estimated_frames = 0
        self._max_in_flight = max(1, settings.INFERENCE_MAX_IN_FLIGHT_BATCHES)
        self._featurizer = FrameFeaturizer()
        self._segmenters = {group: OnlineSegmenter() for group in self._meta.classes}
        self._initialized = False
        self._send_lock = asyncio.Lock()
        self._reset_state()

    def _reset_state(self) -> None:
        self._featurizer.reset()
        for segmenter in self._segmenters.values():
            segmenter.reset()
        self._history = np.zeros((0, FEATURE_DIM), dtype=np.float32)
        # (frame_index, timestamp_ms) của các frame đã nhận nhưng chưa có kết quả.
        self._awaiting: deque[tuple[int, float]] = deque()
        self._received_frames = 0
        self._processed_frames = 0
        self._batches_inferred = 0
        self._started_at = time.perf_counter()
        self._infer_latencies_ms: list[float] = []
        self._server_latencies_ms: list[float] = []
        self._cancelled = False
        self._finished = False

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
    ) -> None:
        await self._send("error", {"code": code, "message": message, "recoverable": recoverable})

    def _latency_stats(self) -> dict[str, float]:
        infer = np.asarray(self._infer_latencies_ms or [0.0])
        elapsed_s = max(time.perf_counter() - self._started_at, 1e-6)
        return {
            "avg_infer_ms": round(float(infer.mean()), 3),
            "p95_infer_ms": round(float(np.percentile(infer, 95)), 3),
            "throughput_fps": round(self._processed_frames / elapsed_s, 2),
        }

    def _summary_metrics(self) -> dict[str, Any]:
        infer = np.asarray(self._infer_latencies_ms or [0.0])
        server = np.asarray(self._server_latencies_ms or [0.0])
        stats = self._latency_stats()
        return {
            "received_frames": self._received_frames,
            "processed_frames": self._processed_frames,
            "batches_inferred": self._batches_inferred,
            "avg_infer_ms": stats["avg_infer_ms"],
            "p50_infer_ms": round(float(np.percentile(infer, 50)), 3),
            "p95_infer_ms": stats["p95_infer_ms"],
            "p99_infer_ms": round(float(np.percentile(infer, 99)), 3),
            "avg_server_total_ms": round(float(server.mean()), 3),
            "avg_throughput_fps": stats["throughput_fps"],
        }

    async def handle_init(self, session_id: str, raw_payload: dict[str, Any]) -> None:
        self._session_id = session_id
        self._initialized = False
        if not self._registered.ready or self._registered.runtime is None:
            await self._send_error(
                "MODEL_NOT_READY",
                self._registered.load_error or f"Model {self._meta.model_id} is not ready",
                recoverable=False,
            )
            return

        try:
            init = SessionInitPayload.model_validate(raw_payload)
        except ValidationError as exc:
            await self._send_error("INVALID_PAYLOAD", str(exc), recoverable=False)
            return
        if abs(init.sampling_fps - self._meta.fps) > FPS_TOLERANCE:
            await self._send_error(
                "INVALID_PAYLOAD",
                f"Model needs frames sampled at {self._meta.fps} FPS, got {init.sampling_fps}",
                recoverable=False,
            )
            return

        self._total_estimated_frames = init.total_estimated_frames
        self._reset_state()
        self._initialized = True

        await self._send(
            "model.metadata",
            self._meta.to_public_dict(
                runtime_backend=self._registered.backend_name,
                ready=self._registered.ready,
                error=self._registered.load_error,
                max_in_flight_batches=self._max_in_flight,
                recommended_batch_size=8,
            ),
        )

    def _infer_sync(
        self, landmarks: list[np.ndarray | None], flush_frames: int
    ) -> tuple[dict[str, np.ndarray], int, float, float]:
        """Chạy trong executor. Trả đầu ra của riêng các frame mới."""
        t0 = time.perf_counter()
        if flush_frames:
            # Hết video: lặp đặc trưng cuối để đẩy ra các frame còn nằm trong độ trễ.
            new_rows = np.repeat(self._history[-1:], flush_frames, axis=0)
        else:
            new_rows = np.stack([self._featurizer.push(lm) for lm in landmarks])
        features = np.concatenate([self._history, new_rows])
        preprocess_ms = (time.perf_counter() - t0) * 1000.0

        runtime = self._registered.runtime
        if runtime is None:
            raise RuntimeError(f"Runtime for {self._meta.model_id} is unavailable")
        out = runtime.predict(features)
        self._history = features[-self._meta.window_size :]

        count = len(new_rows)
        return (
            {name: values[-count:] for name, values in out.outputs.items()},
            count,
            preprocess_ms,
            out.inference_ms,
        )

    async def _run_and_emit(
        self,
        landmarks: list[np.ndarray | None],
        *,
        first_position: int,
        flush_frames: int = 0,
        client_sent_at_ms: float | None = None,
    ) -> None:
        """`first_position`: số thứ tự (từ 0) của đầu ra đầu tiên trong lần chạy này."""
        t_start = time.perf_counter()
        outputs, count, preprocess_ms, inference_ms = await asyncio.get_running_loop().run_in_executor(
            self._registered.executor, self._infer_sync, landmarks, flush_frames
        )
        self._batches_inferred += 1
        self._infer_latencies_ms.append(inference_ms)

        phase_probs = {group: _softmax(outputs[f"{group}_phase"]) for group in self._meta.phases}

        frames: list[dict[str, Any]] = []
        events: list[tuple[str, SegmentEvent]] = []
        groups = {
            group: (
                _softmax(outputs[group]),
                outputs[f"{group}_side"],
                1.0 / (1.0 + np.exp(-outputs[f"{group}_bnd"][:, 0])),
            )
            for group in self._meta.classes
        }
        for i in range(count):
            if first_position + i < self._meta.delay_frames:
                continue
            frame_index, timestamp_ms = self._awaiting.popleft()
            heads: dict[str, Any] = {}
            for group, (probs, side_logits, boundary) in groups.items():
                class_id = int(probs[i].argmax())
                side_id = int(side_logits[i].argmax())
                confidence = float(probs[i, class_id])
                heads[group] = {
                    "class_id": class_id,
                    "label": self._meta.classes[group][class_id],
                    "side": self._meta.sides[side_id],
                    "confidence": round(confidence, 4),
                    "top_k": [
                        {"label": self._meta.classes[group][k], "confidence": round(float(probs[i, k]), 4)}
                        for k in np.argsort(-probs[i], kind="stable")[:TOP_K]
                    ],
                }
                if group in phase_probs:
                    phase_id = int(phase_probs[group][i].argmax())
                    heads[group]["phase"] = self._meta.phases[group][phase_id]
                    heads[group]["phase_confidence"] = round(float(phase_probs[group][i, phase_id]), 4)
                output = FrameOutput(frame_index, class_id, side_id, float(boundary[i]), confidence)
                events += [(group, event) for event in self._segmenters[group].push(output)]
            frames.append(
                {"frame_index": frame_index, "timestamp_ms": round(timestamp_ms, 3), "heads": heads}
            )

        server_total_ms = (time.perf_counter() - t_start) * 1000.0
        self._server_latencies_ms.append(server_total_ms)
        if frames:
            await self._send(
                "prediction.result",
                {
                    "frames": frames,
                    "latency": {
                        "preprocess_ms": round(preprocess_ms, 3),
                        "inference_ms": round(inference_ms, 3),
                        "server_total_ms": round(server_total_ms, 3),
                        "client_sent_at_ms": client_sent_at_ms,
                    },
                },
            )
        await self._send_events(events)

    async def _send_events(self, events: list[tuple[str, SegmentEvent]]) -> None:
        for group, event in events:
            await self._send(
                f"event.{event.kind}",
                {
                    "group": group,
                    "label": self._meta.classes[group][event.class_id],
                    "side": self._meta.sides[event.side_id],
                    "start_frame": event.start_frame,
                    "end_frame": event.end_frame,
                    "confidence": round(event.confidence, 4),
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

        if self._finished:
            await self._send_error(
                "INVALID_PAYLOAD", "Stream already ended; send 'session.reset' first."
            )
            return

        # Kiểm tra cả batch trước khi đổi trạng thái. Bỏ một batch sẽ làm lệch lịch sử,
        # nên mọi lỗi ở đây đều kết thúc phiên.
        try:
            batch = LandmarkBatchPayload.model_validate(raw_payload)
            landmarks = [_to_landmarks(item) for item in batch.frames]
            if landmarks:
                first_position = self._received_frames
                self._awaiting.extend((f.frame_index, f.timestamp_ms) for f in batch.frames)
                self._received_frames += len(landmarks)
                await self._run_and_emit(
                    landmarks,
                    first_position=first_position,
                    client_sent_at_ms=client_sent_at_ms,
                )
                self._processed_frames += len(landmarks)
        except (ValidationError, ValueError) as exc:
            self._initialized = False
            await self._send_error("INVALID_PAYLOAD", str(exc), recoverable=False)
            return
        except Exception as exc:
            self._initialized = False
            logger.exception("[%s] Batch inference error", self._meta.model_id)
            await self._send_error(
                "INFERENCE_FAILED", f"{type(exc).__name__}: {exc}", recoverable=False
            )
            return

        await self._send(
            "batch.ack",
            {
                "batch_id": batch.batch_id,
                "accepted_frames": len(landmarks),
                "buffered_frames": len(self._history),
                "queue_depth": 0,
                "credits_remaining": self._max_in_flight,
                "backpressure": "ok",
            },
        )

        if landmarks:
            stats = self._latency_stats()
            percent = (
                min(100.0, round(self._processed_frames / self._total_estimated_frames * 100.0, 2))
                if self._total_estimated_frames > 0
                else 0.0
            )
            await self._send(
                "processing.progress",
                {
                    "received_frames": self._received_frames,
                    "processed_frames": self._processed_frames,
                    "batches_inferred": self._batches_inferred,
                    "percent": percent,
                    **stats,
                },
            )

    async def handle_eos(self, raw_payload: dict[str, Any]) -> None:
        _ = StreamEosPayload.model_validate(raw_payload)
        if self._initialized and not self._cancelled and not self._finished:
            self._finished = True
            if self._received_frames:
                await self._run_and_emit(
                    [],
                    first_position=self._received_frames,
                    flush_frames=self._meta.delay_frames,
                )
                await self._send_events(
                    [
                        (group, event)
                        for group, segmenter in self._segmenters.items()
                        for event in segmenter.finish()
                    ]
                )

        await self._send("stream.completed", self._summary_metrics())

    async def handle_cancel(self) -> None:
        self._reset_state()
        self._cancelled = True
        await self._send("session.acked", {"action": "cancel", "status": "cancelled"})

    async def handle_reset(self) -> None:
        self._reset_state()
        await self._send("session.acked", {"action": "reset", "status": "ready"})

    def cleanup(self) -> None:
        self._cancelled = True
        self._history = self._history[:0]
        self._awaiting.clear()
