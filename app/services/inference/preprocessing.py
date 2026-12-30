from __future__ import annotations

import numpy as np

from app.services.inference.runtime_base import ModelMetadata

NUM_LM = 33
NUM_ALL_CHANNELS = 10
DEFAULT_TARGET_T = 64

# Exact parent topology from labs/train/train_v4.ipynb (Section 11, line 1045)
MP_PARENT: dict[int, int] = {
    0: 11,
    1: 0,
    2: 1,
    3: 2,
    4: 0,
    5: 4,
    6: 5,
    7: 3,
    8: 6,
    9: 0,
    10: 0,
    11: 23,
    12: 24,
    13: 11,
    15: 13,
    17: 15,
    19: 15,
    21: 15,
    14: 12,
    16: 14,
    18: 16,
    20: 16,
    22: 16,
    23: 23,
    24: 24,
    25: 23,
    27: 25,
    29: 27,
    31: 27,
    26: 24,
    28: 26,
    30: 28,
    32: 28,
}
PARENT_INDICES = np.array([MP_PARENT[i] for i in range(NUM_LM)], dtype=np.int64)


def repair_timestamps(timestamps_ms: np.ndarray | None, length: int) -> tuple[np.ndarray, bool]:
    """Ensure strictly increasing finite timestamps matching train_v4.ipynb Section 07-08."""
    if timestamps_ms is None:
        return np.arange(length, dtype=np.float64) * (1000.0 / 30.0), False

    ts = np.asarray(timestamps_ms, dtype=np.float64).copy()
    if len(ts) != length:
        raise ValueError(f"Expected {length} timestamps, got {len(ts)}")

    repaired = False
    if length > 1 and (not np.all(np.isfinite(ts)) or not np.all(np.diff(ts) > 0)):
        pos_dt = np.diff(ts)
        valid_dt = pos_dt[np.isfinite(pos_dt) & (pos_dt > 0)]
        step = float(np.median(valid_dt)) if len(valid_dt) > 0 else 33.3333
        ts[0] = ts[0] if np.isfinite(ts[0]) else 0.0
        for t in range(1, length):
            if not np.isfinite(ts[t]) or ts[t] <= ts[t - 1]:
                ts[t] = ts[t - 1] + step
        repaired = True
    elif length == 1 and not np.isfinite(ts[0]):
        ts[0] = 0.0
        repaired = True

    return ts, repaired


def interp_short_gaps(y: np.ndarray, ts: np.ndarray, valid: np.ndarray, max_gap: int = 6) -> np.ndarray:
    """Linearly interpolate interior NaN/low-vis gaps up to max_gap frames."""
    out = y.copy()
    if valid.all() or int(valid.sum()) < 2:
        return out
    iv = np.interp(ts, ts[valid], out[valid])
    i = 0
    total = len(out)
    while i < total:
        if not valid[i]:
            start = i
            while i < total and not valid[i]:
                i += 1
            if start > 0 and i < total and (i - start) <= max_gap:
                out[start:i] = iv[start:i]
        else:
            i += 1
    return out


def savgol_5_2_numpy(arr: np.ndarray) -> np.ndarray:
    """Pure-NumPy Savitzky-Golay filter (window_length=5, polyorder=2, mode='interp', axis=0).

    Matches scipy.signal.savgol_filter(arr, 5, 2, axis=0, mode='interp') to float32 precision
    without requiring SciPy as a production dependency.
    """
    arr64 = np.asarray(arr, dtype=np.float64)
    length = arr64.shape[0]
    if length < 5:
        return arr64.astype(np.float32)

    out = np.empty_like(arr64)

    # Interior points: [-3, 12, 17, 12, -3] / 35
    out[2:-2] = (
        -3.0 * arr64[0:-4]
        + 12.0 * arr64[1:-3]
        + 17.0 * arr64[2:-2]
        + 12.0 * arr64[3:-1]
        - 3.0 * arr64[4:]
    ) / 35.0

    # Left boundary quadratic polynomial fit (mode="interp") on first 5 samples
    out[0] = (
        31.0 * arr64[0]
        + 9.0 * arr64[1]
        - 3.0 * arr64[2]
        - 5.0 * arr64[3]
        + 3.0 * arr64[4]
    ) / 35.0
    out[1] = (
        9.0 * arr64[0]
        + 13.0 * arr64[1]
        + 12.0 * arr64[2]
        + 6.0 * arr64[3]
        - 5.0 * arr64[4]
    ) / 35.0

    # Right boundary symmetric quadratic polynomial fit on last 5 samples
    out[-2] = (
        -5.0 * arr64[-5]
        + 6.0 * arr64[-4]
        + 12.0 * arr64[-3]
        + 13.0 * arr64[-2]
        + 9.0 * arr64[-1]
    ) / 35.0
    out[-1] = (
        3.0 * arr64[-5]
        - 5.0 * arr64[-4]
        - 3.0 * arr64[-3]
        + 9.0 * arr64[-2]
        + 31.0 * arr64[-1]
    ) / 35.0

    return out.astype(np.float32)


