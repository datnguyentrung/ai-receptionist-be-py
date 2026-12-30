from __future__ import annotations

import numpy as np

from app.services.inference.model_registry import _load_model_metadata
from app.services.inference.preprocessing import (
    PARENT_INDICES,
    clean_landmarks_window,
    compute_bone_vel,
    interp_short_gaps,
    preprocess_sequence,
    preprocess_window_for_model,
    savgol_5_2_numpy,
)
from pathlib import Path

MODELS_DIR = Path(__file__).resolve().parents[2] / "labs" / "models"


def test_savgol_5_2_preserves_quadratic_exactness() -> None:
    """Any quadratic polynomial is preserved exactly by Savitzky-Golay (5, 2) mode='interp'."""
    t = np.arange(64, dtype=np.float64)
    quad = 0.5 * t**2 - 3.0 * t + 7.0
    arr = np.stack([quad, -0.2 * t**2 + 1.5], axis=1)
    smoothed = savgol_5_2_numpy(arr)
    np.testing.assert_allclose(smoothed, arr.astype(np.float32), atol=1e-4, rtol=1e-4)


def test_interp_short_gaps_only_fills_interior_up_to_max_gap() -> None:
    ts = np.arange(12, dtype=np.float64) * 33.333
    y = np.arange(12, dtype=np.float32)
    valid = np.ones(12, dtype=bool)
    # Leading gap (should NOT be filled)
    valid[0] = False
    y[0] = np.nan
    # Short interior gap of length 3 (<= 6, SHOULD be filled)
    valid[3:6] = False
    y[3:6] = np.nan
    # Long interior gap of length 4 when max_gap=2 (should NOT be filled)
    out_short = interp_short_gaps(y, ts, valid, max_gap=6)
    assert np.isnan(out_short[0])
    np.testing.assert_allclose(out_short[3:6], np.array([3.0, 4.0, 5.0]), atol=1e-4)

    out_strict = interp_short_gaps(y, ts, valid, max_gap=2)
    assert np.isnan(out_strict[3:6]).all()


def test_preprocess_window_shapes_for_all_models() -> None:
    rng = np.random.default_rng(42)
    raw = rng.normal(0.0, 0.3, size=(64, 33, 4)).astype(np.float32)
    raw[:, :, 3] = 0.95
    ts = np.arange(64, dtype=np.float64) * (1000.0 / 30.0)

    expected_channels = {
        "E01_LSTM": 10,
        "E03_Transformer": 10,
        "E06_Hybrid_Joint_Bone": 6,
    }
    for model_id, ch in expected_channels.items():
        meta = _load_model_metadata(MODELS_DIR / model_id)
        tensor, missing_ratio = preprocess_window_for_model(raw, ts, meta)
        assert tensor.shape == (1, ch, 64, 33)
        assert tensor.dtype == np.float32
        assert np.isfinite(tensor).all()
        assert missing_ratio == 0.0


def test_preprocess_sequence_hip_centering_and_resampling() -> None:
    rng = np.random.default_rng(7)
    lm = rng.normal(0.0, 0.2, size=(40, 33, 4)).astype(np.float32)
    lm[:, 23, :3] = np.array([0.1, 0.0, 0.0])
    lm[:, 24, :3] = np.array([-0.1, 0.0, 0.0])
    lm[:, 11, :3] = np.array([0.15, -0.5, 0.0])
    lm[:, 12, :3] = np.array([-0.15, -0.5, 0.0])
    lm[:, :, 3] = 0.9
    ts = np.arange(40, dtype=np.float64) * 33.333

    feat, t_mask, dur_sec = preprocess_sequence(lm, ts, target_t=64)
    assert feat.shape == (10, 64, 33)
    assert t_mask.shape == (64,)
    assert np.all(t_mask == 1.0)
    assert dur_sec > 0
    # After hip-centering, average of landmarks 23 and 24 should be ~0 across all time steps
    hip_mid = 0.5 * (feat[:3, :, 23] + feat[:3, :, 24])
    np.testing.assert_allclose(hip_mid, 0.0, atol=1e-5)


def test_missing_landmarks_and_non_monotonic_timestamps() -> None:
    raw = np.ones((64, 33, 4), dtype=np.float32) * 0.2
    raw[10:14, 15, :3] = np.nan  # short gap (4 frames <= 6)
    raw[20:35, 16, :3] = np.nan  # long gap (15 frames > 6)
    ts = np.arange(64, dtype=np.float64) * 33.333
    ts[5] = ts[4]  # duplicate timestamp

    cleaned, repaired_ts, missing_ratio = clean_landmarks_window(raw, ts)
    assert np.all(np.diff(repaired_ts) > 0)
    assert missing_ratio > 0.0
    assert np.isfinite(cleaned[10:14, 15, :3]).all()
    assert np.isnan(cleaned[20:35, 16, :3]).all()


def test_compute_bone_vel_matches_parent_topology() -> None:
    rng = np.random.default_rng(123)
    xyz = rng.normal(0.0, 1.0, size=(64, 33, 3)).astype(np.float32)
    bone, vel = compute_bone_vel(xyz, 1.0 / 30.0)
    np.testing.assert_allclose(bone, xyz - xyz[:, PARENT_INDICES, :], atol=1e-6)
    np.testing.assert_allclose(vel[0], vel[1], atol=1e-6)
    np.testing.assert_allclose(vel[1:], (xyz[1:] - xyz[:-1]) / (1.0 / 30.0), atol=1e-4)
