"""Time helpers. All internal times are integer milliseconds.

Review annotations keep exact milliseconds. The player clock display
(`fmt_time`) still rounds to 0.1 s for quick reading, while `fmt_time_exact`
shows mm:ss.mmm. Frame math uses the project's fps and round-half-up so
30 fps frame N maps to round(N * 1000 / 30) ms.
"""

import math
import re

from .errors import InputError

_TIME_RE = re.compile(r"^\s*(?:(\d+):)?(\d+):(\d+(?:\.\d+)?)\s*$|^\s*(\d+(?:\.\d+)?)s?\s*$")


def parse_time(value, *, field="time"):
    """Parse seconds, 'MM:SS.s', or 'HH:MM:SS.s' into integer ms."""
    if isinstance(value, bool):
        raise InputError(f"{field} must be a time value, got boolean")
    if isinstance(value, (int, float)):
        if not math.isfinite(value) or value < 0:
            raise InputError(f"{field} must be a non-negative time, got {value!r}")
        return int(round(float(value) * 1000))
    if not isinstance(value, str):
        raise InputError(f"{field} must be a time string or number")
    m = _TIME_RE.match(value)
    if not m:
        raise InputError(f"Invalid {field}: {value!r}. Use seconds (63.4), MM:SS.s, or HH:MM:SS.s.")
    if m.group(4) is not None:
        seconds = float(m.group(4))
    else:
        hours = int(m.group(1) or 0)
        minutes = int(m.group(2))
        secs = float(m.group(3))
        if minutes >= 60 or secs >= 60:
            raise InputError(f"Invalid {field}: {value!r} (minutes and seconds must be below 60)")
        seconds = hours * 3600 + minutes * 60 + secs
    ms = int(round(seconds * 1000))
    if ms < 0:
        raise InputError(f"{field} cannot be negative")
    return ms


def quantize_ms(ms, step_ms=100):
    """Round milliseconds to the nearest step (half up)."""
    if step_ms <= 0:
        raise ValueError("step_ms must be positive")
    return ((int(ms) + step_ms // 2) // step_ms) * step_ms


def seconds_str(ms, digits=3):
    """Fixed-point seconds without a trailing unit, for CLI/API."""
    return f"{int(ms) / 1000:.{digits}f}"


def fmt_time(ms, digits=1):
    """Human clock, e.g. 01:03.4 (minutes:seconds.tenths)."""
    if ms is None:
        return "--:--.-"
    ms = max(0, int(ms))
    # Match quantize_ms: round half up to the nearest 0.1 s.
    tenths = (ms + 50) // 100
    minutes, rem = divmod(tenths, 600)
    secs, tenth = divmod(rem, 10)
    if digits == 1:
        return f"{minutes:02d}:{secs:02d}.{tenth}"
    millis = ms % 1000
    minutes, rem = divmod(ms // 1000, 60)
    return f"{minutes:02d}:{rem:02d}.{millis:03d}"


def srt_timestamp(ms):
    ms = max(0, int(round(ms)))
    hours, rem = divmod(ms, 3_600_000)
    minutes, rem = divmod(rem, 60_000)
    secs, millis = divmod(rem, 1000)
    return f"{hours:02d}:{minutes:02d}:{secs:02d},{millis:03d}"


def vtt_timestamp(ms):
    return srt_timestamp(ms).replace(",", ".")


def ms_to_frame(ms, fps):
    """Nearest frame (half up) for a millisecond time."""
    if fps <= 0:
        raise InputError("fps must be positive")
    return int(math.floor((ms * fps) / 1000 + 0.5))


def frame_to_ms(frame, fps):
    if frame < 0:
        raise InputError("frame cannot be negative")
    return int(math.floor((frame * 1000) / fps + 0.5))


def clamp_ms(ms, duration_ms):
    return max(0, min(int(ms), max(0, int(duration_ms))))


def format_seconds_short(ms):
    """Compact JSON-friendly seconds, e.g. 63.4."""
    val = round(int(ms) / 1000, 3)
    if val == int(val):
        return f"{int(val)}"
    return f"{val:.3f}".rstrip("0").rstrip(".")
