from __future__ import annotations

import numpy as np

from app.services.inference.runtime_base import ModelHeadSpec
from app.services.inference.temporal_smoother import (
    LOW_CONFIDENCE_LABEL,
    HeadSmoothingConfig,
    SmoothingConfig,
    TemporalPredictionSmoother,
)


def _make_kick_head() -> dict[str, ModelHeadSpec]:
    classes = ("NONE", "AP_CHAGI", "DOLLYO_CHAGI", "YOP_CHAGI")
    return {
        "kick": ModelHeadSpec(
            name="kick",
            output_name="kick_logits",
            num_classes=4,
            classes=classes,
            id_to_label={i: c for i, c in enumerate(classes)},
            label_to_id={c: i for i, c in enumerate(classes)},
            none_id=0,
        )
    }


def test_raw_prediction_is_preserved_and_ema_initializes_from_first_valid() -> None:
    heads = _make_kick_head()
    smoother = TemporalPredictionSmoother(heads)

    p0 = np.array([0.05, 0.85, 0.05, 0.05], dtype=np.float32)
    res0 = smoother.process_head_probs("kick", p0)
    assert res0["raw"]["class_id"] == 1
    assert res0["raw"]["label"] == "AP_CHAGI"
    assert res0["smoothed"]["class_id"] == 1
    assert res0["smoothed"]["label"] == "AP_CHAGI"
    assert res0["smoothed"]["is_low_confidence"] is False
    np.testing.assert_allclose(res0["raw"]["probs"], p0, atol=1e-5)


def test_low_confidence_is_distinguished_from_none_and_bounded_hold() -> None:
    heads = _make_kick_head()
    cfg = SmoothingConfig(
        default=HeadSmoothingConfig(
            ema_enabled=False,
            threshold_enabled=True,
            low_conf_threshold=0.45,
            debounce_enabled=True,
            debounce_steps=2,
            hysteresis_enabled=True,
            hysteresis_margin=0.10,
            max_low_conf_hold=3,
        )
    )
    smoother = TemporalPredictionSmoother(heads, cfg)

    # First commit valid AP_CHAGI
    r0 = smoother.process_head_probs("kick", np.array([0.1, 0.8, 0.05, 0.05], dtype=np.float32))
    assert r0["smoothed"]["label"] == "AP_CHAGI"

    # Low-confidence predictions: hold for max_low_conf_hold - 1 = 2 steps, then LOW_CONFIDENCE
    low_p = np.array([0.30, 0.25, 0.25, 0.20], dtype=np.float32)
    r1 = smoother.process_head_probs("kick", low_p)
    assert r1["smoothed"]["label"] == "AP_CHAGI"
    assert r1["smoothed"]["is_stale"] is True
    assert r1["smoothed"]["is_low_confidence"] is False
    assert r1["raw"]["label"] == "NONE"  # raw unchanged

    r2 = smoother.process_head_probs("kick", low_p)
    assert r2["smoothed"]["label"] == "AP_CHAGI"
    assert r2["smoothed"]["is_stale"] is True

    r3 = smoother.process_head_probs("kick", low_p)
    assert r3["smoothed"]["label"] == LOW_CONFIDENCE_LABEL
    assert r3["smoothed"]["class_id"] is None
    assert r3["smoothed"]["is_low_confidence"] is True
    assert r3["smoothed"]["is_stale"] is False


def test_debounce_and_hysteresis_control_switches() -> None:
    heads = _make_kick_head()
    cfg = SmoothingConfig(
        default=HeadSmoothingConfig(
            ema_enabled=False,
            threshold_enabled=True,
            low_conf_threshold=0.45,
            debounce_enabled=True,
            debounce_steps=2,
            hysteresis_enabled=True,
            hysteresis_margin=0.15,
            max_low_conf_hold=3,
        )
    )
    smoother = TemporalPredictionSmoother(heads, cfg)
    smoother.process_head_probs("kick", np.array([0.1, 0.8, 0.05, 0.05], dtype=np.float32))

    # Margin too small (0.50 - 0.40 = 0.10 < 0.15) -> must stay AP_CHAGI
    r1 = smoother.process_head_probs("kick", np.array([0.05, 0.40, 0.50, 0.05], dtype=np.float32))
    assert r1["smoothed"]["label"] == "AP_CHAGI"

    # Strong switch, step 1 of debounce -> still AP_CHAGI
    strong = np.array([0.05, 0.10, 0.80, 0.05], dtype=np.float32)
    r2 = smoother.process_head_probs("kick", strong)
    assert r2["smoothed"]["label"] == "AP_CHAGI"

    # Strong switch, step 2 of debounce -> switches to DOLLYO_CHAGI
    r3 = smoother.process_head_probs("kick", strong)
    assert r3["smoothed"]["label"] == "DOLLYO_CHAGI"
