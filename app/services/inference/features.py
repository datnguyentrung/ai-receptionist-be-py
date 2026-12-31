"""Đặc trưng từng frame cho model Poomsae TCN.

Bản tăng dần (có trạng thái) của hàm `features()` trong notebook train. Đổi công thức
ở đây thì model sẽ nhận đầu vào khác lúc train; `tests/inference` kiểm hai bản khớp nhau.
"""

from __future__ import annotations

import math

import numpy as np

NUM_LANDMARKS = 33
FEATURE_DIM = 313
# Tỉ lệ cơ thể lấy trung vị các frame đầu (2 giây ở 30 FPS) rồi giữ cố định.
CALIBRATION_FRAMES = 60

_BODY = [0, *range(11, 33)]
# Dữ liệu train không có bàn tay: 2 x (21 x 3 toạ độ + 1 cờ "seen"), tất cả bằng 0.
_NO_HANDS = np.zeros(2 * (21 * 3 + 1), dtype=np.float32)


def _norm(v: np.ndarray) -> np.ndarray:
    return v / (np.linalg.norm(v, axis=-1, keepdims=True) + 1e-6)


def _dist(a: np.ndarray, b: np.ndarray) -> float:
    return np.linalg.norm(a - b)


def _angle(a: np.ndarray, b: np.ndarray, c: np.ndarray) -> float:
    return np.arccos(np.clip((_norm(a - b) * _norm(c - b)).sum(-1), -1, 1)) / math.pi


class FrameFeaturizer:
    """Một instance cho mỗi phiên; gọi `push` đúng thứ tự frame."""

    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self._joints = np.zeros((NUM_LANDMARKS, 3), dtype=np.float32)
        self._scale_samples: list[float] = []
        self._scale = 1.0
        self._prev_body: np.ndarray | None = None
        self._prev_yaw: np.ndarray | None = None

    def push(self, landmarks: np.ndarray | None) -> np.ndarray:
        """`landmarks`: (33, 4) world x, y, z, visibility; None khi không thấy người."""
        if landmarks is None:
            visibility = np.zeros(NUM_LANDMARKS, dtype=np.float32)
        else:
            visibility = np.nan_to_num(landmarks[:, 3])
            # Frame thiếu điểm thì giữ dáng hợp lệ gần nhất.
            if np.isfinite(landmarks[:, :3]).all():
                self._joints = landmarks[:, :3].astype(np.float32)

        j = self._joints - (self._joints[23] + self._joints[24]) / 2
        leg = _dist(j[23], j[25]) + _dist(j[25], j[27]) + _dist(j[24], j[26]) + _dist(j[26], j[28])
        if len(self._scale_samples) < CALIBRATION_FRAMES:
            torso = np.linalg.norm((j[11] + j[12]) / 2)
            self._scale_samples.append(leg / 2 + torso)
            self._scale = float(np.median(np.array(self._scale_samples, np.float32))) or 1.0

        yaw = np.arctan2(j[23, 2] - j[24, 2], j[23, 0] - j[24, 0])
        c, s = np.cos(yaw), np.sin(yaw)
        p = np.stack([c * j[:, 0] + s * j[:, 2], j[:, 1], -s * j[:, 0] + c * j[:, 2]], -1) / self._scale
        body = p[_BODY]
        velocity = body - (body if self._prev_body is None else self._prev_body)
        dyaw = yaw - (yaw if self._prev_yaw is None else self._prev_yaw)
        self._prev_body, self._prev_yaw = body, yaw

        half_leg = leg / 2 / self._scale
        foot = (_dist(p[29], p[31]) + _dist(p[30], p[32])) / 2 + 1e-3
        shoulders = (p[11] + p[12]) / 2
        geometry = [
            _angle(p[23], p[25], p[27]),
            _angle(p[24], p[26], p[28]),
            _angle(p[11], p[13], p[15]),
            _angle(p[12], p[14], p[16]),
            np.maximum(p[27, 1], p[28, 1]) / (half_leg + 1e-6),
            p[27, 0] - p[28, 0],
            p[27, 2] - p[28, 2],
            p[27, 1] - p[28, 1],
            _dist(p[27], p[28]) / foot / 4,
            p[15, 1] - p[11, 1],
            p[16, 1] - p[12, 1],
            _dist(p[15], p[16]),
            _dist(p[15], shoulders),
            _dist(p[16], shoulders),
            np.sin(yaw),
            np.cos(yaw),
            np.sin(dyaw) * 5,
            np.cos(dyaw),
        ]
        row = np.concatenate(
            [
                body.reshape(-1),
                visibility[_BODY],
                velocity.reshape(-1) * 10,
                np.array(geometry),
                _norm(p[31] - p[29]),
                _norm(p[32] - p[30]),
                _NO_HANDS,
            ]
        ).astype(np.float32)
        return np.clip(np.nan_to_num(row), -5, 5)
