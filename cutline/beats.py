"""Offline beat, onset, speech-segment and pause mapping from the voiceover.

Everything here runs locally with ffmpeg + numpy. No network, no model download.
Beats are onset peaks in the audio energy/spectral-flux envelope. Speech
segments and pauses come from the RMS envelope and are the best snap targets
for scene cuts in a narrated film.
"""

import json
import math
from pathlib import Path

import numpy as np

from .errors import InputError, StateError
from .model import now_iso
from .store import project_lock, write_json

HOP_MS = 10
MIN_BEAT_GAP_MS = 180


def _empty():
    return {
        "version": 1,
        "engine": "energy+spectral-flux",
        "audio": None,
        "duration_ms": 0,
        "created_at": None,
        "tempo_bpm": None,
        "beats": [],
        "speech_segments": [],
        "pauses": [],
    }


def load_beats(project):
    if hasattr(project, "meta"):
        path = project.meta / "beats.json"
    else:
        path = Path(project) / ".cutline" / "beats.json"
    if not path.is_file():
        return _empty()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise StateError(f"Cannot read beats file {path}: {exc}") from exc
    if not isinstance(data, dict) or not isinstance(data.get("beats"), list):
        raise StateError(f"Beats file {path} is malformed (missing beats list)")
    data.setdefault("speech_segments", [])
    data.setdefault("pauses", [])
    return data


