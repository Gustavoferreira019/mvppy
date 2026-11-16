"""Timing helpers for camera footage without synthetic video frames."""

from statistics import median


def observed_fps(timestamps, fallback=20.0):
    """Estimate camera cadence from normal intervals, ignoring short outages."""
    intervals = [b - a for a, b in zip(timestamps, timestamps[1:]) if 0 < b - a <= 0.5]
    if not intervals:
        return float(fallback)
    return min(30.0, max(1.0, round(1.0 / median(intervals), 2)))


def missing_intervals(timestamps, fps):
    """Return real-time gaps that cannot be represented by received frames."""
    threshold = max(0.12, 2.5 / max(float(fps), 1.0))
    return [
        {"start_at": a, "end_at": b, "missing_seconds": round(b - a, 3)}
        for a, b in zip(timestamps, timestamps[1:]) if b - a > threshold
    ]
