from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import numpy as np

from app.services.inference.runtime_base import ModelHeadSpec

LOW_CONFIDENCE_LABEL = "LOW_CONFIDENCE"


def softmax_1d(logits: np.ndarray) -> np.ndarray:
    x = np.asarray(logits, dtype=np.float64)
    shifted = x - np.max(x)
    exp = np.exp(shifted)
    return (exp / np.maximum(np.sum(exp), 1e-12)).astype(np.float32)


@dataclass(frozen=True)
class HeadSmoothingConfig:
    """Strictly causal temporal smoothing configuration for one classification head."""

    ema_enabled: bool = True
    ema_alpha: float = 0.6
    threshold_enabled: bool = True
    low_conf_threshold: float = 0.45
    debounce_enabled: bool = True
    debounce_steps: int = 2
    hysteresis_enabled: bool = True
    hysteresis_margin: float = 0.10
    max_low_conf_hold: int = 3

    def to_dict(self) -> dict[str, Any]:
        return {
            "ema_enabled": self.ema_enabled,
            "ema_alpha": self.ema_alpha,
            "threshold_enabled": self.threshold_enabled,
            "low_conf_threshold": self.low_conf_threshold,
            "debounce_enabled": self.debounce_enabled,
            "debounce_steps": self.debounce_steps,
            "hysteresis_enabled": self.hysteresis_enabled,
            "hysteresis_margin": self.hysteresis_margin,
            "max_low_conf_hold": self.max_low_conf_hold,
        }


@dataclass(frozen=True)
class SmoothingConfig:
    """Per-head smoothing settings."""

    heads: dict[str, HeadSmoothingConfig] = field(default_factory=dict)
    default: HeadSmoothingConfig = field(default_factory=HeadSmoothingConfig)

    def for_head(self, head_name: str) -> HeadSmoothingConfig:
        return self.heads.get(head_name, self.default)


@dataclass
class HeadSmootherState:
    """Mutable causal state isolated to (model_id, session_id, head_name)."""

    ema_probs: np.ndarray | None = None
    committed_class_id: int | None = None
    committed_label: str | None = None
    committed_is_low_conf: bool = False
    pending_class_id: int | None = None
    pending_count: int = 0
    low_conf_streak: int = 0

    def reset(self) -> None:
        self.ema_probs = None
        self.committed_class_id = None
        self.committed_label = None
        self.committed_is_low_conf = False
        self.pending_class_id = None
        self.pending_count = 0
        self.low_conf_streak = 0


