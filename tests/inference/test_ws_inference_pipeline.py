from dataclasses import replace

import numpy as np
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.inference_api import router as inference_router
from app.services.inference.model_registry import get_inference_registry
from app.services.inference.runtime_base import InferenceOutput
from tests.inference.synthetic import make_pose

URL = "/api/v1/inference/ws/poomsae_tcn"


def _client() -> TestClient:
    app = FastAPI()
    app.include_router(inference_router)
    return TestClient(app)


def _send(ws, msg_type: str, payload: dict) -> None:
    ws.send_json({"type": msg_type, "session_id": "s1", "seq": 1, "payload": payload})


def _batch(pose: np.ndarray, start: int, size: int, offset: int = 100) -> dict:
    frames = []
    for i in range(start, min(start + size, len(pose))):
        seen = bool(np.isfinite(pose[i]).all())
        frames.append(
            {
                "frame_index": offset + i,
                "source_frame_index": i,
                "timestamp_ms": i * 1000 / 30,
                "pose_detected": seen,
                "world_landmarks": pose[i].tolist() if seen else None,
            }
        )
    return {"batch_id": start, "frames": frames}


def _until(ws, msg_type: str) -> list[dict]:
    messages = [ws.receive_json()]
    while messages[-1]["type"] != msg_type:
        messages.append(ws.receive_json())
    return messages


def _stream(ws, pose: np.ndarray, size: int) -> list[dict]:
    messages = []
    for start in range(0, len(pose), size):
        _send(ws, "landmark.batch", _batch(pose, start, size))
        messages += _until(ws, "processing.progress")
    _send(ws, "stream.eos", {"total_frames_sent": len(pose)})
    return messages + _until(ws, "stream.completed")


def _frames(messages: list[dict]) -> list[dict]:
    return [f for m in messages if m["type"] == "prediction.result" for f in m["payload"]["frames"]]


def _events(messages: list[dict], kind: str) -> list[dict]:
    return [m["payload"] for m in messages if m["type"] == f"event.{kind}"]


def test_list_models() -> None:
    data = _client().get("/api/v1/inference/models").json()
    (model,) = data["models"]
    assert model["model_id"] == "poomsae_tcn"
    assert model["ready"] is True, model["error"]
    assert (model["fps"], model["delay_frames"]) == (30, 8)
    assert set(model["classes"]) == {"stance", "arm", "kick"}


def test_every_frame_gets_one_prediction_and_results_do_not_depend_on_batching() -> None:
    pose = make_pose(150)
    pose[40:44] = np.nan
    results = []
    with _client().websocket_connect(URL) as ws:
        for size in (1, 8, 64):
            _send(ws, "session.init", {"sampling_fps": 30})
            _until(ws, "model.metadata")
            messages = _stream(ws, pose, size)
            frames = _frames(messages)
            assert [f["frame_index"] for f in frames] == list(range(100, 250))
            results.append(
                (
                    [[(h["label"], h["side"]) for h in f["heads"].values()] for f in frames],
                    [(e["group"], e["label"], e["start_frame"], e["end_frame"]) for e in _events(messages, "end")],
                )
            )
            assert len(_events(messages, "start")) == len(_events(messages, "end"))
            assert messages[-1]["payload"]["processed_frames"] == 150
    assert results[0] == results[1] == results[2]


def test_stream_shorter_than_delay_is_flushed_at_eos() -> None:
    with _client().websocket_connect(URL) as ws:
        _send(ws, "session.init", {})
        _until(ws, "model.metadata")
        messages = _stream(ws, make_pose(3), 8)
        assert [f["frame_index"] for f in _frames(messages)] == [100, 101, 102]


def test_wrong_fps_is_rejected() -> None:
    with _client().websocket_connect(URL) as ws:
        _send(ws, "session.init", {"sampling_fps": 15})
        error = ws.receive_json()
        assert error["type"] == "error" and error["payload"]["recoverable"] is False
        _send(ws, "landmark.batch", _batch(make_pose(1), 0, 1))
        assert ws.receive_json()["payload"]["code"] == "INVALID_PAYLOAD"


def test_bad_landmark_shape_ends_the_session() -> None:
    with _client().websocket_connect(URL) as ws:
        _send(ws, "session.init", {})
        _until(ws, "model.metadata")
        payload = _batch(make_pose(1), 0, 1)
        payload["frames"][0]["world_landmarks"] = [[0.0, 0.0, 0.0, 1.0]]
        _send(ws, "landmark.batch", payload)
        assert ws.receive_json()["payload"]["recoverable"] is False


def test_reset_clears_history() -> None:
    pose = make_pose(30)
    with _client().websocket_connect(URL) as ws:
        _send(ws, "session.init", {})
        _until(ws, "model.metadata")
        first = _frames(_stream(ws, pose, 8))
        _send(ws, "session.reset", {})
        _until(ws, "session.acked")
        assert _frames(_stream(ws, pose, 8)) == first


class _PhaseRuntime:
    """Runtime giả: mọi head bằng 0, riêng phase chọn lớp cuối."""

    is_ready = True
    backend_name = "fake"

    def __init__(self, metadata) -> None:
        self.metadata = metadata

    def predict(self, features: np.ndarray) -> InferenceOutput:
        sizes = {"_side": len(self.metadata.sides), "_bnd": 1}
        outputs = {}
        for group, labels in self.metadata.classes.items():
            outputs[group] = np.zeros((len(features), len(labels)))
            for suffix, size in sizes.items():
                outputs[group + suffix] = np.zeros((len(features), size))
        for group, labels in self.metadata.phases.items():
            outputs[f"{group}_phase"] = np.tile(np.arange(len(labels)) * 10.0, (len(features), 1))
        return InferenceOutput(outputs=outputs, inference_ms=0.0)


def test_phase_is_reported_only_for_models_that_have_phase_heads(monkeypatch) -> None:
    client = _client()
    client.get("/api/v1/inference/models")
    entry = get_inference_registry().get_model("poomsae_tcn")
    phases = {"stance": ("NONE", "MOVING", "HOLD"), "arm": ("NONE", "PREP", "EXECUTING", "END")}
    metadata = replace(entry.metadata, phases=phases)
    monkeypatch.setattr(entry, "metadata", metadata)
    monkeypatch.setattr(entry, "runtime", _PhaseRuntime(metadata))
    with client.websocket_connect(URL) as ws:
        _send(ws, "session.init", {})
        _until(ws, "model.metadata")
        heads = _frames(_stream(ws, make_pose(12), 8))[0]["heads"]
    assert (heads["stance"]["phase"], heads["arm"]["phase"]) == ("HOLD", "END")
    assert heads["arm"]["phase_confidence"] > 0.99
    assert "phase" not in heads["kick"]


def test_each_head_reports_its_top_three_labels() -> None:
    client = _client()
    with client.websocket_connect(URL) as ws:
        _send(ws, "session.init", {})
        _until(ws, "model.metadata")
        frames = _frames(_stream(ws, make_pose(40), 8))
    classes = get_inference_registry().get_model("poomsae_tcn").metadata.classes
    for frame in frames:
        for group, head in frame["heads"].items():
            scores = [c["confidence"] for c in head["top_k"]]
            assert len(scores) == min(3, len(classes[group]))
            assert scores == sorted(scores, reverse=True)
            assert head["top_k"][0] == {"label": head["label"], "confidence": head["confidence"]}
