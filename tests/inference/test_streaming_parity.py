"""Đường streaming phải cho cùng kết quả với cách notebook chạy cả chuỗi một lần."""

import numpy as np
import pytest

from app.services.inference.features import CALIBRATION_FRAMES, FrameFeaturizer
from app.services.inference.model_registry import InferenceModelRegistry
from app.services.inference.segmenter import FrameOutput, OnlineSegmenter
from tests.inference import notebook_reference as ref
from tests.inference.synthetic import make_pose


def _stream_features(pose: np.ndarray) -> np.ndarray:
    featurizer = FrameFeaturizer()
    return np.stack([featurizer.push(f if np.isfinite(f).any() else None) for f in pose])


def _reference_features(pose: np.ndarray) -> np.ndarray:
    hands = np.full((len(pose), 2, 21, 3), np.nan, np.float32)
    return ref.features(pose, hands)


@pytest.mark.parametrize("missing", [[], range(200, 215), range(0, 5)])
def test_featurizer_matches_notebook_after_calibration(missing) -> None:
    pose = make_pose(400)
    pose[list(missing)] = np.nan
    np.testing.assert_allclose(
        _stream_features(pose)[CALIBRATION_FRAMES:],
        _reference_features(pose)[CALIBRATION_FRAMES:],
        atol=1e-5,
    )


def test_bounded_history_matches_full_sequence_run() -> None:
    registry = InferenceModelRegistry(warmup_iters=1)
    registry.initialize_all()
    model = registry.get_model("poomsae_tcn")
    assert model is not None and model.ready, getattr(model, "load_error", "model not found")

    features = _stream_features(make_pose(700))
    full = model.runtime.predict(features).outputs
    for batch in (1, 8, 64):
        history = features[:0]
        collected: dict[str, list[np.ndarray]] = {}
        for start in range(0, len(features), batch):
            new = features[start : start + batch]
            run = np.concatenate([history, new])
            for name, values in model.runtime.predict(run).outputs.items():
                collected.setdefault(name, []).append(values[-len(new) :])
            history = run[-model.metadata.window_size :]
        for name, chunks in collected.items():
            np.testing.assert_allclose(np.concatenate(chunks), full[name], atol=1e-4, err_msg=name)
    registry.shutdown_all()


@pytest.mark.parametrize("seed", range(40))
def test_online_segmenter_matches_notebook_segments(seed) -> None:
    rng = np.random.default_rng(seed)
    n = int(rng.integers(1, 300))
    # Nhãn đi theo từng đoạn dài ngắn khác nhau, ranh giới ngẫu nhiên.
    lengths = rng.integers(1, 30, size=n)
    lab = np.repeat(rng.integers(0, 3, size=n), lengths)[:n]
    side = np.repeat(rng.integers(0, 2, size=n), lengths)[:n]
    bnd = rng.random(n)
    conf = rng.random(n)

    segmenter = OnlineSegmenter()
    events = []
    for t in range(n):
        events += segmenter.push(FrameOutput(t, int(lab[t]), int(side[t]), float(bnd[t]), float(conf[t])))
    events += segmenter.finish()

    expected = ref.segments(lab, side, bnd, conf, "stance")
    ended = [e for e in events if e.kind == "end"]
    assert [
        (e.start_frame, e.end_frame + 1, ref.CLASSES["stance"][e.class_id], ref.SIDES[e.side_id])
        for e in ended
    ] == [s[:4] for s in expected]
    np.testing.assert_allclose([e.confidence for e in ended], [s[4] for s in expected])
    assert [e.start_frame for e in events if e.kind == "start"] == [e.start_frame for e in ended]
