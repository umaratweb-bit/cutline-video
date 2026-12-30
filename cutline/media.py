"""Audio probing and decoding helpers built on ffmpeg/ffprobe."""

import json
import shutil
import subprocess
from pathlib import Path

import numpy as np

from .errors import InputError, MissingToolError


def require_tool(name):
    path = shutil.which(name)
    if not path:
        raise MissingToolError(f"{name} is not installed or not on PATH")
    return path


def probe_audio(path):
    """Return {duration_ms, sample_rate, channels, codec, size_bytes}."""
    path = Path(path)
    if not path.is_file():
        raise InputError(f"Audio file not found: {path}")
    ffprobe = require_tool("ffprobe")
    proc = subprocess.run(
        [ffprobe, "-v", "error", "-show_entries",
         "format=duration,size:stream=codec_name,sample_rate,channels",
         "-of", "json", str(path)],
        capture_output=True, text=True, timeout=30,
    )
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip().splitlines()[-3:]
        raise InputError(f"ffprobe could not read {path}: {' | '.join(detail)}")
    try:
        data = json.loads(proc.stdout)
        duration = float(data["format"]["duration"])
        stream = (data.get("streams") or [{}])[0]
    except (KeyError, ValueError, json.JSONDecodeError, IndexError) as exc:
        raise InputError(f"ffprobe returned unexpected output for {path}: {exc}") from exc
    return {
        "duration_ms": int(round(duration * 1000)),
        "sample_rate": int(stream.get("sample_rate") or 0),
        "channels": int(stream.get("channels") or 0),
        "codec": stream.get("codec_name"),
        "size_bytes": int(data["format"].get("size") or path.stat().st_size),
    }


def decode_audio(path, sample_rate=16000):
    """Decode any audio file to mono float32 PCM using ffmpeg."""
    ffmpeg = require_tool("ffmpeg")
    proc = subprocess.run(
        [ffmpeg, "-v", "error", "-i", str(path), "-f", "f32le", "-ac", "1",
         "-ar", str(sample_rate), "-"],
        capture_output=True, timeout=180,
    )
    if proc.returncode != 0:
        detail = (proc.stderr or b"").decode("utf-8", "replace").strip().splitlines()[-3:]
        raise InputError(f"ffmpeg could not decode {path}: {' | '.join(detail)}")
    samples = np.frombuffer(proc.stdout, dtype=np.float32)
    if samples.size == 0:
        raise InputError(f"Decoded audio is empty: {path}")
    return samples