def save_beats(project, data):
    payload = (json.dumps(data, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
    with project_lock(project):
        write_json(project.meta / "beats.json", data)
    return data


def _moving_average(values, width):
    if width <= 1 or len(values) == 0:
        return values
    kernel = np.ones(width, dtype=np.float64) / width
    return np.convolve(values, kernel, mode="same")


def _segments_from_mask(mask, times_ms, min_len_ms=120, close_gap_ms=180):
    """Turn a boolean frame mask into [(start_ms, end_ms)] segments."""
    runs = []
    start = None
    for i, flag in enumerate(mask):
        if flag and start is None:
            start = i
        elif not flag and start is not None:
            runs.append([start, i - 1])
            start = None
    if start is not None:
        runs.append([start, len(mask) - 1])
    if not runs:
        return []
    # Close short gaps (breaths inside a phrase).
    merged = [runs[0]]
    for a, b in runs[1:]:
        gap = times_ms[a] - times_ms[merged[-1][1]]
        if gap <= close_gap_ms:
            merged[-1][1] = b
        else:
            merged.append([a, b])
    out = []
    for a, b in merged:
        s = int(max(0, round(times_ms[a])))
        e = int(max(s, round(times_ms[b] + HOP_MS)))
        if e - s >= min_len_ms:
            out.append({"start_ms": s, "end_ms": e})
    return out


def _estimate_tempo(onset_env, step_ms=HOP_MS):
    x = onset_env - float(np.mean(onset_env))
    if len(x) < 100 or not np.any(x):
        return None
    energy = float(np.sum(x * x))
    if energy <= 1e-12:
        return None
    best_lag, best_val = None, 0.0
    lo = int(round(300 / step_ms))   # 200 bpm
    hi = int(round(1000 / step_ms))  # 60 bpm
    for lag in range(lo, min(hi, len(x) - 1)):
        val = float(np.sum(x[:-lag] * x[lag:]))
        if val > best_val:
            best_val, best_lag = val, lag
    if best_lag is None:
        return None
    strength = best_val / energy
    if strength < 0.05:
        return None
    return round(60000.0 / (best_lag * step_ms), 1)


def analyze_samples(samples, sample_rate=16000, duration_ms=None):
    """Analyze mono float32 PCM. Returns the beats document (without audio)."""
    samples = np.asarray(samples, dtype=np.float32).reshape(-1)
    if samples.size == 0:
        raise InputError("Decoded audio is empty; cannot analyze beats")
    hop = int(round(sample_rate * HOP_MS / 1000))
    win = 512
    if samples.size < win:
        samples = np.pad(samples, (0, win - samples.size))
    count = 1 + (samples.size - win) // hop
    idx = np.arange(win)[None, :] + hop * np.arange(count)[:, None]
    frames = samples[idx].astype(np.float64)
    times_ms = (np.arange(count) * hop + win / 2.0) / sample_rate * 1000.0

    # RMS energy (smoothed) and relative loudness in dB.
    rms = np.sqrt(np.mean(frames * frames, axis=1) + 1e-12)
    rms_db = 20.0 * np.log10(rms + 1e-9)
    peak_rms = float(np.max(rms))
    med_rms = float(np.median(rms))

    # Spectral flux onset strength.
    window = np.hanning(win)
    mag = np.abs(np.fft.rfft(frames * window[None, :], axis=1))
    mag = np.log1p(mag * 8.0)
    flux = np.zeros(count, dtype=np.float64)
    if count > 1:
        flux[1:] = np.sum(np.maximum(0.0, mag[1:] - mag[:-1]), axis=1)
    flux = _moving_average(flux, 3)
    rms_norm = rms / (peak_rms + 1e-9)
    flux_norm = flux / (float(np.max(flux)) + 1e-9)
    env = 0.65 * flux_norm + 0.35 * np.maximum(0.0, np.diff(rms_norm, prepend=rms_norm[0])) * 4.0
    env = _moving_average(env, 3)

    # Speech mask from RMS: active when above an adaptive floor.
    floor = max(med_rms * 1.8, peak_rms * 0.05, 1e-4)
    speech_raw = _moving_average(rms, 3) > floor
    speech_segments = _segments_from_mask(speech_raw, times_ms, min_len_ms=120, close_gap_ms=220)
    pauses = []
    prev_end = 0
    for seg in speech_segments:
        if seg["start_ms"] - prev_end >= 150:
            pauses.append({"start_ms": prev_end, "end_ms": seg["start_ms"], "duration_ms": seg["start_ms"] - prev_end})
        prev_end = seg["end_ms"]
    total_ms = int(round(duration_ms)) if duration_ms is not None else int(round(samples.size / sample_rate * 1000))
    if total_ms - prev_end >= 150:
        pauses.append({"start_ms": prev_end, "end_ms": total_ms, "duration_ms": total_ms - prev_end})

    # Peak picking: local maxima above an adaptive threshold, min spacing.
    env_med = float(np.median(env))
    env_std = float(np.std(env))
    threshold = env_med + max(0.35 * env_std, 0.035)
    raw_peaks = []
    for i in range(1, count - 1):
        if env[i] >= env[i - 1] and env[i] > env[i + 1] and env[i] >= threshold:
            raw_peaks.append((float(env[i]), i))
    raw_peaks.sort(reverse=True)
    gap_frames = int(round(MIN_BEAT_GAP_MS / HOP_MS))
    chosen = []
    for strength, i in raw_peaks:
        if all(abs(i - j) >= gap_frames for _, j in chosen):
            chosen.append((strength, i))
        if len(chosen) >= 600:
            break
    chosen.sort(key=lambda pair: pair[1])
    max_strength = max((s for s, _ in chosen), default=1.0) or 1.0
    beats = []
    speech_starts = [s["start_ms"] for s in speech_segments]
    for n, (strength, i) in enumerate(chosen, 1):
        t = int(round(times_ms[i]))
        if any(s["start_ms"] - 20 <= t <= s["end_ms"] + 20 for s in speech_segments):
            in_speech = True
        else:
            in_speech = False
        beats.append({
            "id": f"b{n:04d}",
            "time_ms": t,
            "strength": round(float(strength) / max_strength, 3),
            "in_speech": in_speech,
        })

    return {
        "version": 1,
        "engine": "energy+spectral-flux",
        "audio": None,
        "duration_ms": total_ms,
        "created_at": now_iso(),
        "tempo_bpm": _estimate_tempo(env),
        "analysis": {"hop_ms": HOP_MS, "window": win, "sample_rate": sample_rate},
        "beats": beats,
        "speech_segments": speech_segments,
        "pauses": pauses,
    }


def extract_beats(project, audio_path=None):
    data = project.load_project()
    path = None
    if audio_path:
        cand = Path(audio_path).expanduser()
        path = cand if cand.is_absolute() else (project.root / cand if (project.root / cand).is_file() else cand.resolve())
    elif data.get("audio"):
        path = project.root / data["audio"]
    if path is None or not Path(path).is_file():
        raise InputError("No audio file to analyze. Pass AUDIO or adopt the project with --audio.")
    from .media import decode_audio, probe_audio
    probe = probe_audio(path)
    samples = decode_audio(path, 16000)
    result = analyze_samples(samples, 16000, duration_ms=probe["duration_ms"])
    try:
        rel = Path(path).resolve().relative_to(project.root).as_posix()
    except ValueError:
        rel = str(Path(path).resolve())
    result["audio"] = {"file": rel, "duration_ms": probe["duration_ms"]}
    save_beats(project, result)
    return result


def nearest_beat(beats, ms):
    if not beats:
        return None
    best = min(beats, key=lambda b: (abs(b["time_ms"] - int(ms)), b["time_ms"]))
    return {**best, "delta_ms": int(best["time_ms"]) - int(ms)}


def resolve_beat(beats_data, selector):
    """Resolve a 1-based beat number or beat id (b0003) to a beat record."""
    beats = beats_data.get("beats") or []
    if not beats:
        raise InputError("No beats found. Run `cutline beats extract` first.")
    raw = str(selector).strip()
    if raw.startswith("b"):
        for beat in beats:
            if beat.get("id") == raw:
                return beat
        raise InputError(f"Beat id not found: {selector}")
    try:
        n = int(raw)
    except ValueError as exc:
        raise InputError(f"Beat must be a 1-based number or b0001-style id, got {selector!r}") from exc
    if n < 1 or n > len(beats):
        raise InputError(f"Beat {n} does not exist (have {len(beats)} beats)")
    return beats[n - 1]


def beats_in_range(beats_data, start_ms=0, end_ms=None):
    beats = beats_data.get("beats") or []
    return [b for b in beats if b["time_ms"] >= start_ms and (end_ms is None or b["time_ms"] < end_ms)]
