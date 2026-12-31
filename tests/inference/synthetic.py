"""Khung xương 30 FPS tổng hợp: dáng đứng cộng chuyển động tuần hoàn và nhiễu."""

import numpy as np

_STANDING = {
    0: (0, -0.6, 0), 11: (0.18, -0.45, 0), 12: (-0.18, -0.45, 0), 13: (0.25, -0.2, 0),
    14: (-0.25, -0.2, 0), 15: (0.28, 0.02, 0), 16: (-0.28, 0.02, 0), 23: (0.1, 0, 0),
    24: (-0.1, 0, 0), 25: (0.12, 0.4, 0), 26: (-0.12, 0.4, 0), 27: (0.13, 0.8, 0),
    28: (-0.13, 0.8, 0), 29: (0.13, 0.85, 0.05), 30: (-0.13, 0.85, 0.05),
    31: (0.14, 0.86, -0.12), 32: (-0.14, 0.86, -0.12),
}


def make_pose(frames: int, seed: int = 0) -> np.ndarray:
    rng = np.random.default_rng(seed)
    base = np.zeros((33, 3))
    for index, point in _STANDING.items():
        base[index] = point
    t = np.arange(frames)[:, None, None] / 30
    wave = np.sin(2 * np.pi * rng.uniform(0.2, 1.2, (1, 33, 3)) * t + rng.uniform(0, 6, (1, 33, 3)))
    pose = np.zeros((frames, 33, 4), np.float32)
    pose[:, :, :3] = base + 0.12 * wave + rng.normal(0, 0.005, (frames, 33, 3))
    pose[:, :, 3] = 0.95
    return pose
