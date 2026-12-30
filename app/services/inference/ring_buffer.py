from __future__ import annotations

import numpy as np


class LandmarkRingBuffer:
    """Fixed-capacity circular buffer for a single WS session & model.

    Memory stays constant O(capacity * num_landmarks * 4) regardless of video length.
    """

    def __init__(self, capacity: int = 64, num_landmarks: int = 33) -> None:
        if capacity <= 0:
            raise ValueError("capacity must be > 0")
        self._capacity = capacity
        self._num_landmarks = num_landmarks
        self._landmarks = np.full((capacity, num_landmarks, 4), np.nan, dtype=np.float32)
        self._timestamps = np.zeros(capacity, dtype=np.float64)
        self._frame_indices = np.zeros(capacity, dtype=np.int64)
        self._source_frame_indices = np.zeros(capacity, dtype=np.int64)
        self._write_pos = 0
        self._count = 0
        self._total_pushed = 0

    @property
    def capacity(self) -> int:
        return self._capacity

    @property
    def count(self) -> int:
        return self._count

    @property
    def total_pushed(self) -> int:
        return self._total_pushed

    @property
    def is_full(self) -> bool:
        return self._count >= self._capacity

    def reset(self) -> None:
        self._landmarks.fill(np.nan)
        self._timestamps.fill(0.0)
        self._frame_indices.fill(0)
        self._source_frame_indices.fill(0)
        self._write_pos = 0
        self._count = 0
        self._total_pushed = 0

    def push(
        self,
        *,
        frame_index: int,
        source_frame_index: int,
        timestamp_ms: float,
        world_landmarks: list[list[float | None]] | np.ndarray | None,
    ) -> None:
        idx = self._write_pos
        if world_landmarks is None:
            self._landmarks[idx].fill(np.nan)
        else:
            arr = np.asarray(world_landmarks, dtype=np.float32)
            if arr.shape != (self._num_landmarks, 4):
                raise ValueError(
                    f"Expected landmarks shape ({self._num_landmarks}, 4), got {arr.shape}"
                )
            self._landmarks[idx] = arr

        self._timestamps[idx] = float(timestamp_ms)
        self._frame_indices[idx] = int(frame_index)
        self._source_frame_indices[idx] = int(source_frame_index)
        self._write_pos = (idx + 1) % self._capacity
        if self._count < self._capacity:
            self._count += 1
        self._total_pushed += 1

    def snapshot(self) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
        """Return ordered chronological copy: (landmarks, timestamps_ms, frame_indices, source_indices)."""
        if self._count == 0:
            return (
                np.empty((0, self._num_landmarks, 4), dtype=np.float32),
                np.empty((0,), dtype=np.float64),
                np.empty((0,), dtype=np.int64),
                np.empty((0,), dtype=np.int64),
            )
        if self._count < self._capacity:
            sl = slice(0, self._count)
            return (
                self._landmarks[sl].copy(),
                self._timestamps[sl].copy(),
                self._frame_indices[sl].copy(),
                self._source_frame_indices[sl].copy(),
            )
        start = self._write_pos
        order = (np.arange(self._capacity) + start) % self._capacity
        return (
            self._landmarks[order].copy(),
            self._timestamps[order].copy(),
            self._frame_indices[order].copy(),
            self._source_frame_indices[order].copy(),
        )
