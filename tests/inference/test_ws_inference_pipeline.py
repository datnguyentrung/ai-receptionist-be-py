from __future__ import annotations

import numpy as np
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.inference_api import router as inference_router


def _make_app() -> FastAPI:
    app = FastAPI()
    app.include_router(inference_router)
    return app


def _make_frame(frame_idx: int, rng: np.random.Generator, pose_detected: bool = True) -> dict:
    if not pose_detected:
        return {
            "frame_index": frame_idx,
            "source_frame_index": frame_idx,
            "timestamp_ms": round(frame_idx * (1000.0 / 30.0), 3),
            "pose_detected": False,
            "world_landmarks": None,
        }
    lm = rng.normal(0.0, 0.25, size=(33, 4)).astype(np.float32)
    lm[:, 3] = 0.92
    return {
        "frame_index": frame_idx,
        "source_frame_index": frame_idx,
        "timestamp_ms": round(frame_idx * (1000.0 / 30.0), 3),
        "pose_detected": True,
        "world_landmarks": [[round(float(v), 5) for v in row] for row in lm],
    }


def _drain_until(ws, target_type: str) -> list[dict]:
    msgs: list[dict] = []
    while True:
        msg = ws.receive_json()
        msgs.append(msg)
        if msg["type"] == target_type:
            return msgs


def test_list_models_endpoint_returns_three_models() -> None:
    client = TestClient(_make_app())
    resp = client.get("/api/v1/inference/models")
    assert resp.status_code == 200
    data = resp.json()
    assert data["runtime_backend"] == "onnx_cpu"
    ids = {m["model_id"] for m in data["models"]}
    assert ids == {"E01_LSTM", "E03_Transformer", "E06_Hybrid_Joint_Bone"}
    for m in data["models"]:
        assert m["ready"] is True
        assert m["window_size"] == 64
        assert set(m["heads"].keys()) == {"arm", "stance", "kick"}


def test_ws_warmup_stride_and_eos_flush() -> None:
    client = TestClient(_make_app())
    rng = np.random.default_rng(10)
    with client.websocket_connect("/api/v1/inference/ws/E01_LSTM") as ws:
        ws.send_json(
            {
                "type": "session.init",
                "session_id": "sess-1",
                "seq": 1,
                "payload": {
                    "video_id": "test.mp4",
                    "video_fps": 30.0,
                    "sampling_fps": 30.0,
                    "total_estimated_frames": 74,
                    "stride": 4,
                    "include_raw_probs": True,
                },
            }
        )
        meta_msg = ws.receive_json()
        assert meta_msg["type"] == "model.metadata"
        assert meta_msg["model_id"] == "E01_LSTM"
        assert meta_msg["payload"]["stride"] == 4

        all_preds: list[dict] = []
        batch_id = 0
        for start in range(0, 74, 8):
            frames = [
                _make_frame(i, rng, pose_detected=(i != 15))
                for i in range(start, min(start + 8, 74))
            ]
            ws.send_json(
                {
                    "type": "landmark.batch",
                    "session_id": "sess-1",
                    "seq": batch_id + 2,
                    "sent_at_ms": 1000.0 + start,
                    "payload": {"batch_id": batch_id, "frames": frames},
                }
            )
            batch_msgs = _drain_until(ws, "batch.ack")
            # Also drain optional processing.progress right after batch.ack if emitted
            ack = batch_msgs[-1]
            assert ack["payload"]["batch_id"] == batch_id
            assert ack["payload"]["backpressure"] == "ok"
            all_preds.extend([m for m in batch_msgs if m["type"] == "prediction.result"])
            batch_id += 1
            # Read optional progress message by peeking on next iteration? Send EOS cleanly below:

            if any(m["type"] == "prediction.result" for m in batch_msgs):
                prog = ws.receive_json()
                assert prog["type"] == "processing.progress"

        ws.send_json(
            {
                "type": "stream.eos",
                "session_id": "sess-1",
                "seq": 999,
                "payload": {"total_frames_sent": 74},
            }
        )
        eos_msgs = _drain_until(ws, "stream.completed")
        all_preds.extend([m for m in eos_msgs if m["type"] == "prediction.result"])
        completed = eos_msgs[-1]

        warmups = [p for p in all_preds if p["payload"]["status"] == "warmup"]
        oks = [p for p in all_preds if p["payload"]["status"] == "ok"]
        assert len(warmups) > 0
        assert all(w["payload"]["heads"] is None for w in warmups)
        # Frames 64..74 (total_pushed=64, 68, 72, plus EOS flush at 74) -> 4 ok predictions
        assert [o["payload"]["frame_index"] for o in oks] == [63, 67, 71, 73]
        for o in oks:
            heads = o["payload"]["heads"]
            assert len(heads["arm"]["raw"]["probs"]) == 16
            assert len(heads["stance"]["raw"]["probs"]) == 12
            assert len(heads["kick"]["raw"]["probs"]) == 4
            assert "smoothed" in heads["arm"]
        assert completed["payload"]["total_windows"] == 4


def test_ws_cancel_reset_and_fault_isolation() -> None:
    client = TestClient(_make_app())
    rng = np.random.default_rng(21)

    # Unknown model returns error and closes cleanly
    with client.websocket_connect("/api/v1/inference/ws/NON_EXISTENT") as bad_ws:
        err = bad_ws.receive_json()
        assert err["type"] == "error"
        assert err["payload"]["code"] == "MODEL_NOT_FOUND"

    # All 3 valid models can initialize and cancel/reset independently
    for model_id in ("E01_LSTM", "E03_Transformer", "E06_Hybrid_Joint_Bone"):
        with client.websocket_connect(f"/api/v1/inference/ws/{model_id}") as ws:
            ws.send_json(
                {
                    "type": "session.init",
                    "session_id": f"s-{model_id}",
                    "payload": {"stride": 8},
                }
            )
            assert ws.receive_json()["type"] == "model.metadata"

            ws.send_json({"type": "session.cancel", "session_id": f"s-{model_id}", "payload": {}})
            ack_cancel = ws.receive_json()
            assert ack_cancel["type"] == "session.acked"
            assert ack_cancel["payload"]["action"] == "cancel"

            ws.send_json({"type": "session.reset", "session_id": f"s-{model_id}", "payload": {}})
            ack_reset = ws.receive_json()
            assert ack_reset["type"] == "session.acked"
            assert ack_reset["payload"]["action"] == "reset"

            # After reset, model works normally for 64 frames
            for start in range(0, 64, 8):
                frames = [_make_frame(i, rng) for i in range(start, start + 8)]
                ws.send_json(
                    {
                        "type": "landmark.batch",
                        "session_id": f"s-{model_id}",
                        "payload": {"batch_id": start // 8, "frames": frames},
                    }
                )
                msgs = _drain_until(ws, "batch.ack")
                if any(m["type"] == "prediction.result" for m in msgs):
                    prog = ws.receive_json()
                    assert prog["type"] == "processing.progress"
                if start == 56:
                    oks = [m for m in msgs if m["type"] == "prediction.result" and m["payload"]["status"] == "ok"]
                    assert len(oks) == 1
                    assert oks[0]["payload"]["frame_index"] == 63
