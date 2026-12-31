"""Cắt chuỗi nhãn từng frame thành động tác, bản online của `segments()` trong notebook train."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

MIN_SEGMENT_FRAMES = 6
BOUNDARY_THRESHOLD = 0.5
MIN_FRAMES_BETWEEN_BOUNDARY_CUTS = 12


@dataclass(frozen=True)
class FrameOutput:
    frame_index: int
    class_id: int  # 0 = NONE
    side_id: int
    boundary: float
    confidence: float


@dataclass(frozen=True)
class SegmentEvent:
    kind: Literal["start", "end"]
    class_id: int
    side_id: int
    start_frame: int
    end_frame: int
    confidence: float


class OnlineSegmenter:
    """Trạng thái cho một nhóm (tấn, tay hoặc đá).

    Đỉnh ranh giới cần biết điểm số của frame kế tiếp nên mỗi frame được xử lý trễ 1 frame.
    Đoạn được công bố ("start") khi đủ `MIN_SEGMENT_FRAMES`; đoạn ngắn hơn bị bỏ.
    """

    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self._pending: FrameOutput | None = None
        self._previous: FrameOutput | None = None
        self._position = 0
        self._last_cut = 0
        self._clear_segment()

    def _clear_segment(self) -> None:
        self._class_id = 0
        self._side_id = 0
        self._start_frame = 0
        self._end_frame = 0
        self._length = 0
        self._confidence_sum = 0.0

    def push(self, frame: FrameOutput) -> list[SegmentEvent]:
        events = [] if self._pending is None else self._consume(self._pending, frame.boundary)
        self._pending = frame
        return events

    def finish(self) -> list[SegmentEvent]:
        """Xử lý frame còn treo và đóng đoạn đang mở (hết video)."""
        events = [] if self._pending is None else self._consume(self._pending, None)
        events += self._close()
        self.reset()
        return events

    def _consume(self, frame: FrameOutput, next_boundary: float | None) -> list[SegmentEvent]:
        events: list[SegmentEvent] = []
        previous = self._previous
        if previous is not None:
            is_peak = (
                next_boundary is not None
                and frame.boundary > BOUNDARY_THRESHOLD
                and frame.boundary >= previous.boundary
                and frame.boundary >= next_boundary
            )
            changed = (frame.class_id, frame.side_id) != (previous.class_id, previous.side_id)
            if changed or (is_peak and self._position - self._last_cut >= MIN_FRAMES_BETWEEN_BOUNDARY_CUTS):
                events += self._close()
                self._last_cut = self._position

        if self._length == 0:
            self._class_id, self._side_id = frame.class_id, frame.side_id
            self._start_frame = frame.frame_index
        self._end_frame = frame.frame_index
        self._length += 1
        self._confidence_sum += frame.confidence
        if self._class_id and self._length == MIN_SEGMENT_FRAMES:
            events.append(self._event("start"))

        self._previous = frame
        self._position += 1
        return events

    def _event(self, kind: Literal["start", "end"]) -> SegmentEvent:
        return SegmentEvent(
            kind=kind,
            class_id=self._class_id,
            side_id=self._side_id,
            start_frame=self._start_frame,
            end_frame=self._end_frame,
            confidence=self._confidence_sum / self._length,
        )

    def _close(self) -> list[SegmentEvent]:
        events = []
        if self._class_id and self._length >= MIN_SEGMENT_FRAMES:
            events.append(self._event("end"))
        self._clear_segment()
        return events