def resample_linear(arr: np.ndarray, t_src: np.ndarray, t_dst: np.ndarray) -> np.ndarray:
    """Linear temporal resampling matching train_v4.ipynb line 1085."""
    idx = np.clip(np.searchsorted(t_src, t_dst, side="right") - 1, 0, len(t_src) - 2)
    denom = np.maximum(t_src[idx + 1] - t_src[idx], 1e-8)
    w = ((t_dst - t_src[idx]) / denom).astype(np.float32)
    w = w.reshape((len(t_dst),) + (1,) * (arr.ndim - 1))
    return arr[idx] * (1.0 - w) + arr[idx + 1] * w


def compute_bone_vel(xyz: np.ndarray, dt_sec: float) -> tuple[np.ndarray, np.ndarray]:
    """Compute bone vectors and temporal velocity matching train_v4.ipynb line 1091."""
    bone = xyz - xyz[:, PARENT_INDICES, :]
    vel = np.zeros_like(xyz, dtype=np.float32)
    if len(xyz) > 1:
        vel[1:] = (xyz[1:] - xyz[:-1]) / max(float(dt_sec), 1e-3)
        vel[0] = vel[1]
    return bone.astype(np.float32), vel


def clean_landmarks_window(
    raw_lm: np.ndarray,
    timestamps_ms: np.ndarray | None = None,
    *,
    max_interp_gap: int = 6,
    low_vis_thr: float = 0.2,
    apply_smoothing: bool = True,
) -> tuple[np.ndarray, np.ndarray, float]:
    """Clean a raw (T, 33, 4) landmark window matching train_v4.ipynb Section 07-08.

    Returns (cleaned_lm, repaired_timestamps_ms, missing_ratio).
    """
    lm = np.asarray(raw_lm, dtype=np.float32).copy()
    if lm.ndim != 3 or lm.shape[1:] != (NUM_LM, 4) or len(lm) == 0:
        raise ValueError(f"Expected shape (T>0, {NUM_LM}, 4), got {lm.shape}")

    length = len(lm)
    ts, _ = repair_timestamps(timestamps_ms, length)

    vis = np.where(np.isfinite(lm[:, :, 3]), np.clip(lm[:, :, 3], 0.0, 1.0), 0.0).astype(np.float32)
    xyz = np.where(np.isfinite(lm[:, :, :3]), lm[:, :, :3], np.nan).astype(np.float32)

    vis_cutoff = low_vis_thr * 0.5
    for j in range(NUM_LM):
        valid_j = np.isfinite(xyz[:, j, :]).all(axis=1) & (vis[:, j] >= vis_cutoff)
        if not valid_j.all():
            for c in range(3):
                xyz[:, j, c] = interp_short_gaps(xyz[:, j, c], ts, valid_j, max_interp_gap)

    if apply_smoothing and length >= 5:
        if np.isfinite(xyz).all():
            xyz = savgol_5_2_numpy(xyz)
        else:
            for j in range(NUM_LM):
                if np.isfinite(xyz[:, j, :]).all():
                    xyz[:, j, :] = savgol_5_2_numpy(xyz[:, j, :])

    missing_ratio = float((~np.isfinite(xyz).all(axis=2)).mean())
    lm[:, :, :3] = xyz
    lm[:, :, 3] = vis
    return lm, ts, missing_ratio


