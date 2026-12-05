"""Monotonic step timing in the correlated raw trace, without payloads or secrets."""

from contextlib import contextmanager
from time import perf_counter
from typing import Any


@contextmanager
def measure_step(step: str, **metadata: Any):
    # Lazy import avoids a cycle with the ADK lifecycle logger.
    from app.utils.ingestion_logger import write_raw_trace

    started = perf_counter()
    details = {"step": step, **metadata}
    write_raw_trace("[STEP START]", details)
    try:
        yield details
    except BaseException as exc:
        details["outcome"] = "cancelled" if type(exc).__name__ in {"CancelledError", "GeneratorExit"} else "error"
        details["errorType"] = type(exc).__name__
        raise
    else:
        details.setdefault("outcome", "success")
    finally:
        write_raw_trace(
            "[STEP END]", {**details, "durationMs": round((perf_counter() - started) * 1000, 3)}
        )