class TemporalPredictionSmoother:
    """Strictly causal per-head prediction smoother.

    Always preserves raw softmax probabilities and raw argmax unmodified.
    Distinguishes LOW_CONFIDENCE from the model's actual NONE class (id=0),
    and never holds a stale label indefinitely when confidence stays low.
    """

    def __init__(
        self,
        heads: dict[str, ModelHeadSpec],
        config: SmoothingConfig | None = None,
    ) -> None:
        self._heads = heads
        self._config = config or SmoothingConfig()
        self._states: dict[str, HeadSmootherState] = {
            head_name: HeadSmootherState() for head_name in heads
        }

    def update_config(self, config: SmoothingConfig) -> None:
        self._config = config

    def reset(self) -> None:
        for state in self._states.values():
            state.reset()

    def process_logits(
        self,
        logits_by_head: dict[str, np.ndarray],
        *,
        include_raw_probs: bool = True,
    ) -> dict[str, dict[str, Any]]:
        result: dict[str, dict[str, Any]] = {}
        for head_name, spec in self._heads.items():
            logits = logits_by_head[head_name]
            probs = softmax_1d(logits)
            result[head_name] = self.process_head_probs(
                head_name,
                probs,
                include_raw_probs=include_raw_probs,
            )
        return result

    def process_head_probs(
        self,
        head_name: str,
        raw_probs: np.ndarray,
        *,
        include_raw_probs: bool = True,
    ) -> dict[str, Any]:
        spec = self._heads[head_name]
        cfg = self._config.for_head(head_name)
        state = self._states[head_name]

        probs = np.asarray(raw_probs, dtype=np.float32)
        raw_id = int(np.argmax(probs))
        raw_conf = float(probs[raw_id])
        raw_label = spec.id_to_label.get(raw_id, str(raw_id))

        # 1. Causal EMA on full probability vector (never on class ID or label string)
        if cfg.ema_enabled:
            alpha = float(np.clip(cfg.ema_alpha, 0.01, 1.0))
            if state.ema_probs is None:
                state.ema_probs = probs.copy()
            else:
                state.ema_probs = (alpha * probs + (1.0 - alpha) * state.ema_probs).astype(
                    np.float32
                )
            ema = state.ema_probs
        else:
            state.ema_probs = probs.copy()
            ema = probs

        cand_id = int(np.argmax(ema))
        cand_conf = float(ema[cand_id])
        cand_label = spec.id_to_label.get(cand_id, str(cand_id))

        is_low_conf = False
        is_stale = False

        # 2. Confidence threshold with bounded stale hold (never coerce to NONE)
        if cfg.threshold_enabled and cand_conf < cfg.low_conf_threshold:
            state.low_conf_streak += 1
            state.pending_class_id = None
            state.pending_count = 0

            max_hold = max(1, int(cfg.max_low_conf_hold))
            if (
                state.committed_class_id is not None
                and not state.committed_is_low_conf
                and state.low_conf_streak < max_hold
            ):
                # Temporarily hold previous valid label marked as stale
                out_id = state.committed_class_id
                out_label = state.committed_label or spec.id_to_label.get(out_id, str(out_id))
                out_conf = float(ema[out_id])
                is_low_conf = False
                is_stale = True
            else:
                # Transition explicitly to LOW_CONFIDENCE (NOT NONE)
                state.committed_class_id = None
                state.committed_label = LOW_CONFIDENCE_LABEL
                state.committed_is_low_conf = True
                out_id = None
                out_label = LOW_CONFIDENCE_LABEL
                out_conf = cand_conf
                is_low_conf = True
                is_stale = False
        else:
            state.low_conf_streak = 0

            # First valid prediction commits immediately
            if state.committed_class_id is None or state.committed_is_low_conf:
                state.committed_class_id = cand_id
                state.committed_label = cand_label
                state.committed_is_low_conf = False
                state.pending_class_id = None
                state.pending_count = 0
                out_id = cand_id
                out_label = cand_label
                out_conf = cand_conf
            elif cand_id == state.committed_class_id:
                state.pending_class_id = None
                state.pending_count = 0
                out_id = cand_id
                out_label = cand_label
                out_conf = cand_conf
            else:
                # 3. Hysteresis margin against currently committed class
                committed_prob = float(ema[state.committed_class_id])
                passes_hysteresis = (not cfg.hysteresis_enabled) or (
                    (cand_conf - committed_prob) >= cfg.hysteresis_margin
                )
                if not passes_hysteresis:
                    state.pending_class_id = None
                    state.pending_count = 0
                    out_id = state.committed_class_id
                    out_label = state.committed_label or spec.id_to_label.get(out_id, str(out_id))
                    out_conf = committed_prob
                else:
                    # 4. Temporal debounce (consecutive predictions required to switch)
                    required_steps = max(1, int(cfg.debounce_steps)) if cfg.debounce_enabled else 1
                    if state.pending_class_id == cand_id:
                        state.pending_count += 1
                    else:
                        state.pending_class_id = cand_id
                        state.pending_count = 1

                    if state.pending_count >= required_steps:
                        state.committed_class_id = cand_id
                        state.committed_label = cand_label
                        state.committed_is_low_conf = False
                        state.pending_class_id = None
                        state.pending_count = 0
                        out_id = cand_id
                        out_label = cand_label
                        out_conf = cand_conf
                    else:
                        out_id = state.committed_class_id
                        out_label = state.committed_label or spec.id_to_label.get(
                            out_id, str(out_id)
                        )
                        out_conf = committed_prob

        raw_payload: dict[str, Any] = {
            "class_id": raw_id,
            "label": raw_label,
            "confidence": round(raw_conf, 6),
        }
        if include_raw_probs:
            raw_payload["probs"] = [round(float(v), 6) for v in probs.tolist()]

        smoothed_payload: dict[str, Any] = {
            "class_id": out_id,
            "label": out_label,
            "confidence": round(out_conf, 6),
            "is_low_confidence": is_low_conf,
            "is_stale": is_stale,
        }

        return {
            "raw": raw_payload,
            "smoothed": smoothed_payload,
        }
