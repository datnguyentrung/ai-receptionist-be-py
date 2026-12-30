from __future__ import annotations

from pathlib import Path

import numpy as np

from app.services.inference.model_registry import InferenceModelRegistry
from app.services.inference.preprocessing import preprocess_window_for_model

MODELS_DIR = Path(__file__).resolve().parents[2] / "labs" / "models"


def test_registry_loads_all_three_models_and_matches_io_contract() -> None:
    registry = InferenceModelRegistry(models_dir=MODELS_DIR, runtime_backend="onnx_cpu", warmup_iters=2)
    registry.initialize_all()
    try:
        model_ids = set(registry.list_model_ids())
        assert model_ids == {"E01_LSTM", "E03_Transformer", "E06_Hybrid_Joint_Bone"}

        rng = np.random.default_rng(0)
        raw = rng.normal(0.0, 0.25, size=(64, 33, 4)).astype(np.float32)
        raw[:, :, 3] = 0.9
        ts = np.arange(64, dtype=np.float64) * (1000.0 / 30.0)

        for model_id in sorted(model_ids):
            entry = registry.get_model(model_id)
            assert entry is not None
            assert entry.ready, f"{model_id} failed: {entry.load_error}"
            assert entry.runtime is not None

            meta = entry.metadata
            assert set(meta.heads.keys()) == {"arm", "stance", "kick"}
            assert meta.heads["arm"].num_classes == 16
            assert meta.heads["stance"].num_classes == 12
            assert meta.heads["kick"].num_classes == 4
            assert meta.heads["arm"].id_to_label[0] == "NONE"
            assert meta.heads["stance"].id_to_label[0] == "NONE"
            assert meta.heads["kick"].id_to_label[0] == "NONE"

            tensor, _ = preprocess_window_for_model(raw, ts, meta)
            assert tensor.shape == meta.input_shape
            out = entry.runtime.predict(tensor)
            assert out.inference_ms > 0
            assert out.logits_by_head["arm"].shape == (16,)
            assert out.logits_by_head["stance"].shape == (12,)
            assert out.logits_by_head["kick"].shape == (4,)
            for arr in out.logits_by_head.values():
                assert np.isfinite(arr).all()
    finally:
        registry.shutdown_all()