def preprocess_sequence(
    raw_lm: np.ndarray,
    timestamps_ms: np.ndarray | None = None,
    target_t: int = DEFAULT_TARGET_T,
) -> tuple[np.ndarray, np.ndarray, float]:
    """Exact port of preprocess_sequence() from labs/train/train_v4.ipynb line 1099.

    Takes cleaned or raw (T, 33, 4) world landmarks and returns:
      - feat: float32 array of shape (10, target_t, 33)
      - t_mask: float32 array of shape (target_t,)
      - dur_sec: float duration in seconds
    """
    lm = np.asarray(raw_lm, dtype=np.float32)
    if lm.ndim != 3 or lm.shape[1:] != (NUM_LM, 4) or len(lm) == 0:
        raise ValueError(f"Expected shape (T>0, {NUM_LM}, 4), got {lm.shape}")

    length = len(lm)
    ts = (
        np.asarray(timestamps_ms, dtype=np.float64)
        if timestamps_ms is not None
        else np.arange(length, dtype=np.float64) * (1000.0 / 30.0)
    )

    vis = np.where(np.isfinite(lm[:, :, 3]), np.clip(lm[:, :, 3], 0.0, 1.0), 0.0).astype(np.float32)
    xyz = np.nan_to_num(lm[:, :, :3], nan=0.0, posinf=0.0, neginf=0.0).astype(np.float32)
    vis[~np.isfinite(lm[:, :, :3]).all(axis=2)] = 0.0

    # Hip centering + torso length scaling
    xyz = xyz - 0.5 * (xyz[:, 23:24, :] + xyz[:, 24:25, :])
    torso = 0.5 * (
        np.linalg.norm(xyz[:, 11] - xyz[:, 23], axis=-1)
        + np.linalg.norm(xyz[:, 12] - xyz[:, 24], axis=-1)
    )
    valid_torso = torso[torso > 1e-4]
    scale = max(float(np.median(valid_torso)) if len(valid_torso) > 0 else 1.0, 1e-4)
    xyz = xyz / scale

    dur_sec = (
        float(max((ts[-1] - ts[0]) / 1000.0, 1.0 / 30.0)) if length > 1 else (1.0 / 30.0)
    )
    t_mask = np.ones(target_t, dtype=np.float32)
    if length == 1:
        xyz_r = np.repeat(xyz, target_t, axis=0)
        vis_r = np.repeat(vis, target_t, axis=0)
        t_mask[1:] = 0.0
    elif length == target_t:
        xyz_r, vis_r = xyz, vis
    else:
        if np.all(np.diff(ts) > 0):
            t_src = (ts - ts[0]) / max(ts[-1] - ts[0], 1e-6)
        else:
            t_src = np.linspace(0.0, 1.0, length)
        t_dst = np.linspace(0.0, 1.0, target_t)
        xyz_r = resample_linear(xyz, t_src, t_dst)
        vis_r = resample_linear(vis, t_src, t_dst)

    bone, vel = compute_bone_vel(xyz_r.astype(np.float32), dur_sec / max(target_t - 1, 1))
    feat = np.concatenate([xyz_r, vis_r[:, :, None], bone, vel], axis=-1).astype(np.float32)
    return np.transpose(feat, (2, 0, 1)), t_mask, dur_sec


def normalize_features(feat: np.ndarray, mean: np.ndarray, std: np.ndarray) -> np.ndarray:
    """Z-score normalize (10, T, 33) features using model norm_stats."""
    num_c = feat.shape[0]
    m = np.asarray(mean, dtype=np.float32).reshape(num_c, 1, 1)
    s = np.maximum(np.asarray(std, dtype=np.float32).reshape(num_c, 1, 1), 1e-6)
    return ((feat - m) / s).astype(np.float32)


def preprocess_window_for_model(
    raw_lm: np.ndarray,
    timestamps_ms: np.ndarray | None,
    metadata: ModelMetadata,
    *,
    apply_cleaning: bool = True,
) -> tuple[np.ndarray, float]:
    """Full end-to-end preprocessing for a single sliding window -> (1, C, T, 33) float32."""
    if apply_cleaning:
        cleaned_lm, repaired_ts, missing_ratio = clean_landmarks_window(
            raw_lm,
            timestamps_ms,
            max_interp_gap=metadata.max_interp_gap,
            low_vis_thr=metadata.low_vis_thr,
            apply_smoothing=metadata.apply_smoothing,
        )
    else:
        cleaned_lm = np.asarray(raw_lm, dtype=np.float32)
        repaired_ts, _ = repair_timestamps(timestamps_ms, len(cleaned_lm))
        missing_ratio = float((~np.isfinite(cleaned_lm[:, :, :3]).all(axis=2)).mean())

    feat, _, _ = preprocess_sequence(
        cleaned_lm,
        timestamps_ms=repaired_ts,
        target_t=metadata.window_size,
    )
    norm_feat = normalize_features(feat, metadata.norm_stats.mean, metadata.norm_stats.std)
    selected = norm_feat[list(metadata.channels)]
    batched = np.ascontiguousarray(selected[None, ...], dtype=np.float32)
    return batched, missing_ratio
