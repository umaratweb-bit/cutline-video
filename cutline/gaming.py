"""Cutline gaming: turn raw gameplay into a beat-synced, lit, sound-designed short.

The gaming plan (`.cutline/gaming.json`) is the source of truth. It holds:

  clips   ordered source ranges (src_in_ms..src_out_ms) with speed, grade,
          optional fade-to-black (`fade_out`) and blur-in (`blur_in_ms`)
  fx      lighting / camera effects anchored to source time, timeline time,
          a clip, or a music beat (flash, dip, dim, tint, vignette, spotlight,
          pulse, shake, zoom, glitchbars, crt)
  sfx     sound effects anchored the same way, with automatic transient
          alignment (onset lands one frame after the anchor)
  music   bed with gain, fades, looping and duck regions
  text    meme / pov / glitch / label / subtitle overlays

`gaming build` pre-cuts clips with ffmpeg (frame accurate, normalized to the
canvas), aligns SFX files so their first transient sits at 0, and writes a
HyperFrames composition (`index.html`) that Cutline can snapshot, inspect and
render. Anchors on source time stay in sync when cuts move.
"""

import copy
import hashlib
import html as html_lib
import json
import math
import os
import random
import re
import shutil
import subprocess
import urllib.parse
import urllib.request
import zlib
from pathlib import Path

import numpy as np

from . import beats as beats_mod
from . import managed as managed_mod
from .engine_tools import _hf_env, find_hyperframes
from .errors import (
    ConflictError, CutlineError, EngineError, InputError, MissingToolError,
    NotFoundError, StateError,
)
from .media import decode_audio, probe_audio, require_tool
from .model import now_iso, validate_project
from .project import Project
from .store import atomic_write_bytes, commit, write_json
from .timecode import fmt_time, parse_time
from .transcript import resolve_phrase, sentences_from_words

PKG_ROOT = Path(__file__).resolve().parents[1]
GAMING_SKILL_NAME = "cutline-gaming"
TEXT_STYLES = ("meme", "pov", "glitch", "label", "subtitle")
FX_TYPES = ("flash", "dip", "dim", "tint", "vignette", "spotlight", "pulse", "shake", "zoom", "glitchbars", "crt")
GRADE_NAMES = ("clean", "teal", "teal-orange", "cinematic", "vivid", "dark", "cold", "warm", "mono", "red")
DEFAULT_FPS = 60

ASPECTS = {
    "9:16": (1080, 1920),
    "3:4": (1080, 1440),
    "4:5": (1080, 1350),
    "1:1": (1080, 1080),
    "16:9": (1920, 1080),
    "4:3": (1440, 1080),
    "2:3": (1080, 1620),
}

# Grade payloads use the HyperFrames `data-color-grading` vocabulary
# (adjust = correction controls, details = finishing, effects = bloom/blur).
GRADE_PRESETS = {
    "clean": None,
    "teal": {
        "adjust": {"contrast": 0.18, "vibrance": 0.22, "saturation": 0.04, "temperature": -0.24,
                   "tint": -0.05, "shadows": 0.12, "exposure": 0.02},
        "details": {"vignette": 0.28, "grain": 0.05},
    },
    "teal-orange": {
        "adjust": {"contrast": 0.22, "vibrance": 0.28, "saturation": 0.06, "temperature": -0.12,
                   "shadows": -0.04, "highlights": 0.08, "exposure": 0.02},
        "details": {"vignette": 0.3, "grain": 0.06},
        "effects": {"bloom": 1.1},
    },
    "cinematic": {
        "adjust": {"contrast": 0.24, "vibrance": 0.3, "saturation": 0.08, "temperature": -0.1,
                   "shadows": 0.1, "highlights": 0.1, "exposure": 0.03},
        "details": {"vignette": 0.35, "grain": 0.07},
        "effects": {"bloom": 1.6},
    },
    "vivid": {
        "adjust": {"contrast": 0.16, "vibrance": 0.35, "saturation": 0.12, "exposure": 0.04},
        "details": {"vignette": 0.15},
    },
    "dark": {
        "adjust": {"contrast": 0.2, "exposure": -0.22, "vibrance": 0.15, "shadows": -0.1},
        "details": {"vignette": 0.4},
    },
    "cold": {
        "adjust": {"contrast": 0.14, "temperature": -0.35, "vibrance": 0.2, "saturation": 0.05},
        "details": {"vignette": 0.22},
    },
    "warm": {
        "adjust": {"contrast": 0.14, "temperature": 0.28, "vibrance": 0.25, "saturation": 0.06},
        "details": {"vignette": 0.22},
    },
    "mono": {
        "adjust": {"contrast": 0.25, "saturation": -1.0, "vibrance": -0.2},
        "details": {"vignette": 0.3, "grain": 0.1},
    },
    "red": {
        "adjust": {"contrast": 0.22, "temperature": 0.3, "tint": 0.15, "saturation": 0.15, "exposure": -0.05},
        "details": {"vignette": 0.4},
    },
}

# FX parameter defaults. Keys are the public --param names.
FX_DEFAULTS = {
    "flash": {"color": "#ffffff", "opacity": 0.9, "decay_ms": 320, "blend": "screen"},
    "dip": {"color": "#000000", "to": 0.96, "ease": "in"},
    "dim": {"color": "#000000", "opacity": 0.5, "attack_ms": 140, "release_ms": 200},
    "tint": {"color": "#ff2b2b", "opacity": 0.32, "blend": "multiply", "attack_ms": 160, "release_ms": 220},
    "vignette": {"color": "#000000", "strength": 0.55, "attack_ms": 120, "release_ms": 180},
    "spotlight": {"color": "#000000", "x": 50, "y": 50, "radius": 20, "darkness": 0.78, "attack_ms": 160, "release_ms": 220},
    "pulse": {"color": "#ffffff", "opacity": 0.16, "blend": "screen", "decay_ms": 150, "every_ms": 0},
    "shake": {"amplitude": 18, "duration_ms": 280, "steps": 8, "decay": True},
    "zoom": {"scale": 1.12, "mode": "punch", "attack_ms": 150, "settle_ms": 320, "x": 50, "y": 50},
    "glitchbars": {"duration_ms": 533},
    "crt": {"color": "#ff2b3a", "opacity": 0.9, "lines": 3, "flicker": True, "embers": 24},
}

TEXT_DEFAULTS = {
    "meme": {"duration_ms": 1100, "color": "#ffffff", "position": "center", "rotation": -3, "size": 210},
    "pov": {"duration_ms": None, "color": "#ffffff", "position": "top", "size": 92, "max_chars": 17},
    "glitch": {"duration_ms": None, "color": "#ff2b3a", "word_ms": 420, "size": 190},
    "label": {"duration_ms": 2200, "color": "#ffffff", "position": "top-left", "size": 40},
    "subtitle": {"duration_ms": 2000, "color": "#ffffff", "position": "bottom", "size": 46},
}

SFX_ALIASES = {
    "boom": "vine-boom", "vineboom": "vine-boom", "vine_boom": "vine-boom",
    "hit": "impact", "thud": "impact", "swoosh": "whoosh",
    "scratch": "record-scratch", "trombone": "sad-trombone", "wah": "sad-trombone",
    "bell": "ding", "win": "ding", "build": "riser", "crt": "glitch", "static": "glitch",
}

SFX_FIXES = {
    "gaming_plan_missing": "Run `cutline gaming new DIR --video FILE` to scaffold a gaming piece.",
    "gaming_no_clips": "Add a clip: `cutline gaming clip add --in 0 --out 3.5 --label setup`.",
    "gaming_clip_range": "Keep src_in < src_out inside the source duration. Check `cutline gaming scan`.",
    "gaming_clip_short": "Make the clip at least 200 ms, or remove it.",
    "gaming_clip_silent": "Keep game audio on for clips with voice/game sound, or accept the mute with `gaming clip set <id> --audio off`.",
    "gaming_build_stale": "Run `cutline gaming build` to regenerate index.html from the plan.",
    "gaming_sfx_missing": "Re-add the SFX with `cutline gaming sfx add --name ...` or `--file PATH`.",
    "gaming_sfx_unsynced": "Run `cutline gaming build`; if the onset moved, re-add the SFX so its transient is re-aligned.",
    "gaming_sfx_range": "Move the SFX anchor inside the cut (`--at-src`/`--at`) or shorten the clip.",
    "gaming_fx_range": "Anchor the effect inside the cut or shorten its duration.",
    "gaming_text_range": "Anchor the text inside the cut or shorten its duration.",
    "gaming_text_empty": "Give the text overlay non-empty text.",
    "gaming_music_missing": "Run `cutline gaming music set --file TRACK.mp3`.",
    "gaming_music_short": "Enable looping (default) or use a longer track.",
    "gaming_music_fade": "Add `--fade-out 600` so the music does not cut off abruptly.",
    "gaming_music_hot": "Lower the music gain under game audio (about 0.35) or add a duck region.",
    "gaming_cut_off_beat": "Snap the cut to a beat with `cutline gaming clip snap <id> --to-beat` or adjust its length.",
    "gaming_beat_anchor": "Run `cutline gaming music set` first so beats exist, or anchor to source/timeline time.",
}


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------

def _now():
    return now_iso()


def _ms(value):
    """Parse seconds / mm:ss.mmm / ms int into integer milliseconds."""
    if isinstance(value, bool):
        raise InputError("Time must be a number of seconds or mm:ss.mmm")
    if isinstance(value, (int, float)):
        return int(round(float(value) * 1000))
    return parse_time(str(value), field="time")


def _sec(ms):
    """Seconds string for HTML data attributes (4 decimals max, no trailing zeros)."""
    s = f"{int(ms) / 1000.0:.4f}".rstrip("0").rstrip(".")
    return s or "0"


def _num(value):
    """Compact JS number literal."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    f = float(value)
    if abs(f - round(f)) < 1e-9:
        return str(int(round(f)))
    return f"{f:.4f}".rstrip("0").rstrip(".")


def _slug(text, fallback="item"):
    slug = re.sub(r"[^a-zA-Z0-9]+", "-", str(text or "")).strip("-").lower()
    return (slug or fallback)[:48]


def _esc(value):
    return html_lib.escape(str(value), quote=True)


def _json_attr(value):
    return html_lib.escape(json.dumps(value, ensure_ascii=False, separators=(",", ":")), quote=True)


def _sha1(*parts):
    h = hashlib.sha1()
    for part in parts:
        h.update(str(part).encode("utf-8"))
        h.update(b"|")
    return h.hexdigest()[:10]


def skill_dir():
    env = os.environ.get("CUTLINE_GAMING_SKILL_DIR")
    candidates = []
    if env:
        candidates.append(Path(env).expanduser())
    candidates.extend([
        PKG_ROOT / "skills" / GAMING_SKILL_NAME,
        Path.cwd() / "skills" / GAMING_SKILL_NAME,
    ])
    for cand in candidates:
        if (cand / "tokens.json").is_file() or (cand / "SKILL.md").is_file():
            return cand
    return candidates[0]


def sfx_pack_dir():
    return skill_dir() / "sfx"


def load_sfx_pack():
    path = sfx_pack_dir() / "sfx-pack.json"
    if path.is_file():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
        except (OSError, json.JSONDecodeError):
            pass
    return {"sounds": [], "aliases": SFX_ALIASES}


def resolve_sfx_name(name):
    raw = str(name or "").strip().lower()
    raw = re.sub(r"\.(mp3|wav|m4a|ogg|aac|flac)$", "", raw)
    pack = load_sfx_pack()
    aliases = {**SFX_ALIASES, **(pack.get("aliases") or {})}
    slug = aliases.get(raw, raw)
    slug = _slug(slug, "sfx")
    known = {s.get("name") for s in pack.get("sounds") or []}
    if known and slug not in known:
        # allow arbitrary slugs (user files); caller decides whether it exists
        pass
    return slug


def plan_path(project):
    return project.meta / "gaming.json"


def is_active(project):
    if plan_path(project).is_file():
        return True
    try:
        state = project.load_state()
    except CutlineError:
        return False
    return bool(state.get("gaming_skill"))


def _normalize_plan(data):
    if not isinstance(data, dict):
        raise StateError("gaming.json must contain an object")
    data.setdefault("version", 1)
    data.setdefault("clips", [])
    data.setdefault("fx", [])
    data.setdefault("sfx", [])
    data.setdefault("text", [])
    data.setdefault("music", None)
    data.setdefault("brief", {})
    data.setdefault("defaults", {})
    data.setdefault("beat_sync", {})
    return data


def load_plan(project):
    path = plan_path(project)
    if not path.is_file():
        raise StateError(
            "No gaming plan (.cutline/gaming.json). Run `cutline gaming new DIR --video FILE` first.",
            code="gaming_plan_missing",
        )
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise StateError(f"gaming.json is not valid JSON: {exc}") from exc
    return _normalize_plan(data)


def _plan_bytes(plan):
    return (json.dumps(plan, indent=2, ensure_ascii=False) + "\n").encode("utf-8")


def _next_id(plan, key, prefix):
    highest = 0
    for item in plan.get(key) or []:
        m = re.match(rf"^{re.escape(prefix)}(\d+)$", str(item.get("id", "")))
        if m:
            highest = max(highest, int(m.group(1)))
    return f"{prefix}{highest + 1}"


def _find(plan, key, ident, label):
    for item in plan.get(key) or []:
        if item.get("id") == ident:
            return item
    ids = ", ".join(str(i.get("id")) for i in (plan.get(key) or [])) or "none"
    raise NotFoundError(f"{label} not found: {ident}. Available: {ids}", code=f"gaming_{label.lower()}_not_found")


# ---------------------------------------------------------------------------
# Media probing / ffmpeg
# ---------------------------------------------------------------------------

def _run(cmd, *, timeout=300, cwd=None, text=True, binary=False):
    try:
        proc = subprocess.run(cmd, cwd=cwd, capture_output=True, text=text, timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        raise EngineError(f"Command timed out after {timeout}s: {' '.join(str(c) for c in cmd[:4])} ...", code="timeout") from exc
    if proc.returncode != 0:
        err = proc.stderr if text else proc.stderr.decode("utf-8", "replace")
        tail = " | ".join((err or "").strip().splitlines()[-4:])
        raise EngineError(f"ffmpeg failed (exit {proc.returncode}): {tail[:500]}", code="ffmpeg_failed")
    return proc


def probe_video(path):
    """Return video metadata: duration_ms, width, height, fps, has_audio, codecs."""
    path = Path(path)
    if not path.is_file():
        raise InputError(f"Video file not found: {path}")
    ffprobe = require_tool("ffprobe")
    proc = subprocess.run(
        [ffprobe, "-v", "error", "-show_entries",
         "format=duration,size,bit_rate:stream=index,codec_type,codec_name,width,height,r_frame_rate,avg_frame_rate,"
         "sample_rate,channels:stream_tags=rotate:stream_side_data=rotation",
         "-of", "json", str(path)],
        capture_output=True, text=True, timeout=60,
    )
    if proc.returncode != 0:
        tail = " | ".join((proc.stderr or "").strip().splitlines()[-3:])
        raise InputError(f"ffprobe could not read {path}: {tail}")
    try:
        data = json.loads(proc.stdout)
        streams = data.get("streams") or []
        video = next((s for s in streams if s.get("codec_type") == "video"), None)
        audio = next((s for s in streams if s.get("codec_type") == "audio"), None)
        if video is None:
            raise InputError(f"No video stream in {path}")
        dur = float(data["format"]["duration"])
        rate = video.get("avg_frame_rate") or video.get("r_frame_rate") or "30/1"
        if "/" in str(rate):
            num, den = str(rate).split("/", 1)
            fps = float(num) / float(den) if float(den) else 30.0
        else:
            fps = float(rate)
    except (KeyError, ValueError, ZeroDivisionError, json.JSONDecodeError) as exc:
        raise InputError(f"ffprobe returned unexpected output for {path}: {exc}") from exc
    return {
        "duration_ms": int(round(dur * 1000)),
        "width": int(video.get("width") or 0),
        "height": int(video.get("height") or 0),
        "fps": round(fps, 3),
        "has_audio": audio is not None,
        "video_codec": video.get("codec_name"),
        "audio_codec": (audio or {}).get("codec_name"),
        "size_bytes": int(data["format"].get("size") or path.stat().st_size),
        "path": str(path),
    }


def _atempo_chain(speed):
    """ffmpeg atempo only supports 0.5..2.0 per instance; chain for other speeds."""
    s = float(speed)
    parts = []
    while s > 2.0:
        parts.append("atempo=2.0")
        s /= 2.0
    while s < 0.5:
        parts.append("atempo=0.5")
        s /= 0.5
    if abs(s - 1.0) > 1e-6:
        parts.append(f"atempo={s:.6f}")
    return parts


def _ensure_dirs(project):
    for rel in ("assets/raw", "assets/clips", "assets/sfx", "assets/music", "assets/fonts", "vendor", "skills"):
        (project.root / rel).mkdir(parents=True, exist_ok=True)


def _copy_skill_into_piece(project):
    src = skill_dir()
    dest = project.root / "skills" / GAMING_SKILL_NAME
    if not src.is_dir():
        return None
    if src.resolve() == dest.resolve():
        return str(dest)
    shutil.copytree(src, dest, dirs_exist_ok=True, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    return str(dest)


def _ensure_gsap(project):
    dest = project.root / "vendor" / "gsap.min.js"
    if dest.is_file() and dest.stat().st_size > 1000:
        return dest
    candidates = [
        PKG_ROOT / "assets" / "vendor" / "gsap.min.js",
        PKG_ROOT / "examples" / "two-minute" / "piece" / "vendor" / "gsap.min.js",
    ]
    for cand in candidates:
        if cand.is_file():
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(cand, dest)
            return dest
    raise MissingToolError("GSAP bundle not found (expected assets/vendor/gsap.min.js in the Cutline package)")


# ---------------------------------------------------------------------------
# Audio analysis: SFX onset, music beats
# ---------------------------------------------------------------------------

def sfx_onset_ms(path, *, pre_roll_ms=15):
    """Detect the first strong transient of a sound. Returns (onset_ms, peak_ms)."""
    samples = decode_audio(path, 16000)
    sr = 16000
    hop = int(sr * 0.004)  # 4 ms
    win = int(sr * 0.012)
    if samples.size < win:
        return 0, 0
    count = 1 + (samples.size - win) // hop
    frames = np.lib.stride_tricks.sliding_window_view(samples, win)[::hop][:count]
    rms = np.sqrt(np.mean(frames.astype(np.float64) ** 2, axis=1) + 1e-12)
    peak = float(np.max(rms)) or 1e-9
    # smooth a little (3 frames)
    k = np.ones(3) / 3.0
    env = np.convolve(rms, k, mode="same")
    threshold = max(peak * 0.10, 0.012)
    onset_idx = None
    for i in range(len(env) - 2):
        if env[i] >= threshold and env[i + 1] >= threshold * 0.8 and env[i + 2] >= threshold * 0.5:
            onset_idx = i
            break
    if onset_idx is None:
        onset_idx = int(np.argmax(env))
    onset = max(0, int(round(onset_idx * hop / sr * 1000)) - 4)
    peak_ms = int(round(int(np.argmax(env)) * hop / sr * 1000))
    return onset, peak_ms


def _convert_audio(src, dest, *, trim_ms=0, duration_ms=None, bitrate="192k"):
    ffmpeg = require_tool("ffmpeg")
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    cmd = [ffmpeg, "-y", "-v", "error"]
    if trim_ms and trim_ms > 0:
        cmd += ["-ss", f"{trim_ms / 1000:.4f}"]
    cmd += ["-i", str(src)]
    if duration_ms:
        cmd += ["-t", f"{duration_ms / 1000:.4f}"]
    cmd += ["-vn", "-c:a", "libmp3lame", "-b:a", bitrate, "-ar", "44100", "-ac", "2", str(dest)]
    _run(cmd, timeout=180)
    return dest


def _prepare_sfx_file(project, item, *, force=False):
    """Trim an SFX so its first transient sits at aligned_onset_ms (default 15ms).

    Returns updated item fields: file (aligned, piece-relative), raw_file,
    onset_ms, trim_ms, aligned_onset_ms, aligned_duration_ms.
    """
    raw_rel = item.get("raw_file") or item.get("file")
    if not raw_rel:
        raise InputError(f"SFX {item.get('id')} has no file")
    raw_path = project.root / raw_rel
    if not raw_path.is_file():
        raise InputError(f"SFX file missing: {raw_rel}")
    onset = item.get("onset_ms")
    if onset is None or force:
        onset, _peak = sfx_onset_ms(raw_path)
    pre = 15
    trim = max(0, int(onset) - pre)
    aligned_onset = int(onset) - trim
    raw_probe = probe_audio(raw_path)
    aligned_dur = max(1, raw_probe["duration_ms"] - trim)
    slug = _slug(item.get("slug") or item.get("name") or Path(raw_rel).stem, "sfx")
    aligned_rel = f"assets/sfx/{slug}-hit.mp3"
    aligned_path = project.root / aligned_rel
    key = _sha1(raw_rel, raw_path.stat().st_size, int(raw_path.stat().st_mtime_ns), onset, pre)
    stamp = project.meta / "cache" / f"sfx-{slug}.key"
    need = force or not aligned_path.is_file()
    if not need:
        try:
            need = stamp.read_text(encoding="utf-8").strip() != key
        except OSError:
            need = True
    if need:
        _convert_audio(raw_path, aligned_path, trim_ms=trim, bitrate="192k")
        stamp.parent.mkdir(parents=True, exist_ok=True)
        stamp.write_text(key, encoding="utf-8")
    item.update({
        "file": aligned_rel,
        "raw_file": raw_rel,
        "onset_ms": int(onset),
        "trim_ms": int(trim),
        "aligned_onset_ms": int(aligned_onset),
        "aligned_duration_ms": int(aligned_dur),
    })
    return item


def _prepare_music_file(project, plan, total_ms):
    """Return (piece-relative music path, duration_ms) ready to cover total_ms."""
    music = plan.get("music")
    if not music or not music.get("file"):
        return None, None
    src_rel = music.get("file")
    src_path = project.root / src_rel
    if not src_path.is_file():
        raise InputError(f"Music file missing: {src_rel}")
    info = probe_audio(src_path)
    loop = music.get("loop", True)
    if info["duration_ms"] >= total_ms or not loop:
        return src_rel, info["duration_ms"]
    slug = _slug(music.get("slug") or Path(src_rel).stem, "music")
    out_rel = f"assets/music/{slug}-bed.mp3"
    out_path = project.root / out_rel
    key = _sha1(src_rel, src_path.stat().st_size, info["duration_ms"], total_ms)
    stamp = project.meta / "cache" / f"music-{slug}.key"
    need = not out_path.is_file()
    if not need:
        try:
            need = stamp.read_text(encoding="utf-8").strip() != key
        except OSError:
            need = True
    if need:
        ffmpeg = require_tool("ffmpeg")
        out_path.parent.mkdir(parents=True, exist_ok=True)
        _run([ffmpeg, "-y", "-v", "error", "-stream_loop", "-1", "-i", str(src_path),
              "-t", f"{total_ms / 1000:.4f}", "-vn", "-c:a", "libmp3lame", "-b:a", "192k",
              "-ar", "44100", "-ac", "2", str(out_path)], timeout=300)
        stamp.parent.mkdir(parents=True, exist_ok=True)
        stamp.write_text(key, encoding="utf-8")
    return out_rel, total_ms


def analyze_music_beats(project, music_rel):
    """Analyze the music track: tempo, beat grid, strong onsets. Saves music-beats.json."""
    path = project.root / music_rel
    probe = probe_audio(path)
    samples = decode_audio(path, 16000)
    data = beats_mod.analyze_samples(samples, 16000, duration_ms=probe["duration_ms"])
    beats = data.get("beats") or []
    strong = [b for b in beats if float(b.get("strength", 0)) >= 0.35]
    if not strong:
        strong = beats
    tempo = data.get("tempo_bpm")
    # Build a clean beat grid at the estimated tempo. The analyzer reports many
    # peaks (beats + off-beat hats), so pick the phase that explains the most
    # strong-beat weight, not simply the earliest peak.
    grid = []
    if tempo:
        period = 60000.0 / float(tempo)
        all_beats = [b for b in beats if float(b.get("strength", 0)) >= 0.2]
        def phase_score(phase):
            score = 0.0
            for b in all_beats:
                d = abs(((b["time_ms"] - phase + period / 2.0) % period) - period / 2.0)
                if d <= 45.0:
                    score += float(b.get("strength", 0)) * (1.0 - d / 90.0)
            return score
        candidates = {0.0}
        for b in all_beats:
            candidates.add(round((b["time_ms"] % period), 1))
            candidates.add(round(((b["time_ms"] - period / 2.0) % period), 1))
        best_phase, best_score = 0.0, -1.0
        for ph in sorted(candidates):
            sc = phase_score(ph)
            if sc > best_score + 1e-6:
                best_phase, best_score = ph, sc
        # Snap a phase that sits a hair before/after zero onto zero.
        if best_phase > period - 30.0:
            best_phase = 0.0
        elif best_phase < 30.0:
            best_phase = 0.0
        t = best_phase
        while t <= probe["duration_ms"] + 1:
            if t >= -1:
                grid.append(int(round(max(0.0, t))))
            t += period
    doc = {
        "version": 1,
        "audio": {"file": music_rel, "duration_ms": probe["duration_ms"]},
        "tempo_bpm": tempo,
        "beat_ms": round(60000.0 / float(tempo), 2) if tempo else None,
        "grid_ms": grid,
        "strong_beats": [{"time_ms": b["time_ms"], "strength": b["strength"]} for b in strong[:400]],
        "onsets": [{"time_ms": b["time_ms"], "strength": b["strength"]} for b in strong[:400]],
        "created_at": _now(),
    }
    write_json(project.meta / "music-beats.json", doc)
    return doc


def load_music_beats(project):
    path = project.meta / "music-beats.json"
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def _beat_times(beats_doc):
    if not beats_doc:
        return []
    grid = beats_doc.get("grid_ms") or []
    if grid:
        return [int(t) for t in grid]
    return [int(b["time_ms"]) for b in beats_doc.get("strong_beats") or []]


def _beat_period_ms(beats_doc):
    if not beats_doc:
        return None
    if beats_doc.get("beat_ms"):
        return float(beats_doc["beat_ms"])
    if beats_doc.get("tempo_bpm"):
        return 60000.0 / float(beats_doc["tempo_bpm"])
    return None


def nearest_beat_ms(times, target_ms):
    if not times:
        return None, None
    best = min(times, key=lambda t: abs(t - target_ms))
    return best, int(best - target_ms)


# ---------------------------------------------------------------------------
# Timeline resolution
# ---------------------------------------------------------------------------

def resolve_anchor(anchor, clips_res, total_ms=None):
    """Resolve an anchor dict to (timeline_ms, clip_id_or_None, kind)."""
    if not isinstance(anchor, dict):
        raise InputError("Anchor must be an object with src_ms, timeline_ms, or clip_id")
    if "src_ms" in anchor and anchor["src_ms"] is not None:
        src = int(anchor["src_ms"])
        cid = anchor.get("clip_id")
        for clip in clips_res:
            if cid and clip["id"] != cid:
                continue
            if clip["src_in_ms"] <= src < clip["src_out_ms"]:
                t = clip["start_ms"] + int(round((src - clip["src_in_ms"]) / float(clip["speed"])))
                return t, clip["id"], "src"
        ranges = ", ".join(f"{c['id']}: {c['src_in_ms']}-{c['src_out_ms']} ms" for c in clips_res) or "none"
        raise InputError(
            f"Source time {src} ms ({fmt_time(src)}) is not inside any clip ({ranges}). "
            "Add a clip covering that moment or anchor to timeline time with --at."
        )
    if "clip_id" in anchor and anchor["clip_id"]:
        cid = anchor["clip_id"]
        clip = next((c for c in clips_res if c["id"] == cid), None)
        if clip is None:
            raise InputError(f"Anchor clip not found: {cid}")
        return clip["start_ms"] + int(anchor.get("offset_ms", 0)), cid, "clip"
    if "timeline_ms" in anchor and anchor["timeline_ms"] is not None:
        return int(anchor["timeline_ms"]), None, "timeline"
    raise InputError("Anchor needs src_ms, timeline_ms, or clip_id")


def resolve_timeline(plan):
    """Compute timeline layout, resolved fx/sfx/text/music. Raises InputError on bad anchors."""
    clips_res = []
    t = 0
    for clip in plan.get("clips") or []:
        src_in = int(clip.get("src_in_ms", 0))
        src_out = int(clip.get("src_out_ms", 0))
        speed = float(clip.get("speed") or 1.0)
        if speed <= 0.05 or speed > 8:
            raise InputError(f"Clip {clip.get('id')}: speed must be between 0.05 and 8")
        if "dur_ms" in clip and clip["dur_ms"]:
            dur = int(clip["dur_ms"])
        else:
            dur = int(round((src_out - src_in) / speed))
        if dur <= 0:
            raise InputError(f"Clip {clip.get('id')}: duration must be positive")
        clips_res.append({
            **clip,
            "speed": speed,
            "src_in_ms": src_in,
            "src_out_ms": src_out,
            "start_ms": t,
            "end_ms": t + dur,
            "duration_ms": dur,
        })
        t += dur
    total_ms = t
    out = {"total_ms": total_ms, "clips": clips_res, "fx": [], "sfx": [], "text": [], "music": None, "issues": []}
    if total_ms <= 0:
        return out

    for fx in plan.get("fx") or []:
        item = copy.deepcopy(fx)
        start, cid, kind = resolve_anchor(item.get("anchor") or {}, clips_res, total_ms)
        dur = item.get("duration_ms")
        if dur in (None, "clip", "end"):
            anchor_clip = next((c for c in clips_res if c["id"] == (cid or (item.get("anchor") or {}).get("clip_id"))), None)
            if anchor_clip is None:
                dur = total_ms - start
            else:
                dur = anchor_clip["end_ms"] - start
        dur = int(dur)
        item.update({"start_ms": start, "end_ms": start + dur, "duration_ms": dur, "clip_id": cid, "anchor_kind": kind})
        out["fx"].append(item)

    for sfx in plan.get("sfx") or []:
        item = copy.deepcopy(sfx)
        target, cid, kind = resolve_anchor(item.get("anchor") or {}, clips_res, total_ms)
        offset = item.get("offset_ms")
        if offset is None:
            offset = 0
        aligned_onset = int(item.get("aligned_onset_ms", 0) or 0)
        dur = int(item.get("aligned_duration_ms") or item.get("duration_ms") or 0)
        start = target + int(offset) - aligned_onset
        item.update({
            "target_ms": target, "offset_ms": int(offset), "start_ms": start,
            "end_ms": start + dur, "duration_ms": dur, "clip_id": cid, "anchor_kind": kind,
        })
        out["sfx"].append(item)

    for txt in plan.get("text") or []:
        item = copy.deepcopy(txt)
        style = item.get("style", "meme")
        start, cid, kind = resolve_anchor(item.get("anchor") or {}, clips_res, total_ms)
        dur = item.get("duration_ms")
        if dur in (None, "end"):
            if style == "pov":
                dur = total_ms - start
            elif style == "glitch":
                words = [w for w in str(item.get("text", "")).split() if w]
                dur = len(words) * int(item.get("word_ms") or TEXT_DEFAULTS["glitch"]["word_ms"])
            else:
                dur = int(TEXT_DEFAULTS.get(style, {}).get("duration_ms") or 1500)
        dur = int(dur)
        item.update({"start_ms": start, "end_ms": start + dur, "duration_ms": dur, "clip_id": cid, "anchor_kind": kind})
        out["text"].append(item)

    music = plan.get("music")
    if music:
        m = copy.deepcopy(music)
        ducks = []
        for duck in music.get("ducks") or []:
            d = copy.deepcopy(duck)
            at, cid, kind = resolve_anchor(d.get("anchor") or {}, clips_res, total_ms)
            d.update({"at_ms": at, "clip_id": cid})
            ducks.append(d)
        m["ducks"] = ducks
        out["music"] = m
    return out


# ---------------------------------------------------------------------------
# Plan checks (used by `gaming check` and `cmd_check`)
# ---------------------------------------------------------------------------

def _issue(code, severity, message, *, time_ms=None, end_ms=None, items=None, fix=None, metrics=None):
    issue = {
        "id": code,
        "code": code,
        "severity": severity,
        "source": "gaming",
        "message": message,
        "fix": fix or SFX_FIXES.get(code, "Inspect the gaming plan with `cutline gaming plan`."),
    }
    if time_ms is not None:
        issue["time_ms"] = int(time_ms)
    if end_ms is not None:
        issue["end_ms"] = int(end_ms)
    if items:
        issue["items"] = list(items)
    if metrics:
        issue["metrics"] = metrics
    return issue


def _parse_html_attrs(html_text):
    """Extract id -> attrs for elements and the root duration from index.html."""
    from html.parser import HTMLParser

    class P(HTMLParser):
        def __init__(self):
            super().__init__(convert_charrefs=True)
            self.by_id = {}
            self.root = {}
            self.tags = []

        def handle_starttag(self, tag, attrs):
            ad = {k: (v if v is not None else True) for k, v in attrs}
            self.tags.append((tag, ad))
            if isinstance(ad.get("id"), str):
                self.by_id[ad["id"]] = ad
            if "data-composition-id" in ad and not self.root:
                self.root = ad

    p = P()
    try:
        p.feed(html_text or "")
        p.close()
    except Exception:
        pass
    return p.by_id, p.root, p.tags


def _attr_ms(attrs, key):
    raw = attrs.get(key)
    if raw in (None, True, ""):
        return None
    try:
        return int(round(float(raw) * 1000))
    except (TypeError, ValueError):
        return None


def plan_issues(project, plan, resolved=None):
    """Validate the plan, media files and generated composition. Returns issues list."""
    issues = []
    if resolved is None:
        try:
            resolved = resolve_timeline(plan)
        except CutlineError as exc:
            return [_issue("gaming_anchor", "error", exc.message)]
    total = resolved["total_ms"]
    clips = resolved["clips"]
    src = plan.get("source") or {}
    src_file = src.get("file")
    src_dur = int(src.get("duration_ms") or 0)
    if not clips:
        issues.append(_issue("gaming_no_clips", "error", "The gaming plan has no clips yet."))
    seen = set()
    for clip in clips:
        cid = clip["id"]
        if cid in seen:
            issues.append(_issue("gaming_clip_duplicate", "error", f"Duplicate clip id {cid}.", items=[cid]))
        seen.add(cid)
        if clip["src_in_ms"] < 0 or clip["src_out_ms"] > max(src_dur, clip["src_out_ms"]) or clip["src_out_ms"] <= clip["src_in_ms"]:
            issues.append(_issue(
                "gaming_clip_range", "error",
                f"Clip {cid} range {clip['src_in_ms']}-{clip['src_out_ms']} ms is invalid for a {src_dur} ms source.",
                time_ms=clip["start_ms"], items=[cid],
            ))
        if clip["duration_ms"] < 200:
            issues.append(_issue(
                "gaming_clip_short", "error",
                f"Clip {cid} lasts only {clip['duration_ms']} ms (minimum 200 ms).",
                time_ms=clip["start_ms"], items=[cid],
            ))
        if clip["end_ms"] > total + 1:
            issues.append(_issue("gaming_clip_range", "error", f"Clip {cid} ends past the timeline.", items=[cid]))
    if not src_file or not (project.root / src_file).is_file():
        issues.append(_issue("gaming_source_missing", "error", f"Source video missing: {src_file}"))

    # ---- FX --------------------------------------------------------------
    for fx in resolved["fx"]:
        if fx["duration_ms"] <= 0:
            issues.append(_issue("gaming_fx_range", "error", f"FX {fx['id']} ({fx.get('type')}) has zero duration.", items=[fx["id"]]))
        if fx["start_ms"] < 0 or fx["end_ms"] > total + 2:
            issues.append(_issue(
                "gaming_fx_range", "error",
                f"FX {fx['id']} ({fx.get('type')}) runs {fx['start_ms']}-{fx['end_ms']} ms, outside the {total} ms cut.",
                time_ms=fx["start_ms"], items=[fx["id"]],
            ))

    # ---- SFX -------------------------------------------------------------
    for sfx in resolved["sfx"]:
        if not (project.root / str(sfx.get("file", ""))).is_file():
            issues.append(_issue("gaming_sfx_missing", "error", f"SFX {sfx['id']} file missing: {sfx.get('file')}", items=[sfx["id"]]))
            continue
        aligned = int(sfx.get("aligned_onset_ms", 0) or 0)
        expected = sfx["target_ms"] + sfx["offset_ms"]
        actual = sfx["start_ms"] + aligned
        if abs(actual - expected) > 3:
            issues.append(_issue(
                "gaming_sfx_unsynced", "error",
                f"SFX {sfx['id']} transient lands at {actual} ms but its target is {expected} ms ({actual - expected:+d} ms).",
                time_ms=sfx["target_ms"], items=[sfx["id"]],
            ))
        if sfx["start_ms"] < -20 or sfx["start_ms"] >= total:
            issues.append(_issue(
                "gaming_sfx_range", "error",
                f"SFX {sfx['id']} starts at {sfx['start_ms']} ms, outside the {total} ms cut.",
                time_ms=sfx["target_ms"], items=[sfx["id"]],
            ))
        if sfx["end_ms"] > total + 20:
            issues.append(_issue(
                "gaming_sfx_range", "info",
                f"SFX {sfx['id']} rings {sfx['end_ms'] - total} ms past the end of the cut; it will be trimmed.",
                time_ms=sfx["target_ms"], items=[sfx["id"]],
            ))

    # ---- Text ------------------------------------------------------------
    for txt in resolved["text"]:
        if not str(txt.get("text", "")).strip():
            issues.append(_issue("gaming_text_empty", "error", f"Text {txt['id']} is empty.", items=[txt["id"]]))
        if txt["start_ms"] < 0 or txt["end_ms"] > total + 2 or txt["duration_ms"] <= 0:
            issues.append(_issue(
                "gaming_text_range", "error",
                f"Text {txt['id']} runs {txt['start_ms']}-{txt['end_ms']} ms, outside the {total} ms cut.",
                time_ms=txt["start_ms"], items=[txt["id"]],
            ))

    # ---- Music -----------------------------------------------------------
    music = resolved["music"]
    beats = load_music_beats(project)
    if music:
        mpath = project.root / str(music.get("file", ""))
        if not mpath.is_file():
            issues.append(_issue("gaming_music_missing", "error", f"Music file missing: {music.get('file')}"))
        else:
            probe = probe_audio(mpath)
            if probe["duration_ms"] + 60 < total and not music.get("loop", True):
                issues.append(_issue(
                    "gaming_music_short", "error",
                    f"Music is {probe['duration_ms']} ms but the cut is {total} ms and looping is off.",
                    time_ms=probe["duration_ms"],
                ))
            if not music.get("fade_out_ms") and not music.get("no_fade_out"):
                issues.append(_issue(
                    "gaming_music_fade", "warning",
                    "Music ends with no fade-out; add `cutline gaming music set --fade-out 600`.",
                    time_ms=max(0, total - 300),
                ))
            has_clip_audio = any(c.get("audio", True) for c in clips)
            if has_clip_audio and float(music.get("gain", 0.8)) > 0.6 and not music.get("ducks"):
                issues.append(_issue(
                    "gaming_music_hot", "warning",
                    f"Music gain {music.get('gain')} over game audio with no duck regions will bury the voice/game sound.",
                    metrics={"gain": music.get("gain")},
                ))
            for d in music.get("ducks") or []:
                if d["at_ms"] < 0 or d["at_ms"] > total:
                    issues.append(_issue("gaming_fx_range", "error", f"Music duck at {d['at_ms']} ms is outside the cut."))

    # ---- Beat alignment --------------------------------------------------
    beat_times = _beat_times(beats) if music else []
    beat_sync = plan.get("beat_sync") or {}
    beat_enabled = bool(beat_times) and beat_sync.get("enabled", True) and music is not None
    tolerance = int(beat_sync.get("tolerance_ms", 80))
    offbeat = []
    if beat_enabled:
        for clip in clips[1:]:
            b, delta = nearest_beat_ms(beat_times, clip["start_ms"])
            if b is not None and abs(delta) > tolerance:
                offbeat.append((clip["id"], clip["start_ms"], b, delta))
                issues.append(_issue(
                    "gaming_cut_off_beat", "info",
                    f"Cut before clip {clip['id']} at {clip['start_ms']} ms is {delta:+d} ms from the nearest beat at {b} ms "
                    f"(tolerance {tolerance} ms). Snap it with `cutline gaming clip snap {clip['id']} --to-beat`.",
                    time_ms=clip["start_ms"], items=[clip["id"]],
                    metrics={"cut_ms": clip["start_ms"], "beat_ms": b, "delta_ms": delta},
                ))

    # ---- Build freshness -------------------------------------------------
    entry = project.root / "index.html"
    if entry.is_file():
        by_id, root_attrs, _tags = _parse_html_attrs(entry.read_text(encoding="utf-8", errors="replace"))
        root_dur = _attr_ms(root_attrs, "data-duration")
        if root_dur is None or abs(root_dur - total) > 2:
            issues.append(_issue(
                "gaming_build_stale", "error",
                f"index.html duration is {root_dur} ms but the plan resolves to {total} ms. Run `cutline gaming build`.",
                metrics={"html_ms": root_dur, "plan_ms": total},
            ))
        for clip in clips:
            attrs = by_id.get(f"v-{clip['id']}")
            if attrs is None:
                issues.append(_issue("gaming_build_stale", "error", f"Clip {clip['id']} is missing from index.html. Run `cutline gaming build`.", items=[clip["id"]]))
                continue
            if _attr_ms(attrs, "data-start") != clip["start_ms"] or _attr_ms(attrs, "data-duration") != clip["duration_ms"]:
                issues.append(_issue(
                    "gaming_build_stale", "error",
                    f"Clip {clip['id']} in index.html starts/duration ({_attr_ms(attrs, 'data-start')}/{_attr_ms(attrs, 'data-duration')} ms) "
                    f"does not match the plan ({clip['start_ms']}/{clip['duration_ms']} ms). Run `cutline gaming build`.",
                    items=[clip["id"]],
                ))
        for sfx in resolved["sfx"]:
            attrs = by_id.get(f"sfx-{sfx['id']}")
            if attrs is None:
                issues.append(_issue("gaming_build_stale", "error", f"SFX {sfx['id']} is missing from index.html. Run `cutline gaming build`.", items=[sfx["id"]]))
                continue
            html_start = _attr_ms(attrs, "data-start")
            if html_start is None or abs(html_start - sfx["start_ms"]) > 3:
                issues.append(_issue(
                    "gaming_sfx_unsynced", "error",
                    f"SFX {sfx['id']} is scheduled at {html_start} ms in index.html but should start at {sfx['start_ms']} ms. Run `cutline gaming build`.",
                    time_ms=sfx["target_ms"], items=[sfx["id"]],
                ))
        for fx in resolved["fx"]:
            if fx.get("type") in ("shake", "zoom"):
                continue
            attrs = by_id.get(f"fx-{fx['id']}")
            if attrs is None:
                issues.append(_issue("gaming_build_stale", "error", f"FX {fx['id']} ({fx.get('type')}) is missing from index.html. Run `cutline gaming build`.", items=[fx["id"]]))
        for txt in resolved["text"]:
            attrs = by_id.get(f"txt-{txt['id']}")
            if attrs is None:
                issues.append(_issue("gaming_build_stale", "error", f"Text {txt['id']} is missing from index.html. Run `cutline gaming build`.", items=[txt["id"]]))
        if music:
            attrs = by_id.get("music")
            if attrs is None:
                issues.append(_issue("gaming_build_stale", "error", "Music is in the plan but missing from index.html. Run `cutline gaming build`."))
    else:
        issues.append(_issue("gaming_build_stale", "error", "index.html is missing. Run `cutline gaming build`."))
    # dedupe identical ids
    out = []
    counts = {}
    for issue in issues:
        key = issue["code"]
        counts[key] = counts.get(key, 0) + 1
        if counts[key] > 1:
            issue = dict(issue)
            issue["id"] = f"{key}#{counts[key]}"
        out.append(issue)
    return out


def check_issues(project):
    """Issues list for cmd_check/handoff integration."""
    try:
        plan = load_plan(project)
    except CutlineError as exc:
        return [_issue(exc.code or "gaming_plan_missing", "error", exc.message)]
    try:
        resolved = resolve_timeline(plan)
    except CutlineError as exc:
        return [_issue("gaming_anchor", "error", exc.message)]
    return plan_issues(project, plan, resolved)


# ---------------------------------------------------------------------------
# Clip / music preparation
# ---------------------------------------------------------------------------

def _prepare_clip(project, plan, clip, W, H, FPS, src_info):
    src_path = project.root / plan["source"]["file"]
    speed = float(clip["speed"])
    src_in, src_out, dur = int(clip["src_in_ms"]), int(clip["src_out_ms"]), int(clip["duration_ms"])
    use_audio = bool(clip.get("audio", True)) and bool(src_info.get("has_audio"))
    key = _sha1(src_path.stat().st_size, int(src_path.stat().st_mtime_ns), src_in, src_out,
                round(speed, 5), dur, W, H, FPS, use_audio)
    out_rel = f"assets/clips/{clip['id']}-{key}.mp4"
    out_path = project.root / out_rel
    if not out_path.is_file():
        ffmpeg = require_tool("ffmpeg")
        out_path.parent.mkdir(parents=True, exist_ok=True)
        vf = []
        if abs(speed - 1.0) > 1e-4:
            vf.append(f"setpts=PTS/{speed:.6f}")
        vf += [f"fps={FPS}", f"scale={W}:{H}:force_original_aspect_ratio=increase:flags=lanczos",
               f"crop={W}:{H}", "setsar=1"]
        src_dur = (src_out - src_in) / 1000.0
        cmd = [ffmpeg, "-y", "-v", "error", "-ss", f"{src_in / 1000:.4f}", "-t", f"{src_dur:.4f}",
               "-i", str(src_path), "-vf", ",".join(vf),
               "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-pix_fmt", "yuv420p",
               "-r", str(FPS), "-g", str(max(1, FPS * 2)), "-movflags", "+faststart"]
        if use_audio:
            af = _atempo_chain(speed)
            if af:
                cmd += ["-filter:a", ",".join(af)]
            cmd += ["-c:a", "aac", "-b:a", "160k", "-ar", "48000", "-ac", "2"]
        else:
            cmd += ["-an"]
        cmd += ["-t", f"{dur / 1000:.4f}", str(out_path)]
        _run(cmd, timeout=900)
    # prune stale encodings of the same clip id
    for old in (project.root / "assets" / "clips").glob(f"{clip['id']}-*.mp4"):
        if old.name != out_path.name:
            try:
                old.unlink()
            except OSError:
                pass
    return out_rel


def _ingest_music_file(project, path):
    """Copy/convert a music track into assets/music and return its piece-relative path."""
    path = Path(path).expanduser().resolve()
    if not path.is_file():
        raise InputError(f"Music file not found: {path}")
    slug = _slug(path.stem, "track")
    dest_rel = f"assets/music/{slug}.mp3"
    dest = project.root / dest_rel
    dest.parent.mkdir(parents=True, exist_ok=True)
    if path.suffix.lower() == ".mp3":
        if path != dest.resolve():
            shutil.copyfile(path, dest)
    else:
        _convert_audio(path, dest, bitrate="192k")
    return dest_rel


def _ingest_sfx_file(project, path, *, slug=None):
    """Copy/convert a sound effect into assets/sfx/raw and return its piece-relative path."""
    path = Path(path).expanduser().resolve()
    if not path.is_file():
        raise InputError(f"SFX file not found: {path}")
    slug = _slug(slug or path.stem, "sfx")
    dest_rel = f"assets/sfx/raw/{slug}.mp3"
    dest = project.root / dest_rel
    dest.parent.mkdir(parents=True, exist_ok=True)
    if path.suffix.lower() == ".mp3":
        if path != dest.resolve():
            shutil.copyfile(path, dest)
    else:
        _convert_audio(path, dest, bitrate="192k")
    return dest_rel, slug


def _download_file(url, dest_dir, slug):
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in ("http", "https"):
        raise InputError("--url must start with http:// or https://")
    ext = Path(parsed.path).suffix.lower()
    if ext not in (".mp3", ".wav", ".m4a", ".ogg", ".aac", ".flac", ".mp4"):
        ext = ".mp3"
    dest_dir = Path(dest_dir)
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / f"{_slug(slug, 'download')}{ext}"
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (Cutline gaming SFX fetch)"})
    try:
        with urllib.request.urlopen(req, timeout=45) as resp, open(dest, "wb") as fh:
            shutil.copyfileobj(resp, fh)
    except Exception as exc:
        raise InputError(f"Could not download {url}: {exc}") from exc
    if dest.stat().st_size < 512:
        raise InputError(f"Downloaded file is empty or too small: {url}")
    return dest


# ---------------------------------------------------------------------------
# HTML composition builder
# ---------------------------------------------------------------------------

def _hex_rgb(value):
    raw = str(value or "#000000").lstrip("#")
    if len(raw) == 3:
        raw = "".join(c * 2 for c in raw)
    if len(raw) >= 6:
        try:
            return int(raw[0:2], 16), int(raw[2:4], 16), int(raw[4:6], 16)
        except ValueError:
            pass
    return 0, 0, 0


def _rgba(value, alpha):
    r, g, b = _hex_rgb(value)
    return f"rgba({r},{g},{b},{max(0.0, min(1.0, float(alpha))):.3f})"


def _ease_js(name):
    return {
        "in": "power2.in", "out": "power2.out", "inOut": "power2.inOut", "linear": "none",
        "expo": "expo.in", "expoOut": "expo.out", "power3": "power3.out", "power4": "power4.out",
    }.get(str(name or "in"), "power2.in")


def _grade_payload(clip):
    g = clip.get("grade")
    if g in (None, "", "none", False):
        g = None
    if isinstance(g, str):
        g = {"preset": g}
    if g is None:
        base = None
        overrides = {}
    else:
        preset = g.get("preset") or "clean"
        if preset not in GRADE_PRESETS:
            raise InputError(f"Unknown grade preset {preset!r}. Choose one of: {', '.join(GRADE_NAMES)}")
        base = GRADE_PRESETS.get(preset)
        overrides = g
    intensity = float((g or {}).get("intensity", 1.0))
    payload = {}
    if base:
        for section in ("adjust", "details", "effects"):
            if section in base:
                payload[section] = {k: round(float(v) * intensity, 4) for k, v in base[section].items()}
    for key in ("vignette", "grain", "bloom", "exposure", "contrast", "saturation", "vibrance",
                "temperature", "tint", "shadows", "highlights", "whites", "blacks"):
        if key in overrides and overrides[key] is not None:
            val = float(overrides[key])
            if key == "vignette":
                payload.setdefault("details", {})["vignette"] = val
            elif key == "grain":
                payload.setdefault("details", {})["grain"] = val
            elif key == "bloom":
                payload.setdefault("effects", {})["bloom"] = val
            else:
                payload.setdefault("adjust", {})[key] = val
    if not payload:
        return None
    payload.setdefault("adjust", {})
    return payload


def _wrap_pov(text, max_chars):
    lines = []
    for raw_line in str(text).split("\n"):
        words = raw_line.split()
        if not words:
            lines.append("")
            continue
        cur = words[0]
        for w in words[1:]:
            if len(cur) + 1 + len(w) <= max_chars:
                cur += " " + w
            else:
                lines.append(cur)
                cur = w
        lines.append(cur)
    return lines


def _fx_params(fx):
    defaults = dict(FX_DEFAULTS.get(fx.get("type"), {}))
    defaults.update(fx.get("params") or {})
    return defaults


def _render_html(plan, resolved, *, music_rel, music_dur, W, H, FPS, beat_times):
    total = resolved["total_ms"]
    k = W / 1080.0
    clips = resolved["clips"]
    clip_by_id = {c["id"]: c for c in clips}
    title = _esc(plan.get("name") or "gaming edit")

    css = f"""
html,body{{margin:0;padding:0;background:#000;}}
#root{{position:relative;width:{W}px;height:{H}px;overflow:hidden;background:#000;}}
.seg-wrap{{position:absolute;inset:0;overflow:hidden;will-change:transform;}}
.seg-video{{position:absolute;left:0;top:0;width:{W}px;height:{H}px;object-fit:cover;}}
.fx{{position:absolute;inset:0;pointer-events:none;}}
.txt{{position:absolute;inset:0;display:flex;pointer-events:none;z-index:60;}}
.txt .pop{{display:inline-block;will-change:transform,opacity;}}
.meme-wrap{{align-items:center;justify-content:center;padding:0 {int(50*k)}px;text-align:center;}}
.meme{{font-family:"Archivo Black",sans-serif;font-weight:400;line-height:0.92;color:#fff;paint-order:stroke fill;text-transform:uppercase;letter-spacing:-0.01em;text-shadow:0 {int(10*k)}px 0 #000,0 0 {int(30*k)}px rgba(0,0,0,0.55);}}
.pov-wrap{{align-items:flex-start;justify-content:center;padding-left:{int(40*k)}px;padding-right:{int(40*k)}px;text-align:center;}}
.pov{{font-family:"Montserrat",sans-serif;font-weight:900;line-height:0.98;color:#fff;paint-order:stroke fill;letter-spacing:-0.01em;text-shadow:0 {int(7*k)}px 0 rgba(0,0,0,0.85),0 0 {int(18*k)}px rgba(0,0,0,0.45);}}
.pov .line{{display:block;white-space:nowrap;}}
.glitch-wrap{{align-items:center;justify-content:center;text-align:center;}}
.gw{{position:absolute;left:0;right:0;top:50%;text-align:center;font-family:"Archivo Black",sans-serif;font-weight:400;text-transform:uppercase;letter-spacing:0.02em;opacity:0;line-height:1;white-space:nowrap;}}
.label-wrap{{align-items:flex-start;justify-content:flex-start;}}
.label{{font-family:"Inter",sans-serif;font-weight:800;line-height:1.1;background:rgba(0,0,0,0.72);border-radius:{int(18*k)}px;padding:{int(14*k)}px {int(28*k)}px;display:inline-block;white-space:nowrap;}}
.subtitle-wrap{{align-items:flex-end;justify-content:center;text-align:center;}}
.subtitle{{font-family:"Inter",sans-serif;font-weight:800;line-height:1.18;background:rgba(0,0,0,0.78);border-radius:{int(16*k)}px;padding:{int(14*k)}px {int(30*k)}px;display:inline-block;max-width:{int(0.86*W)}px;}}
.crt{{background:radial-gradient(ellipse at 50% 50%, rgba(255,40,50,0.10) 0%, rgba(150,0,12,0.30) 42%, rgba(10,0,0,0.94) 100%),repeating-linear-gradient(0deg, rgba(0,0,0,0.42) 0px, rgba(0,0,0,0.42) 1px, rgba(0,0,0,0) 1px, rgba(0,0,0,0) 3px);}}
.ember{{position:absolute;border-radius:50%;}}
"""

    body = []
    js = []
    z_text = 60

    # ---- clips -----------------------------------------------------------
    for clip in clips:
        cid = clip["id"]
        payload = _grade_payload(clip)
        blur_in = int(clip.get("blur_in_ms") or 0)
        style = f"position:absolute;left:0;top:0;width:{W}px;height:{H}px;object-fit:cover;"
        if blur_in > 0:
            blur_max = float(clip.get("blur_max") or 0.85)
            style += f"--hf-color-grading-blur:{blur_max};"
            if payload is None:
                payload = {"adjust": {}}
        grade_attr = f" data-color-grading='{json.dumps(payload, separators=(',', ':'))}'" if payload else ""
        use_audio = bool(clip.get("audio", True)) and bool(plan.get("source", {}).get("has_audio", True))
        audio_attrs = ' data-has-audio="true"' if use_audio else " muted"
        if use_audio and float(clip.get("volume", 1.0)) != 1.0:
            audio_attrs += f' data-volume="{_num(float(clip.get("volume", 1.0)))}"'
        wrap_style = ""
        zoom_fx = [f for f in resolved["fx"] if f.get("type") == "zoom" and f.get("clip_id") == cid]
        if zoom_fx:
            p = _fx_params(zoom_fx[0])
            wrap_style = f' style="transform-origin:{_num(p.get("x", 50))}% {_num(p.get("y", 50))}%;"'
        body.append(
            f'  <div class="seg-wrap" id="wrap-{cid}"{wrap_style}>'
            f'<video id="v-{cid}" class="clip seg-video" data-scene="{cid}" data-start="{_sec(clip["start_ms"])}" '
            f'data-duration="{_sec(clip["duration_ms"])}" data-label="{_esc(clip.get("label") or cid)}" '
            f'src="{_esc(clip["video_file"])}"{audio_attrs} playsinline{grade_attr} style="{style}"></video></div>'
        )
        if blur_in > 0:
            blur_max = float(clip.get("blur_max") or 0.85)
            js.append(f'tl.fromTo("#v-{cid}", {{"--hf-color-grading-blur": {_num(blur_max)}}}, {{"--hf-color-grading-blur": 0, duration: {_num(blur_in / 1000.0)}, ease: "power2.out"}}, {_num(clip["start_ms"] / 1000.0)});')

    # ---- clip fade-out (dip to black across the shot) ---------------------
    internal_fx = []
    for clip in clips:
        fo = clip.get("fade_out")
        if fo:
            to = float(fo.get("to", 0.96))
            ease = fo.get("ease", "in")
            start_off = int(fo.get("start_ms", 0) or 0)
            start_ms = clip["start_ms"] + start_off
            dur_ms = clip["end_ms"] - start_ms
            if dur_ms > 0:
                internal_fx.append({
                    "id": f"fade-{clip['id']}", "type": "dip", "start_ms": start_ms, "end_ms": clip["end_ms"],
                    "duration_ms": dur_ms, "params": {"to": to, "ease": ease, "color": fo.get("color", "#000000")},
                    "internal": True,
                })
    all_fx = list(resolved["fx"]) + internal_fx

    # ---- effects ---------------------------------------------------------
    def fx_element(fx, z, style, inner=""):
        return (
            f'  <div class="clip fx" id="fx-{fx["id"]}" data-start="{_sec(fx["start_ms"])}" '
            f'data-duration="{_sec(max(1, fx["duration_ms"]))}" style="z-index:{z};{style}">{inner}</div>'
        )

    for fx in all_fx:
        ftype = fx.get("type")
        p = _fx_params(fx)
        sel = f'#fx-{fx["id"]}'
        t0 = fx["start_ms"] / 1000.0
        dur_s = max(0.001, fx["duration_ms"] / 1000.0)
        end_s = t0 + dur_s
        if ftype == "flash":
            decay = max(40, int(p.get("decay_ms", 320))) / 1000.0
            body.append(fx_element(fx, 24, f"background:{p.get('color', '#ffffff')};mix-blend-mode:{p.get('blend', 'screen')};opacity:0;"))
            js.append(f'tl.fromTo("{sel}", {{opacity: 0}}, {{opacity: {_num(p.get("opacity", 0.9))}, duration: 0.012, ease: "none"}}, {_num(t0)});')
            js.append(f'tl.to("{sel}", {{opacity: 0, duration: {_num(decay)}, ease: "power2.out"}}, {_num(t0 + 0.012)});')
        elif ftype == "dip":
            body.append(fx_element(fx, 20, f"background:{p.get('color', '#000000')};opacity:0;"))
            js.append(f'tl.fromTo("{sel}", {{opacity: 0}}, {{opacity: {_num(p.get("to", 0.96))}, duration: {_num(dur_s)}, ease: "{_ease_js(p.get("ease", "in"))}"}}, {_num(t0)});')
        elif ftype in ("dim", "tint"):
            attack = min(int(p.get("attack_ms", 140)) / 1000.0, dur_s)
            release = min(int(p.get("release_ms", 200)) / 1000.0, max(0.0, dur_s - attack))
            if ftype == "tint":
                style = f"background:{p.get('color', '#ff2b2b')};mix-blend-mode:{p.get('blend', 'multiply')};opacity:0;"
            else:
                style = f"background:{p.get('color', '#000000')};opacity:0;"
            body.append(fx_element(fx, 22 if ftype == "tint" else 20, style))
            op = float(p.get("opacity", 0.5))
            js.append(f'tl.fromTo("{sel}", {{opacity: 0}}, {{opacity: {_num(op)}, duration: {_num(max(0.01, attack))}, ease: "power2.out"}}, {_num(t0)});')
            if release > 0:
                js.append(f'tl.to("{sel}", {{opacity: 0, duration: {_num(max(0.01, release))}, ease: "power2.in"}}, {_num(max(t0 + attack, end_s - release))});')
        elif ftype == "spotlight":
            attack = min(int(p.get("attack_ms", 160)) / 1000.0, dur_s)
            release = min(int(p.get("release_ms", 220)) / 1000.0, max(0.0, dur_s - attack))
            radius = float(p.get("radius", 20))
            dark = float(p.get("darkness", 0.78))
            outer = min(96.0, radius + 30.0)
            bg = (f"radial-gradient(circle at {_num(p.get('x', 50))}% {_num(p.get('y', 50))}%, "
                  f"{_rgba(p.get('color', '#000000'), 0)} 0%, {_rgba(p.get('color', '#000000'), 0)} {_num(radius)}%, "
                  f"{_rgba(p.get('color', '#000000'), dark)} {_num(outer)}%)")
            body.append(fx_element(fx, 21, f"background:{bg};opacity:0;"))
            js.append(f'tl.fromTo("{sel}", {{opacity: 0}}, {{opacity: 1, duration: {_num(max(0.01, attack))}, ease: "power2.out"}}, {_num(t0)});')
            if release > 0:
                js.append(f'tl.to("{sel}", {{opacity: 0, duration: {_num(max(0.01, release))}, ease: "power2.in"}}, {_num(max(t0 + attack, end_s - release))});')
        elif ftype == "vignette":
            strength = float(p.get("strength", 0.55))
            bg = (f"radial-gradient(ellipse at center, {_rgba(p.get('color', '#000000'), 0)} 34%, "
                  f"{_rgba(p.get('color', '#000000'), strength)} 100%)")
            static = fx["start_ms"] == 0 and fx["end_ms"] >= total - 2 and not fx.get("explicit_timing")
            body.append(fx_element(fx, 10, f"background:{bg};opacity:{_num(strength if static else 0)};"))
            if not static:
                attack = min(int(p.get("attack_ms", 120)) / 1000.0, dur_s)
                release = min(int(p.get("release_ms", 180)) / 1000.0, max(0.0, dur_s - attack))
                js.append(f'tl.fromTo("{sel}", {{opacity: 0}}, {{opacity: {_num(strength)}, duration: {_num(max(0.01, attack))}, ease: "power2.out"}}, {_num(t0)});')
                if release > 0:
                    js.append(f'tl.to("{sel}", {{opacity: 0, duration: {_num(max(0.01, release))}, ease: "power2.in"}}, {_num(max(t0 + attack, end_s - release))});')
        elif ftype == "pulse":
            decay = max(60, int(p.get("decay_ms", 150))) / 1000.0
            every = int(p.get("every_ms", 0) or 0)
            if every > 0:
                hits = list(range(fx["start_ms"], fx["end_ms"], every))
            else:
                hits = [b for b in beat_times if fx["start_ms"] - 20 <= b < fx["end_ms"]]
                if not hits:
                    hits = list(range(fx["start_ms"], fx["end_ms"], 600))
            body.append(fx_element(fx, 23, f"background:{p.get('color', '#ffffff')};mix-blend-mode:{p.get('blend', 'screen')};opacity:0;"))
            for b in hits[:160]:
                bt = b / 1000.0
                js.append(f'tl.fromTo("{sel}", {{opacity: 0}}, {{opacity: {_num(p.get("opacity", 0.16))}, duration: 0.03, ease: "power1.out"}}, {_num(bt)});')
                js.append(f'tl.to("{sel}", {{opacity: 0, duration: {_num(decay)}, ease: "power2.out"}}, {_num(bt + 0.03)});')
        elif ftype == "glitchbars":
            bg = ("background:linear-gradient(to right,#ffffff 0 12.5%,#3b0a6e 12.5% 45%,#000000 45% 100%) 0 75%/100% 25% no-repeat,"
                  "linear-gradient(to right,#b800c0 0 33.333%,#000000 33.333% 66.666%,#00b7c7 66.666% 100%) 0 69%/100% 6% no-repeat,"
                  "linear-gradient(to right,#00b7c7 0 33.333%,#00c400 33.333% 66.666%,#b800c0 66.666% 100%) 0 0/100% 69% no-repeat,#000000;")
            body.append(fx_element(fx, 40, bg))
        elif ftype == "crt":
            rng = random.Random(zlib.crc32(str(fx["id"]).encode()))
            embers = []
            for _ in range(int(p.get("embers", 24))):
                ex = rng.uniform(2, 98)
                ey = rng.uniform(8, 96)
                es = rng.uniform(2.0, 5.5) * k
                eo = rng.uniform(0.35, 0.9)
                embers.append(
                    f'<span class="ember" style="left:{ex:.2f}%;top:{ey:.2f}%;width:{es:.1f}px;height:{es:.1f}px;'
                    f'background:{p.get("color", "#ff2b3a")};opacity:{eo:.2f};box-shadow:0 0 {es * 3:.1f}px {p.get("color", "#ff2b3a")};"></span>'
                )
            body.append(fx_element(fx, 45, f"opacity:{_num(p.get('opacity', 0.9))};", "".join(embers)))
            if p.get("flicker", True):
                # a few deterministic flicker bursts
                n_flick = max(2, int(dur_s / 0.45))
                for i in range(n_flick):
                    ft = t0 + 0.18 + i * (dur_s - 0.2) / max(1, n_flick)
                    op = float(p.get("opacity", 0.9))
                    js.append(f'tl.to("{sel}", {{keyframes:[{{opacity:{_num(op * 0.68)},duration:0.04}},{{opacity:{_num(op)},duration:0.05}},'
                              f'{{opacity:{_num(op * 0.82)},duration:0.03}},{{opacity:{_num(op)},duration:0.08}}]}}, {_num(ft)});')
            # embers drift upward and twinkle
            js.append(f'tl.fromTo("{sel} .ember", {{y: 0, opacity: 0.85}}, {{y: -{_num(90 * k)}, opacity: 0.15, duration: {_num(dur_s)}, ease: "none", stagger: 0.03}}, {_num(t0)});')
        elif ftype == "shake":
            cid = fx.get("clip_id")
            if not cid:
                continue
            wrap = f"#wrap-{cid}"
            rng = random.Random(zlib.crc32(str(fx["id"]).encode()))
            amp = float(p.get("amplitude", 18)) * k
            steps = max(3, int(p.get("steps", 8)))
            step_s = max(0.02, dur_s / steps)
            decay = bool(p.get("decay", True))
            for i in range(steps):
                f = (1.0 - i / steps) if decay else 1.0
                dx = round(rng.uniform(-1, 1) * amp * f, 1)
                dy = round(rng.uniform(-1, 1) * amp * f, 1)
                js.append(f'tl.to("{wrap}", {{x: {_num(dx)}, y: {_num(dy)}, duration: {_num(step_s)}, ease: "power1.inOut"}}, {_num(t0 + i * step_s)});')
            js.append(f'tl.to("{wrap}", {{x: 0, y: 0, duration: 0.08, ease: "power2.out"}}, {_num(t0 + steps * step_s)});')
        elif ftype == "zoom":
            cid = fx.get("clip_id")
            if not cid:
                continue
            wrap = f"#wrap-{cid}"
            scale = float(p.get("scale", 1.12))
            attack = max(0.03, int(p.get("attack_ms", 150)) / 1000.0)
            settle = max(0.05, int(p.get("settle_ms", 320)) / 1000.0)
            js.append(f'tl.fromTo("{wrap}", {{scale: 1}}, {{scale: {_num(scale)}, duration: {_num(attack)}, ease: "power3.out"}}, {_num(t0)});')
            if p.get("mode", "punch") == "punch":
                js.append(f'tl.to("{wrap}", {{scale: 1, duration: {_num(settle)}, ease: "power2.out"}}, {_num(t0 + attack)});')
            elif end_s < clip_by_id[cid]["end_ms"] / 1000.0 - 0.02:
                js.append(f'tl.to("{wrap}", {{scale: 1, duration: {_num(settle)}, ease: "power2.inOut"}}, {_num(end_s)});')
        else:
            raise InputError(f"Unknown FX type: {ftype}. Choose one of: {', '.join(FX_TYPES)}")

    # ---- text overlays ---------------------------------------------------
    for txt in resolved["text"]:
        style = txt.get("style", "meme")
        if style not in TEXT_STYLES:
            raise InputError(f"Unknown text style {style!r}. Choose one of: {', '.join(TEXT_STYLES)}")
        params = dict(TEXT_DEFAULTS.get(style, {}))
        params.update(txt.get("params") or {})
        for key in ("color", "size", "position", "rotation", "word_ms", "max_chars", "top", "bottom", "left"):
            if txt.get(key) is not None:
                params[key] = txt[key]
        raw_text = str(txt.get("text", ""))
        t0 = txt["start_ms"] / 1000.0
        dur_s = max(0.05, txt["duration_ms"] / 1000.0)
        end_s = t0 + dur_s
        tid = txt["id"]
        color = params.get("color", "#ffffff")
        if style == "meme":
            size = float(params.get("size", 210)) * k
            size *= min(1.0, 10.0 / max(1, len(raw_text)))
            stroke = max(6, int(round(size * 0.075)))
            rot = float(params.get("rotation", -3))
            body.append(
                f'  <div class="clip fx txt meme-wrap" id="txt-{tid}" data-start="{_sec(txt["start_ms"])}" data-duration="{_sec(txt["duration_ms"])}" style="z-index:{z_text};">'
                f'<span class="pop meme" id="txt-{tid}-pop" style="font-size:{size:.1f}px;color:{color};--stroke:{stroke};-webkit-text-stroke:{stroke}px #000;">{_esc(raw_text)}</span></div>'
            )
            js.append(f'tl.fromTo("#txt-{tid}-pop", {{scale: 0.42, opacity: 0, rotation: {_num(rot - 5)}, y: {_num(24 * k)}}}, '
                      f'{{scale: 1, opacity: 1, rotation: {_num(rot)}, y: 0, duration: 0.26, ease: "back.out(1.7)"}}, {_num(t0)});')
            if dur_s > 0.45:
                js.append(f'tl.to("#txt-{tid}-pop", {{scale: 1.06, duration: 0.09, ease: "power1.inOut"}}, {_num(max(t0 + 0.3, end_s - 0.32))});')
                js.append(f'tl.to("#txt-{tid}-pop", {{scale: 1, duration: 0.1, ease: "power1.out"}}, {_num(max(t0 + 0.39, end_s - 0.23))});')
            js.append(f'tl.to("#txt-{tid}-pop", {{opacity: 0, duration: 0.1, ease: "power1.in"}}, {_num(max(t0 + 0.2, end_s - 0.11))});')
        elif style == "pov":
            size = float(params.get("size", 92)) * k
            stroke = max(6, int(round(size * 0.15)))
            top = params.get("top")
            top = int(top) if top is not None else int(round(H * 0.065))
            max_chars = int(params.get("max_chars", 17))
            lines = _wrap_pov(raw_text, max_chars)
            inner = "".join(f'<span class="line">{_esc(line)}</span>' for line in lines)
            body.append(
                f'  <div class="clip fx txt pov-wrap" id="txt-{tid}" data-start="{_sec(txt["start_ms"])}" data-duration="{_sec(txt["duration_ms"])}" style="z-index:{z_text};padding-top:{top}px;">'
                f'<span class="pop pov" id="txt-{tid}-pop" style="font-size:{size:.1f}px;color:{color};-webkit-text-stroke:{stroke}px #000;">{inner}</span></div>'
            )
            js.append(f'tl.fromTo("#txt-{tid}-pop", {{scale: 1.16, opacity: 0}}, {{scale: 1, opacity: 1, duration: 0.2, ease: "back.out(1.7)"}}, {_num(t0)});')
            if end_s < total / 1000.0 - 0.05:
                js.append(f'tl.to("#txt-{tid}-pop", {{opacity: 0, duration: 0.12, ease: "power1.in"}}, {_num(max(t0 + 0.22, end_s - 0.13))});')
        elif style == "glitch":
            words = [w for w in raw_text.split() if w]
            if not words:
                continue
            size = float(params.get("size", 190)) * k
            # shrink long words to fit the canvas
            longest = max(len(w) for w in words)
            if longest > 8:
                size *= 8.0 / longest
            word_ms = float(params.get("word_ms") or (txt["duration_ms"] / len(words)))
            word_s = word_ms / 1000.0
            split = max(2, int(round(size * 0.025)))
            spans = []
            for i, word in enumerate(words):
                spans.append(
                    f'<span class="gw" id="txt-{tid}-w{i}" style="font-size:{size:.1f}px;color:{color};margin-top:-{size * 0.5:.0f}px;'
                    f'text-shadow:{split}px 0 rgba(0,229,255,0.75),-{split}px 0 rgba(255,43,58,0.9),0 0 {int(size * 0.16)}px rgba(255,43,58,0.85),0 0 {int(size * 0.5)}px rgba(255,43,58,0.5);">{_esc(word)}</span>'
                )
            body.append(
                f'  <div class="clip fx txt glitch-wrap" id="txt-{tid}" data-start="{_sec(txt["start_ms"])}" data-duration="{_sec(txt["duration_ms"])}" style="z-index:{z_text};">'
                + "".join(spans) + "</div>"
            )
            rng = random.Random(zlib.crc32(str(tid).encode()))
            for i, _word in enumerate(words):
                wt = t0 + i * word_s
                wsel = f"#txt-{tid}-w{i}"
                jx = round(rng.uniform(-10, 10) * k, 1)
                jr = round(rng.uniform(-2.5, 2.5), 1)
                js.append(f'tl.fromTo("{wsel}", {{opacity: 0, scale: 1.22, x: {_num(jx)}, skewX: {_num(jr)}}}, '
                          f'{{opacity: 1, scale: 1, x: 0, skewX: 0, duration: 0.09, ease: "power3.out"}}, {_num(wt)});')
                js.append(f'tl.to("{wsel}", {{opacity: 0.35, duration: 0.03, ease: "none"}}, {_num(wt + 0.1)});')
                js.append(f'tl.to("{wsel}", {{opacity: 1, duration: 0.04, ease: "none"}}, {_num(wt + 0.13)});')
                hide_t = wt + word_s - 0.05
                if i == len(words) - 1:
                    hide_t = end_s - 0.08
                js.append(f'tl.to("{wsel}", {{opacity: 0, duration: 0.06, ease: "power1.in"}}, {_num(max(wt + 0.15, hide_t))});')
        elif style in ("label", "subtitle"):
            size = float(params.get("size", 40 if style == "label" else 46)) * k
            pos = params.get("position", "top-left" if style == "label" else "bottom")
            if style == "label":
                if pos == "top-right":
                    place = f"align-items:flex-start;justify-content:flex-end;padding:{int(H * 0.105)}px {int(60 * k)}px 0 0;"
                elif pos == "bottom-left":
                    place = f"align-items:flex-end;justify-content:flex-start;padding:0 0 {int(H * 0.26)}px {int(60 * k)}px;"
                else:
                    place = f"align-items:flex-start;justify-content:flex-start;padding:{int(H * 0.105)}px 0 0 {int(60 * k)}px;"
                cls = "label"
            else:
                bottom = params.get("bottom")
                bottom = int(bottom) if bottom is not None else int(round(H * 0.23))
                place = f"align-items:flex-end;justify-content:center;padding-bottom:{bottom}px;"
                cls = "subtitle"
            body.append(
                f'  <div class="clip fx txt {style}-wrap" id="txt-{tid}" data-start="{_sec(txt["start_ms"])}" data-duration="{_sec(txt["duration_ms"])}" style="z-index:{z_text};{place}">'
                f'<span class="pop {cls}" id="txt-{tid}-pop" style="font-size:{size:.1f}px;color:{color};">{_esc(raw_text)}</span></div>'
            )
            js.append(f'tl.fromTo("#txt-{tid}-pop", {{opacity: 0, y: {_num(-16 * k)}}}, {{opacity: 1, y: 0, duration: 0.2, ease: "power2.out"}}, {_num(t0)});')
            js.append(f'tl.to("#txt-{tid}-pop", {{opacity: 0, duration: 0.12, ease: "power1.in"}}, {_num(max(t0 + 0.22, end_s - 0.13))});')

    # ---- music -----------------------------------------------------------
    if music_rel:
        m = resolved["music"]
        gain = float(m.get("gain", 0.8))
        fade_in = int(m.get("fade_in_ms", 150) or 0)
        fade_out = int(m.get("fade_out_ms", 600) or 0)
        attrs = [
            'id="music"', 'class="clip"', f'src="{_esc(music_rel)}"', 'data-start="0"',
            f'data-duration="{_sec(total)}"', f'data-volume="{_num(gain)}"',
        ]
        if fade_in > 0:
            attrs.append(f'data-fade-in="{_num(fade_in / 1000.0)}"')
        if fade_out > 0:
            attrs.append(f'data-fade-out="{_num(fade_out / 1000.0)}"')
        # duck automation lane
        points = []
        for d in m.get("ducks") or []:
            at = d["at_ms"] / 1000.0
            amount = float(d.get("amount", 0.35))
            attack = int(d.get("attack_ms", 120)) / 1000.0
            release = int(d.get("release_ms", 350)) / 1000.0
            hold = int(d.get("hold_ms", 800)) / 1000.0
            points.extend([
                (max(0.0, at - attack), 1.0), (at, amount), (at + hold, amount), (at + hold + release, 1.0),
            ])
        if points:
            points.sort(key=lambda p: p[0])
            # ensure the lane starts at full level and stays in range
            merged = []
            for t, v in points:
                t = min(max(0.0, t), total / 1000.0)
                if merged and abs(merged[-1][0] - t) < 0.004:
                    merged[-1] = (t, v)
                else:
                    merged.append((t, v))
            if not merged or merged[0][0] > 0:
                merged.insert(0, (0.0, 1.0))
            lane = {"version": 1, "lanes": [{"target": "volume", "points": [{"t": round(t, 3), "v": round(v, 3)} for t, v in merged]}]}
            attrs.append(f"data-automation=\"{_json_attr(lane)}\"")
        body.append(f'  <audio {" ".join(attrs)}></audio>')

    # ---- sfx -------------------------------------------------------------
    for sfx in resolved["sfx"]:
        if not sfx.get("file"):
            continue
        start_ms = max(0, int(sfx["start_ms"]))
        dur_ms = int(sfx["duration_ms"])
        if start_ms + dur_ms > total:
            dur_ms = max(50, total - start_ms)
        vol = float(sfx.get("volume", 1.0))
        body.append(
            f'  <audio id="sfx-{sfx["id"]}" class="clip" src="{_esc(sfx["file"])}" data-start="{_sec(start_ms)}" '
            f'data-duration="{_sec(dur_ms)}" data-volume="{_num(vol)}"></audio>'
        )

    # ---- managed layer markers + timeline --------------------------------
    body.append("  <!-- cutline:begin layer -->\n  <!-- cutline:end layer -->")
    script = "const tl = gsap.timeline({ paused: true });\n" + "\n".join(js) + "\nwindow.__timelines = window.__timelines || {};\nwindow.__timelines[\"main\"] = tl;"

    doc = f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8" />
<title>{title}</title>
<script src="./vendor/gsap.min.js"></script>
<style>{css}</style>
<!-- cutline:begin styles -->
<!-- cutline:end styles -->
</head>
<body>
<div id="root" data-composition-id="main" data-start="0" data-duration="{_sec(total)}" data-fps="{FPS}" data-width="{W}" data-height="{H}">
{chr(10).join(body)}
</div>
<script>
{script}
</script>
</body>
</html>
"""
    return doc


# ---------------------------------------------------------------------------
# Build
# ---------------------------------------------------------------------------

def _canvas_from_plan(plan):
    canvas = plan.get("canvas") or {}
    W = int(canvas.get("width") or 1080)
    H = int(canvas.get("height") or 1920)
    FPS = int(canvas.get("fps") or DEFAULT_FPS)
    if W <= 0 or H <= 0 or FPS <= 0:
        raise InputError("Canvas width, height and fps must be positive")
    return W, H, FPS


def build_piece(project, plan=None, *, action="gaming build"):
    """Regenerate index.html + project.json + gaming.json from the plan."""
    plan = _normalize_plan(copy.deepcopy(plan if plan is not None else load_plan(project)))
    src = plan.get("source") or {}
    src_file = src.get("file")
    if not src_file or not (project.root / src_file).is_file():
        raise InputError(f"Source video missing: {src_file}. Run `cutline gaming new` or fix source.file in gaming.json.")
    src_info = probe_video(project.root / src_file)
    src.update({
        "duration_ms": src_info["duration_ms"], "width": src_info["width"], "height": src_info["height"],
        "fps": src_info["fps"], "has_audio": src_info["has_audio"],
    })
    W, H, FPS = _canvas_from_plan(plan)
    if not plan.get("clips"):
        raise InputError("No clips in the gaming plan. Add one with `cutline gaming clip add --in 0 --out 3.5`.")

    # 1) total + music bed (looped to length if needed)
    resolved0 = resolve_timeline(plan)
    total = resolved0["total_ms"]
    if total <= 0:
        raise InputError("The gaming plan resolves to 0 ms; check clip ranges.")
    music_rel, music_dur = _prepare_music_file(project, plan, total)
    # 2) SFX alignment (updates plan items), then resolve again
    for sfx in plan.get("sfx") or []:
        if sfx.get("file") or sfx.get("raw_file"):
            _prepare_sfx_file(project, sfx)
    resolved = resolve_timeline(plan)
    # 3) pre-cut clips
    for clip in resolved["clips"]:
        clip["video_file"] = _prepare_clip(project, plan, clip, W, H, FPS, src_info)
    # 4) beats for pulse fx
    beats_doc = load_music_beats(project) if music_rel else None
    beat_times = _beat_times(beats_doc)
    # 5) HTML
    html_text = _render_html(plan, resolved, music_rel=music_rel, music_dur=music_dur, W=W, H=H, FPS=FPS, beat_times=beat_times)
    base_bytes = html_text.encode("utf-8")

    project_data = project.load_project()
    project_data = copy.deepcopy(project_data)
    project_data["canvas"] = {"width": W, "height": H, "fps": FPS, "duration_ms": total}
    project_data["name"] = plan.get("name") or project_data.get("name") or project.root.name
    project_data["engine"] = "hyperframes"
    project_data["entry"] = "index.html"
    project_data["audio"] = None
    validate_project(project_data)

    state = project.load_state()
    managed_state = copy.deepcopy(state)
    generated = managed_mod.apply_state(project_data, managed_state, project.root, overrides={"index.html": base_bytes})
    final_html = generated.get("index.html", base_bytes)

    skill_info = {
        "name": GAMING_SKILL_NAME,
        "version": (json.loads((skill_dir() / "tokens.json").read_text(encoding="utf-8")).get("version")
                    if (skill_dir() / "tokens.json").is_file() else 1),
        "skill_dir": str(skill_dir()),
        "enabled": True,
        "enabled_at": _now(),
    }
    build_info = {
        "built_at": _now(),
        "total_ms": total,
        "clips": len(resolved["clips"]),
        "fx": len(resolved["fx"]),
        "sfx": len(resolved["sfx"]),
        "text": len(resolved["text"]),
        "music": bool(music_rel),
    }

    def mutate_state(current):
        current["managed"] = copy.deepcopy(managed_state.get("managed") or {"files": {}})
        current["gaming_skill"] = skill_info
        current["gaming"] = build_info
        return current

    files = {
        ".cutline/project.json": (json.dumps(project_data, indent=2, ensure_ascii=False) + "\n").encode("utf-8"),
        ".cutline/gaming.json": _plan_bytes(plan),
        "index.html": final_html,
    }

    def file_mutator(_project):
        return files

    result = commit(project, action, state_mutator=mutate_state, file_mutator=file_mutator, apply=False)
    from .indexer import reindex
    index = reindex(project)
    issues = plan_issues(project, plan, resolved)
    return {
        "built": True,
        "revision": result.get("revision"),
        "unchanged": bool(result.get("unchanged")),
        "total_ms": total,
        "canvas": {"width": W, "height": H, "fps": FPS},
        "clips": [
            {"id": c["id"], "start_ms": c["start_ms"], "end_ms": c["end_ms"], "duration_ms": c["duration_ms"],
             "src_in_ms": c["src_in_ms"], "src_out_ms": c["src_out_ms"], "speed": round(c["speed"], 4),
             "label": c.get("label"), "grade": (c.get("grade") or {}).get("preset") if isinstance(c.get("grade"), dict) else c.get("grade"),
             "fade_out": c.get("fade_out"), "blur_in_ms": c.get("blur_in_ms") or 0}
            for c in resolved["clips"]
        ],
        "fx": [{"id": f["id"], "type": f["type"], "start_ms": f["start_ms"], "end_ms": f["end_ms"], "params": _fx_params(f)} for f in resolved["fx"]],
        "sfx": [{"id": s["id"], "name": s.get("name"), "target_ms": s["target_ms"], "start_ms": s["start_ms"],
                 "end_ms": s["end_ms"], "offset_ms": s["offset_ms"], "onset_ms": s.get("aligned_onset_ms")} for s in resolved["sfx"]],
        "text": [{"id": t["id"], "style": t.get("style"), "text": t.get("text"), "start_ms": t["start_ms"], "end_ms": t["end_ms"]} for t in resolved["text"]],
        "music": {"file": music_rel, "duration_ms": music_dur, "gain": (resolved["music"] or {}).get("gain"),
                  "ducks": len((resolved["music"] or {}).get("ducks") or [])} if music_rel else None,
        "beats": {"tempo_bpm": (beats_doc or {}).get("tempo_bpm"), "count": len(beat_times)} if beats_doc else None,
        "scenes": len(index.get("scenes") or []),
        "issues": issues,
        "plan": plan,
        "resolved": resolved,
    }


def _strip_build(res):
    """Drop the big internal plan/resolved blobs before returning to the CLI."""
    out = {k: v for k, v in res.items() if k not in ("plan", "resolved")}
    return out


# ---------------------------------------------------------------------------
# Anchors from CLI-style arguments
# ---------------------------------------------------------------------------

def make_anchor(project, plan, *, at_src=None, at_ms=None, at_beat=None, at_clip=None, clip=None, offset_ms=0):
    if at_src is not None:
        return {"src_ms": _ms(at_src)}
    if at_ms is not None:
        return {"timeline_ms": _ms(at_ms)}
    if at_beat is not None:
        beats = load_music_beats(project)
        times = _beat_times(beats)
        if not times:
            raise InputError("No music beats found. Run `cutline gaming music set --file TRACK` first or anchor to source/timeline time.", code="gaming_beat_anchor")
        try:
            idx = int(at_beat)
        except (TypeError, ValueError) as exc:
            raise InputError("--at-beat must be a 1-based beat number") from exc
        if idx < 1 or idx > len(times):
            raise InputError(f"--at-beat {idx} is out of range (1..{len(times)})")
        return {"timeline_ms": int(times[idx - 1]), "beat": idx}
    cid = at_clip or clip
    if cid:
        if not any(c.get("id") == cid for c in plan.get("clips") or []):
            raise InputError(f"Clip not found for anchor: {cid}")
        return {"clip_id": cid, "offset_ms": int(offset_ms or 0)}
    return None


# ---------------------------------------------------------------------------
# Plan edit operations
# ---------------------------------------------------------------------------

def _commit_plan(project, plan, action, *, build=True):
    if build:
        res = build_piece(project, plan, action=action)
        return _strip_build(res)
    result = commit(project, action, file_mutator=lambda _p: {".cutline/gaming.json": _plan_bytes(plan)}, apply=False)
    return {"built": False, "revision": result.get("revision"), "unchanged": bool(result.get("unchanged"))}


def _source_duration(project, plan):
    src = plan.get("source") or {}
    path = project.root / str(src.get("file") or "")
    if path.is_file():
        info = probe_video(path)
        src.update({"duration_ms": info["duration_ms"], "has_audio": info["has_audio"]})
        return info["duration_ms"], info["has_audio"]
    return int(src.get("duration_ms") or 0), bool(src.get("has_audio"))


def _resolve_speed(project, plan, src_in, src_out, *, speed=None, fit_beats=None, fit_ms=None):
    """Return (speed, dur_ms_or_None)."""
    span = int(src_out) - int(src_in)
    if span <= 0:
        raise InputError("Clip out point must be after its in point")
    if sum(x is not None for x in (speed, fit_beats, fit_ms)) > 1:
        raise InputError("Use only one of --speed, --fit-beats, or --fit-ms")
    if fit_beats is not None:
        beats = load_music_beats(project)
        period = _beat_period_ms(beats)
        if not period:
            raise InputError("No music tempo found. Run `cutline gaming music set --file TRACK` first, or use --fit-ms / --speed.", code="gaming_beat_anchor")
        target = int(round(float(fit_beats) * period))
        if target < 200:
            raise InputError(f"--fit-beats {fit_beats} gives {target} ms, below the 200 ms minimum")
        return span / float(target), target
    if fit_ms is not None:
        target = int(fit_ms)
        if target < 200:
            raise InputError("--fit-ms must be at least 200")
        return span / float(target), target
    if speed is not None:
        s = float(speed)
        if s < 0.05 or s > 8:
            raise InputError("--speed must be between 0.05 and 8")
        return s, None
    return 1.0, None


def add_clip(project, *, src_in, src_out=None, dur=None, speed=None, fit_beats=None, fit_ms=None,
             label=None, after=None, index=None, grade=None, grade_intensity=1.0, audio=None,
             fade_out=None, fade_ease="in", fade_start_ms=0, blur_in_ms=None, build=True):
    plan = load_plan(project)
    src_dur, has_audio = _source_duration(project, plan)
    t_in = _ms(src_in)
    if src_out is None and dur is not None:
        t_out = t_in + _ms(dur)
    elif src_out is not None:
        t_out = _ms(src_out)
    else:
        raise InputError("clip add needs --out (source out time) or --dur (seconds)")
    if t_in < 0 or t_out <= t_in:
        raise InputError(f"Invalid source range: {t_in} -> {t_out} ms")
    if t_out > src_dur + 2:
        raise InputError(f"Source out {t_out} ms is past the end of the source ({src_dur} ms)")
    spd, dur_ms = _resolve_speed(project, plan, t_in, t_out, speed=speed, fit_beats=fit_beats, fit_ms=fit_ms)
    defaults = plan.get("defaults") or {}
    if grade is None:
        grade = defaults.get("grade")
    if grade in ("none", "off", "clean", None):
        grade_obj = None if grade in ("none", "off", None) else {"preset": "clean", "intensity": 1.0}
    else:
        if grade not in GRADE_PRESETS:
            raise InputError(f"Unknown grade preset {grade!r}. Choose: {', '.join(GRADE_NAMES)}")
        grade_obj = {"preset": grade, "intensity": float(grade_intensity)}
    # template bedwars: montage clips (not the first clip) default to a fade-to-black
    fo = None
    if fade_out is None and len(plan.get("clips") or []) > 0 and defaults.get("fade_out"):
        fo = dict(defaults["fade_out"])
    elif fade_out not in (None, "off", "none", False):
        fo = {"to": float(fade_out), "ease": fade_ease, "start_ms": int(fade_start_ms)}
    if blur_in_ms is None:
        blur_in_ms = int(defaults.get("blur_in_ms") or 0)
    default_audio = bool(defaults.get("clip_audio", True)) and bool(has_audio)
    clip = {
        "id": _next_id(plan, "clips", "c"),
        "src_in_ms": t_in, "src_out_ms": t_out,
        "speed": round(spd, 6), "label": label or "",
        "audio": default_audio if audio is None else bool(audio),
        "grade": grade_obj,
        "blur_in_ms": int(blur_in_ms or 0),
    }
    if dur_ms:
        clip["dur_ms"] = int(dur_ms)
    if fo:
        clip["fade_out"] = fo
    clips = plan.setdefault("clips", [])
    if after:
        pos = next((i + 1 for i, c in enumerate(clips) if c["id"] == after), None)
        if pos is None:
            raise InputError(f"--after clip not found: {after}")
        clips.insert(pos, clip)
    elif index is not None:
        clips.insert(max(0, min(int(index), len(clips))), clip)
    else:
        clips.append(clip)
    res = _commit_plan(project, plan, f"gaming clip add {clip['id']}", build=build)
    res["clip"] = clip
    return res


def set_clip(project, clip_id, *, src_in=None, src_out=None, dur=None, speed=None, fit_beats=None,
             fit_ms=None, label=None, grade=None, grade_intensity=None, audio=None,
             fade_out=None, fade_ease=None, fade_start_ms=None, blur_in_ms=None, build=True):
    plan = load_plan(project)
    clip = _find(plan, "clips", clip_id, "Clip")
    src_dur, _has_audio = _source_duration(project, plan)
    t_in = _ms(src_in) if src_in is not None else int(clip["src_in_ms"])
    if src_out is not None:
        t_out = _ms(src_out)
    elif dur is not None:
        t_out = t_in + _ms(dur)
    else:
        t_out = int(clip["src_out_ms"])
    if t_in < 0 or t_out <= t_in or t_out > src_dur + 2:
        raise InputError(f"Invalid source range: {t_in} -> {t_out} ms (source is {src_dur} ms)")
    timing_changed = (t_in != clip["src_in_ms"] or t_out != clip["src_out_ms"])
    if fit_beats is not None or fit_ms is not None:
        spd, dur_ms = _resolve_speed(project, plan, t_in, t_out, fit_beats=fit_beats, fit_ms=fit_ms)
        clip["speed"] = round(spd, 6)
        clip["dur_ms"] = int(dur_ms)
    elif speed is not None:
        spd, _ = _resolve_speed(project, plan, t_in, t_out, speed=speed)
        clip["speed"] = round(spd, 6)
        clip.pop("dur_ms", None)
    elif timing_changed and clip.get("dur_ms"):
        # keep the explicit duration, recompute speed for the new span
        clip["speed"] = round((t_out - t_in) / float(clip["dur_ms"]), 6)
    clip["src_in_ms"], clip["src_out_ms"] = t_in, t_out
    if label is not None:
        clip["label"] = label
    if audio is not None:
        clip["audio"] = bool(audio)
    if grade is not None:
        if grade in ("none", "off"):
            clip["grade"] = None
        else:
            if grade not in GRADE_PRESETS:
                raise InputError(f"Unknown grade preset {grade!r}. Choose: {', '.join(GRADE_NAMES)}")
            intensity = float(grade_intensity if grade_intensity is not None else (clip.get("grade") or {}).get("intensity", 1.0))
            clip["grade"] = {"preset": grade, "intensity": intensity}
    elif grade_intensity is not None:
        if clip.get("grade"):
            clip["grade"]["intensity"] = float(grade_intensity)
        else:
            clip["grade"] = {"preset": "clean", "intensity": float(grade_intensity)}
    if fade_out is not None:
        if fade_out in ("off", "none", False) or float(fade_out) <= 0:
            clip.pop("fade_out", None)
        else:
            fo = clip.get("fade_out") or {"to": 0.96, "ease": "in", "start_ms": 0}
            fo["to"] = float(fade_out)
            if fade_ease is not None:
                fo["ease"] = fade_ease
            if fade_start_ms is not None:
                fo["start_ms"] = int(fade_start_ms)
            clip["fade_out"] = fo
    elif fade_ease is not None or fade_start_ms is not None:
        if clip.get("fade_out"):
            if fade_ease is not None:
                clip["fade_out"]["ease"] = fade_ease
            if fade_start_ms is not None:
                clip["fade_out"]["start_ms"] = int(fade_start_ms)
    if blur_in_ms is not None:
        clip["blur_in_ms"] = max(0, int(blur_in_ms))
    res = _commit_plan(project, plan, f"gaming clip set {clip_id}", build=build)
    res["clip"] = clip
    return res


def remove_clip(project, clip_id, *, build=True):
    plan = load_plan(project)
    clip = _find(plan, "clips", clip_id, "Clip")
    plan["clips"] = [c for c in plan["clips"] if c["id"] != clip_id]
    # drop fx anchored to this clip directly (src anchors may still resolve to other clips)
    plan["fx"] = [f for f in plan.get("fx") or [] if (f.get("anchor") or {}).get("clip_id") != clip_id]
    # With zero clips left there is nothing to compose: save the plan now and
    # let the next `clip add` (or `gaming build`) regenerate index.html.
    if not plan["clips"]:
        build = False
    res = _commit_plan(project, plan, f"gaming clip remove {clip_id}", build=build)
    res["removed"] = clip["id"]
    return res


def move_clip(project, clip_id, index, *, build=True):
    plan = load_plan(project)
    _find(plan, "clips", clip_id, "Clip")
    clips = plan["clips"]
    item = next(c for c in clips if c["id"] == clip_id)
    clips.remove(item)
    pos = max(0, min(int(index), len(clips)))
    clips.insert(pos, item)
    res = _commit_plan(project, plan, f"gaming clip move {clip_id}", build=build)
    res["index"] = pos
    return res


def split_clip(project, clip_id, at_src, *, build=True):
    plan = load_plan(project)
    clip = _find(plan, "clips", clip_id, "Clip")
    at = _ms(at_src)
    if not (clip["src_in_ms"] < at < clip["src_out_ms"]):
        raise InputError(f"--at-src {at} ms is not inside clip {clip_id} ({clip['src_in_ms']}-{clip['src_out_ms']} ms)")
    speed = float(clip.get("speed") or 1.0)
    total_dur = int(clip.get("dur_ms") or round((clip["src_out_ms"] - clip["src_in_ms"]) / speed))
    left_dur = max(1, int(round((at - clip["src_in_ms"]) / speed)))
    left_dur = min(total_dur - 1, left_dur)
    right_dur = total_dur - left_dur
    right = copy.deepcopy(clip)
    right["id"] = _next_id(plan, "clips", "c")
    right["src_in_ms"] = at
    right["dur_ms"] = right_dur
    right["speed"] = round((clip["src_out_ms"] - at) / float(right_dur), 6)
    right["blur_in_ms"] = 0
    right["label"] = (clip.get("label") or clip_id) + " (2)"
    # fade_out belongs to the end of the shot -> move to the right half
    right["fade_out"] = clip.get("fade_out")
    clip.pop("fade_out", None)
    clip["src_out_ms"] = at
    clip["dur_ms"] = left_dur
    clip["speed"] = round((at - clip["src_in_ms"]) / float(left_dur), 6)
    clips = plan["clips"]
    clips.insert(clips.index(clip) + 1, right)
    res = _commit_plan(project, plan, f"gaming clip split {clip_id}", build=build)
    res["clips"] = [clip, right]
    return res


def snap_clip(project, clip_id, *, to_beat=True, build=True):
    plan = load_plan(project)
    resolved = resolve_timeline(plan)
    clip = next((c for c in resolved["clips"] if c["id"] == clip_id), None)
    if clip is None:
        raise NotFoundError(f"Clip not found: {clip_id}")
    beats = load_music_beats(project)
    times = _beat_times(beats)
    if not times:
        raise InputError("No music beats found. Run `cutline gaming music set --file TRACK` first.", code="gaming_beat_anchor")
    end = clip["end_ms"]
    b, delta = nearest_beat_ms(times, end)
    new_dur = b - clip["start_ms"]
    if new_dur < 200:
        raise InputError(f"Snapping {clip_id} to beat {b} ms would make it {new_dur} ms (minimum 200 ms)")
    span = clip["src_out_ms"] - clip["src_in_ms"]
    target_clip = _find(plan, "clips", clip_id, "Clip")
    target_clip["dur_ms"] = int(new_dur)
    target_clip["speed"] = round(span / float(new_dur), 6)
    res = _commit_plan(project, plan, f"gaming clip snap {clip_id}", build=build)
    res.update({"clip_id": clip_id, "from_ms": end, "to_ms": b, "delta_ms": delta, "duration_ms": int(new_dur), "speed": target_clip["speed"]})
    return res


def look_set(project, clip_id, *, preset, intensity=1.0, vignette=None, grain=None, bloom=None, build=True):
    plan = load_plan(project)
    if preset not in GRADE_PRESETS and preset not in ("none", "off"):
        raise InputError(f"Unknown grade preset {preset!r}. Choose: {', '.join(GRADE_NAMES)}")
    targets = plan["clips"] if clip_id in ("all", "*") else [_find(plan, "clips", clip_id, "Clip")]
    for clip in targets:
        if preset in ("none", "off"):
            clip["grade"] = None
        else:
            g = {"preset": preset, "intensity": float(intensity)}
            if vignette is not None:
                g["vignette"] = float(vignette)
            if grain is not None:
                g["grain"] = float(grain)
            if bloom is not None:
                g["bloom"] = float(bloom)
            clip["grade"] = g
    res = _commit_plan(project, plan, f"gaming look {clip_id}", build=build)
    res["clips"] = [c["id"] for c in targets]
    return res


# ---- FX ------------------------------------------------------------------

def _coerce_param(value):
    if isinstance(value, (int, float, bool)):
        return value
    s = str(value).strip()
    if s.lower() in ("true", "false"):
        return s.lower() == "true"
    try:
        if re.fullmatch(r"-?\d+", s):
            return int(s)
        if re.fullmatch(r"-?\d*\.\d+", s):
            return float(s)
    except ValueError:
        pass
    return s


def add_fx(project, fx_type, *, anchor=None, duration_ms=None, params=None, build=True):
    plan = load_plan(project)
    if fx_type not in FX_TYPES:
        raise InputError(f"Unknown FX type {fx_type!r}. Choose one of: {', '.join(FX_TYPES)}")
    if anchor is None:
        raise InputError("fx add needs an anchor: --at-src, --at, --at-beat, or --at-clip/--clip")
    resolved0 = resolve_timeline(plan)
    total = resolved0["total_ms"]
    params = {k: _coerce_param(v) for k, v in (params or {}).items() if v is not None}
    valid = set(FX_DEFAULTS[fx_type])
    unknown = sorted(set(params) - valid)
    if unknown:
        raise InputError(f"Unknown param(s) for {fx_type}: {', '.join(unknown)}. Valid: {', '.join(sorted(valid))}")
    merged = {**FX_DEFAULTS[fx_type], **params}
    if duration_ms is None:
        if fx_type == "flash":
            duration_ms = 12 + int(merged.get("decay_ms", 320))
        elif fx_type == "glitchbars":
            duration_ms = int(merged.get("duration_ms", 533))
        elif fx_type == "dip":
            duration_ms = "clip" if anchor.get("clip_id") else 600
        elif fx_type in ("zoom", "shake"):
            duration_ms = "clip" if anchor.get("clip_id") else int(merged.get("attack_ms", 150)) + int(merged.get("settle_ms", 320))
        elif fx_type == "vignette":
            duration_ms = "end" if anchor.get("clip_id") else total
        else:
            duration_ms = 800
    fx = {"id": _next_id(plan, "fx", "fx"), "type": fx_type, "anchor": anchor, "duration_ms": duration_ms, "params": params}
    plan.setdefault("fx", []).append(fx)
    # validate anchor now for a clear error before writing
    resolve_timeline(plan)
    res = _commit_plan(project, plan, f"gaming fx add {fx['id']} {fx_type}", build=build)
    res["fx"] = fx
    return res


def remove_fx(project, fx_id, *, build=True):
    plan = load_plan(project)
    fx = _find(plan, "fx", fx_id, "FX")
    plan["fx"] = [f for f in plan["fx"] if f["id"] != fx_id]
    res = _commit_plan(project, plan, f"gaming fx remove {fx_id}", build=build)
    res["removed"] = fx["id"]
    return res


# ---- SFX -----------------------------------------------------------------

def _resolve_sfx_source(project, plan, *, name=None, file=None, url=None, slug=None):
    """Return (raw_rel, slug, display_name)."""
    if file:
        raw_rel, slug = _ingest_sfx_file(project, Path(file).expanduser(), slug=slug or name)
        return raw_rel, slug, Path(file).stem
    if url:
        slug = _slug(slug or name or Path(urllib.parse.urlparse(url).path).stem, "sfx")
        dl = _download_file(url, project.meta / "cache" / "downloads", slug)
        raw_rel, slug = _ingest_sfx_file(project, dl, slug=slug)
        return raw_rel, slug, slug
    if not name:
        raise InputError("sfx add needs --name, --file, or --url")
    slug = resolve_sfx_name(name)
    # 1) already ingested in this piece
    raw_candidate = project.root / "assets" / "sfx" / "raw" / f"{slug}.mp3"
    if raw_candidate.is_file():
        return f"assets/sfx/raw/{slug}.mp3", slug, slug
    # 2) piece-local sfx folder (e.g. skills/cutline-gaming/sfx or assets/sfx)
    candidates = [
        project.root / "skills" / GAMING_SKILL_NAME / "sfx" / f"{slug}.mp3",
        project.root / "assets" / "sfx" / f"{slug}.mp3",
        sfx_pack_dir() / f"{slug}.mp3",
    ]
    for cand in candidates:
        if cand.is_file():
            raw_rel, slug = _ingest_sfx_file(project, cand, slug=slug)
            return raw_rel, slug, slug
    pack = load_sfx_pack()
    names = ", ".join(s.get("name", "?") for s in pack.get("sounds") or [])
    raise InputError(
        f"Sound effect '{name}' is not in the built-in pack ({names or 'empty'}). "
        "Add your own with `--file PATH` or `--url URL`, or download one and re-run."
    )


def add_sfx(project, *, name=None, file=None, url=None, anchor=None, offset_ms=None, volume=1.0,
            duration_ms=None, build=True, slug=None):
    plan = load_plan(project)
    if anchor is None:
        raise InputError("sfx add needs an anchor: --at-src, --at, --at-beat, or --at-clip")
    W, H, FPS = _canvas_from_plan(plan)
    raw_rel, slug, display = _resolve_sfx_source(project, plan, name=name, file=file, url=url, slug=slug)
    item = {
        "id": _next_id(plan, "sfx", "sfx"),
        "name": slug, "raw_file": raw_rel, "file": None,
        "anchor": anchor,
        "offset_ms": int(offset_ms) if offset_ms is not None else int(round(1000.0 / FPS)),
        "volume": float(volume),
    }
    _prepare_sfx_file(project, item)
    if duration_ms:
        item["aligned_duration_ms"] = min(int(duration_ms), int(item["aligned_duration_ms"]))
    plan.setdefault("sfx", []).append(item)
    resolve_timeline(plan)
    res = _commit_plan(project, plan, f"gaming sfx add {item['id']} {slug}", build=build)
    res["sfx"] = {k: item.get(k) for k in ("id", "name", "file", "anchor", "offset_ms", "volume", "onset_ms", "aligned_onset_ms", "aligned_duration_ms")}
    return res


def set_sfx(project, sfx_id, *, anchor=None, offset_ms=None, volume=None, name=None, file=None, url=None, build=True):
    plan = load_plan(project)
    item = _find(plan, "sfx", sfx_id, "SFX")
    if anchor is not None:
        item["anchor"] = anchor
    if offset_ms is not None:
        item["offset_ms"] = int(offset_ms)
    if volume is not None:
        item["volume"] = float(volume)
    if name or file or url:
        raw_rel, slug, _disp = _resolve_sfx_source(project, plan, name=name, file=file, url=url)
        item["raw_file"] = raw_rel
        item["name"] = slug
        item["file"] = None
        item["onset_ms"] = None
        _prepare_sfx_file(project, item, force=True)
    resolve_timeline(plan)
    res = _commit_plan(project, plan, f"gaming sfx set {sfx_id}", build=build)
    res["sfx"] = item
    return res


def remove_sfx(project, sfx_id, *, build=True):
    plan = load_plan(project)
    _find(plan, "sfx", sfx_id, "SFX")
    plan["sfx"] = [s for s in plan["sfx"] if s["id"] != sfx_id]
    res = _commit_plan(project, plan, f"gaming sfx remove {sfx_id}", build=build)
    res["removed"] = sfx_id
    return res


def sfx_pack_list():
    pack = load_sfx_pack()
    return {"sounds": pack.get("sounds") or [], "aliases": pack.get("aliases") or SFX_ALIASES,
            "dir": str(sfx_pack_dir()), "license": pack.get("license")}


# ---- music ---------------------------------------------------------------

def set_music(project, *, file, gain=0.8, fade_in_ms=150, fade_out_ms=600, loop=True, build=True, analyze=True):
    plan = load_plan(project)
    rel = _ingest_music_file(project, Path(file).expanduser())
    slug = Path(rel).stem
    existing = plan.get("music") or {}
    plan["music"] = {
        "file": rel, "slug": slug, "gain": float(gain),
        "fade_in_ms": int(fade_in_ms or 0), "fade_out_ms": int(fade_out_ms or 0),
        "loop": bool(loop), "ducks": existing.get("ducks") or [],
    }
    beats_doc = analyze_music_beats(project, rel) if analyze else None
    if beats_doc:
        plan.setdefault("beat_sync", {})["enabled"] = True
    resolve_timeline(plan)
    res = _commit_plan(project, plan, "gaming music set", build=build)
    res["music"] = plan["music"]
    if beats_doc:
        res["beats"] = {"tempo_bpm": beats_doc.get("tempo_bpm"), "beat_ms": beats_doc.get("beat_ms"),
                        "count": len(_beat_times(beats_doc)), "first_ms": (_beat_times(beats_doc) or [None])[0]}
    return res


def clear_music(project, *, build=True):
    plan = load_plan(project)
    plan["music"] = None
    res = _commit_plan(project, plan, "gaming music clear", build=build)
    res["music"] = None
    return res


def add_duck(project, *, anchor=None, amount=0.35, hold_ms=800, attack_ms=120, release_ms=350, build=True):
    plan = load_plan(project)
    if not plan.get("music"):
        raise InputError("No music set. Run `cutline gaming music set --file TRACK` first.")
    if anchor is None:
        raise InputError("duck add needs an anchor (--at-src, --at, --at-clip)")
    duck = {"anchor": anchor, "amount": float(amount), "hold_ms": int(hold_ms), "attack_ms": int(attack_ms), "release_ms": int(release_ms)}
    plan["music"].setdefault("ducks", []).append(duck)
    resolve_timeline(plan)
    res = _commit_plan(project, plan, "gaming music duck add", build=build)
    res["duck"] = duck
    res["ducks"] = plan["music"]["ducks"]
    return res


def remove_duck(project, index, *, build=True):
    plan = load_plan(project)
    if not plan.get("music"):
        raise InputError("No music set.")
    ducks = plan["music"].setdefault("ducks", [])
    if index == "all":
        plan["music"]["ducks"] = []
        removed = "all"
    else:
        idx = int(index)
        if idx < 1 or idx > len(ducks):
            raise InputError(f"Duck index {idx} out of range (1..{len(ducks)})")
        ducks.pop(idx - 1)
        removed = idx
    res = _commit_plan(project, plan, "gaming music duck remove", build=build)
    res["removed"] = removed
    res["ducks"] = plan["music"].get("ducks") or []
    return res


def rhythm_info(project):
    plan = load_plan(project)
    beats = load_music_beats(project)
    if not beats:
        raise StateError("No music beats. Run `cutline gaming music set --file TRACK` first.")
    times = _beat_times(beats)
    resolved = resolve_timeline(plan)
    cuts = [c["start_ms"] for c in resolved["clips"][1:]]
    cut_report = []
    for c in resolved["clips"][1:]:
        b, delta = nearest_beat_ms(times, c["start_ms"])
        cut_report.append({"clip": c["id"], "cut_ms": c["start_ms"], "beat_ms": b, "delta_ms": delta})
    return {
        "tempo_bpm": beats.get("tempo_bpm"), "beat_ms": beats.get("beat_ms"),
        "beat_count": len(times), "beats_ms": times[:200],
        "cuts": cut_report,
    }


# ---- text ----------------------------------------------------------------

def add_text(project, *, text, style="meme", anchor=None, duration_ms=None, params=None, build=True):
    plan = load_plan(project)
    if style not in TEXT_STYLES:
        raise InputError(f"Unknown text style {style!r}. Choose one of: {', '.join(TEXT_STYLES)}")
    text = str(text or "").strip()
    if not text:
        raise InputError("Text cannot be empty")
    if anchor is None:
        if style == "pov":
            anchor = {"timeline_ms": 0}
        else:
            raise InputError("text add needs an anchor (--at-src, --at, --at-beat, or --at-clip)")
    params = {k: _coerce_param(v) for k, v in (params or {}).items() if v is not None}
    valid = {"color", "size", "position", "rotation", "word_ms", "max_chars", "top", "bottom"}
    unknown = sorted(set(params) - valid)
    if unknown:
        raise InputError(f"Unknown text param(s): {', '.join(unknown)}. Valid: {', '.join(sorted(valid))}")
    item = {"id": _next_id(plan, "text", "t"), "text": text, "style": style, "anchor": anchor, "params": params}
    if duration_ms is not None:
        item["duration_ms"] = duration_ms
    plan.setdefault("text", []).append(item)
    resolve_timeline(plan)
    res = _commit_plan(project, plan, f"gaming text add {item['id']} {style}", build=build)
    res["text"] = item
    return res


def remove_text(project, text_id, *, build=True):
    plan = load_plan(project)
    _find(plan, "text", text_id, "Text")
    plan["text"] = [t for t in plan["text"] if t["id"] != text_id]
    res = _commit_plan(project, plan, f"gaming text remove {text_id}", build=build)
    res["removed"] = text_id
    return res


# ---------------------------------------------------------------------------
# New piece, scan, transcribe, find, brief, plan summary
# ---------------------------------------------------------------------------

TEMPLATES = {
    "bedwars": {"grade": "teal", "fade_out": {"to": 0.96, "ease": "in"}, "beat_sync": True, "music_gain": 0.85, "clip_audio": False},
    "cinematic": {"grade": "cinematic", "beat_sync": True, "music_gain": 0.85, "clip_audio": True},
    "pov": {"grade": "clean", "beat_sync": False, "music_gain": 0.35, "clip_audio": True},
    None: {"grade": "vivid", "beat_sync": True, "music_gain": 0.85, "clip_audio": True},
}


def _parse_canvas(aspect=None, width=None, height=None):
    if width and height:
        return int(width), int(height), (aspect or f"{int(width)}:{int(height)}")
    raw = str(aspect or "9:16")
    if raw in ASPECTS:
        w, h = ASPECTS[raw]
        return w, h, raw
    m = re.fullmatch(r"(\d+)\s*[x:]\s*(\d+)", raw)
    if m:
        return int(m.group(1)), int(m.group(2)), raw
    raise InputError(f"Unknown aspect {aspect!r}. Use one of {', '.join(ASPECTS)} or WxH (for example 1080x1424).")


def new_piece(dest, video, *, music=None, aspect=None, width=None, height=None, fps=DEFAULT_FPS,
              name=None, template=None, build=True):
    from .project import create_project

    root = Path(dest).expanduser().resolve()
    if (root / ".cutline" / "project.json").exists():
        raise StateError(f"{root} is already a Cutline piece. Use `cutline gaming plan` to inspect it.")
    video_path = Path(video).expanduser().resolve()
    info = probe_video(video_path)
    W, H, aspect_label = _parse_canvas(aspect, width, height)
    FPS = int(fps or DEFAULT_FPS)
    if template not in TEMPLATES:
        raise InputError(f"Unknown template {template!r}. Choose: {', '.join(k for k in TEMPLATES if k)}")
    tpl = TEMPLATES[template]
    root.mkdir(parents=True, exist_ok=True)
    project = Project(root)
    _ensure_dirs(project)
    raw_name = _slug(video_path.stem, "gameplay") + (video_path.suffix.lower() or ".mp4")
    raw_rel = f"assets/raw/{raw_name}"
    raw_dest = root / raw_rel
    if video_path != raw_dest.resolve():
        shutil.copyfile(video_path, raw_dest)
    _ensure_gsap(project)
    _copy_skill_into_piece(project)

    music_rel = None
    beats_doc = None
    if music:
        music_rel = _ingest_music_file(project, Path(music).expanduser())
        beats_doc = analyze_music_beats(project, music_rel)

    init_ms = min(info["duration_ms"], 5000)
    placeholder = (
        '<!doctype html><html lang="en"><head><meta charset="utf-8" /><title>gaming</title>'
        '<script src="./vendor/gsap.min.js"></script></head><body>'
        f'<div id="root" data-composition-id="main" data-start="0" data-duration="{_sec(init_ms)}" '
        f'data-fps="{FPS}" data-width="{W}" data-height="{H}"></div>'
        '<script>window.__timelines = window.__timelines || {}; window.__timelines["main"] = gsap.timeline({paused:true});</script>'
        '</body></html>\n'
    )
    (root / "index.html").write_text(placeholder, encoding="utf-8")
    create_project(root, engine="hyperframes", entry="index.html", width=W, height=H, fps=FPS,
                   duration=init_ms / 1000.0, name=name or root.name)

    plan = {
        "version": 1,
        "name": name or root.name,
        "template": template,
        "source": {"file": raw_rel, "duration_ms": info["duration_ms"], "width": info["width"],
                   "height": info["height"], "fps": info["fps"], "has_audio": info["has_audio"]},
        "canvas": {"width": W, "height": H, "fps": FPS, "aspect": aspect_label},
        "defaults": {"grade": tpl["grade"], "grade_intensity": 1.0, "fade_out": tpl.get("fade_out"),
                     "blur_in_ms": 0, "clip_audio": tpl.get("clip_audio", True)},
        "beat_sync": {"enabled": bool(tpl["beat_sync"] and beats_doc), "tolerance_ms": 80},
        "brief": {"story": "", "cast": {}, "notes": ""},
        "clips": [{
            "id": "c1", "src_in_ms": 0, "src_out_ms": init_ms, "speed": 1.0, "label": "opening",
            "audio": bool(info["has_audio"]) and bool(tpl.get("clip_audio", True)),
            "grade": {"preset": tpl["grade"], "intensity": 1.0}, "blur_in_ms": 0,
        }],
        "fx": [], "sfx": [], "text": [],
        "music": ({"file": music_rel, "slug": Path(music_rel).stem, "gain": tpl["music_gain"],
                   "fade_in_ms": 150, "fade_out_ms": 600, "loop": True, "ducks": []} if music_rel else None),
    }
    if build:
        res = build_piece(project, plan, action="gaming new")
        out = _strip_build(res)
        out["piece"] = str(root)
        out["name"] = plan["name"]
        out["source"] = plan["source"]
        out["music"] = out.get("music") or plan["music"]
        if beats_doc:
            out["beats"] = {"tempo_bpm": beats_doc.get("tempo_bpm"), "beat_ms": beats_doc.get("beat_ms"),
                            "count": len(_beat_times(beats_doc)), "first_ms": (_beat_times(beats_doc) or [None])[0]}
        out["next"] = [
            "cutline gaming scan --json",
            "cutline gaming transcribe --json",
            "cutline gaming brief --json",
            "cutline gaming clip add --in SEC --out SEC --label ...",
        ]
        return out
    write_json(plan_path(project), plan)
    return {"piece": str(root), "built": False, "plan": plan}


def scan_source(project, *, every=None, sheet=True, sheet_path=None):
    plan = load_plan(project)
    src_rel = plan["source"]["file"]
    src = project.root / src_rel
    info = probe_video(src)
    dur = info["duration_ms"]
    out = {
        "source": {"file": src_rel, "duration_ms": dur, "width": info["width"], "height": info["height"],
                   "fps": info["fps"], "has_audio": info["has_audio"]},
        "canvas": plan.get("canvas"),
        "clips": [{"id": c["id"], "src_in_ms": c["src_in_ms"], "src_out_ms": c["src_out_ms"]} for c in plan.get("clips") or []],
    }
    # ---- video motion / cuts / black runs --------------------------------
    an_fps = 15
    W, H = 54, 96
    ffmpeg = require_tool("ffmpeg")
    proc = subprocess.run(
        [ffmpeg, "-v", "error", "-i", str(src), "-vf", f"fps={an_fps},scale={W}:{H}", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
        capture_output=True, timeout=240,
    )
    if proc.returncode == 0 and proc.stdout:
        arr = np.frombuffer(proc.stdout, dtype=np.uint8).reshape(-1, H, W, 3).astype(np.float32)
        luma = arr @ np.array([0.2126, 0.7152, 0.0722], dtype=np.float32)
        mean_luma = luma.mean(axis=(1, 2))
        diff = np.zeros(len(arr))
        if len(arr) > 1:
            diff[1:] = np.abs(luma[1:] - luma[:-1]).mean(axis=(1, 2))
        med = float(np.median(diff[1:])) if len(diff) > 1 else 1.0
        cuts, spikes = [], []
        for i in range(1, len(arr) - 1):
            lo, hi = max(0, i - 5), min(len(arr), i + 6)
            base = float(np.median(np.r_[diff[lo:i], diff[i + 1:hi]])) if hi - lo > 1 else med
            if diff[i] > max(9.0, base * 3.2) and diff[i] > diff[i - 1] and diff[i] >= diff[i + 1]:
                cuts.append({"time_ms": int(round(i / an_fps * 1000)), "strength": round(float(diff[i]), 1)})
            elif diff[i] > max(3.0, base * 2.4) and diff[i] > diff[i - 1] and diff[i] >= diff[i + 1]:
                spikes.append({"time_ms": int(round(i / an_fps * 1000)), "strength": round(float(diff[i]), 1)})
        spikes.sort(key=lambda x: -x["strength"])
        spikes = sorted(spikes[:24], key=lambda x: x["time_ms"])
        black_runs = []
        start = None
        for i, v in enumerate(mean_luma):
            if v < 8.0 and start is None:
                start = i
            if (v >= 8.0 or i == len(mean_luma) - 1) and start is not None:
                end = i - 1 if v >= 8.0 else i
                if (end - start + 1) / an_fps >= 0.15:
                    black_runs.append({"start_ms": int(round(start / an_fps * 1000)), "end_ms": int(round((end + 1) / an_fps * 1000))})
                start = None
        out["video"] = {
            "mean_luma": round(float(mean_luma.mean()), 1),
            "cuts": cuts[:40],
            "motion_spikes": spikes,
            "black_ranges": black_runs,
        }
    # ---- audio onsets / pauses / tempo ------------------------------------
    if info["has_audio"]:
        try:
            samples = decode_audio(src, 16000)
            doc = beats_mod.analyze_samples(samples, 16000, duration_ms=dur)
            strong = [b for b in doc.get("beats") or [] if float(b.get("strength", 0)) >= 0.3]
            strong_sorted = sorted(strong, key=lambda b: b["time_ms"])[:120]
            out["audio"] = {
                "tempo_bpm": doc.get("tempo_bpm"),
                "onsets": [{"time_ms": b["time_ms"], "strength": b["strength"]} for b in strong_sorted],
                "pauses": [p for p in doc.get("pauses") or [] if p["duration_ms"] >= 250][:40],
            }
        except CutlineError as exc:
            out["audio"] = {"error": exc.message}
    else:
        out["audio"] = None
    # ---- transcript (if already made) -------------------------------------
    tp = project.meta / "source-transcript.json"
    if tp.is_file():
        try:
            tr = json.loads(tp.read_text(encoding="utf-8"))
            out["transcript"] = {"text": tr.get("text", ""), "sentences": tr.get("sentences") or [], "words": len(tr.get("words") or [])}
        except (OSError, json.JSONDecodeError):
            pass
    # ---- contact sheet -----------------------------------------------------
    if sheet:
        step = float(every) if every else (0.5 if dur <= 30000 else 1.0 if dur <= 90000 else 2.0)
        if step <= 0:
            raise InputError("--every must be positive seconds")
        tiles = max(1, int(math.ceil(dur / 1000.0 / step)))
        if tiles > 36:
            step = dur / 1000.0 / 36.0
            tiles = 36
        cols = 6
        rows = max(1, int(math.ceil(tiles / cols)))
        out_path = Path(sheet_path).expanduser().resolve() if sheet_path else (project.meta / "scan" / "sheet.png")
        out_path.parent.mkdir(parents=True, exist_ok=True)
        cmd = [ffmpeg, "-y", "-v", "error", "-i", str(src), "-vf",
               f"fps=1/{step:.4f},scale=260:-2,tile={cols}x{rows}", "-frames:v", "1", str(out_path)]
        _run(cmd, timeout=180)
        out["sheet"] = {
            "path": str(out_path), "cols": cols, "rows": rows, "step_ms": int(round(step * 1000)),
            "times_ms": [int(round(i * step * 1000)) for i in range(tiles)],
            "note": "Tiles are row-major: tile i is at times_ms[i].",
        }
    return out


def transcribe_source(project, *, model=None, language="en"):
    from .transcriber import transcribe_local

    plan = load_plan(project)
    src = project.root / plan["source"]["file"]
    info = probe_video(src)
    if not info["has_audio"]:
        raise InputError("The source video has no audio track to transcribe.")
    cache = project.meta / "cache"
    cache.mkdir(parents=True, exist_ok=True)
    wav = cache / "source-audio.wav"
    _run([require_tool("ffmpeg"), "-y", "-v", "error", "-i", str(src), "-vn", "-ac", "1", "-ar", "16000", str(wav)], timeout=240)
    words, text, error = [], "", None
    try:
        tr = transcribe_local(wav, model=model, language=language)
        words = tr.get("words") or []
        text = tr.get("text") or ""
    except CutlineError as exc:
        error = exc.message
    sentences = sentences_from_words(words) if words else []
    doc = {
        "version": 1, "source": plan["source"]["file"], "model": model or "base.en",
        "duration_ms": info["duration_ms"], "text": text, "words": words, "sentences": sentences,
        "created_at": _now(),
    }
    write_json(project.meta / "source-transcript.json", doc)
    return {"text": text, "words": len(words), "sentences": sentences, "error": error,
            "path": str(project.meta / "source-transcript.json")}


def _norm_token(text):
    return re.sub(r"[^a-z0-9']+", "", str(text).lower())


def find_in_source(project, phrase, *, occurrence=1):
    path = project.meta / "source-transcript.json"
    if not path.is_file():
        raise StateError("No source transcript. Run `cutline gaming transcribe` first.")
    doc = json.loads(path.read_text(encoding="utf-8"))
    words = doc.get("words") or []
    if not words:
        raise InputError("The source transcript has no words (no speech detected).")
    query = [_norm_token(t) for t in str(phrase).split() if _norm_token(t)]
    if not query:
        raise InputError("Phrase has no searchable words")
    plan = load_plan(project)
    resolved = resolve_timeline(plan)
    matches = []
    for i in range(0, len(words) - len(query) + 1):
        if all(_norm_token(words[i + k].get("text", "")) == query[k] for k in range(len(query))):
            start = int(words[i]["start_ms"])
            end = int(words[i + len(query) - 1]["end_ms"])
            tl = None
            clip_id = None
            try:
                tl, clip_id, _kind = resolve_anchor({"src_ms": start}, resolved["clips"])
            except CutlineError:
                pass
            matches.append({
                "occurrence": len(matches) + 1, "text": " ".join(w.get("text", "") for w in words[i:i + len(query)]),
                "src_start_ms": start, "src_end_ms": end, "src_start": fmt_time(start, digits=3),
                "timeline_ms": tl, "clip_id": clip_id,
            })
    if not matches:
        raise NotFoundError(f"Phrase not found in the source transcript: {phrase!r}", code="phrase_not_found")
    occ = int(occurrence or 1)
    hit = matches[occ - 1] if 1 <= occ <= len(matches) else None
    return {"phrase": phrase, "match": hit, "matches": matches, "count": len(matches),
            "in_current_cut": bool(hit and hit["timeline_ms"] is not None)}


def brief_data(project):
    plan = load_plan(project)
    resolved = resolve_timeline(plan)
    beats = load_music_beats(project)
    scan = None
    tp = project.meta / "source-transcript.json"
    sentences = []
    if tp.is_file():
        try:
            sentences = json.loads(tp.read_text(encoding="utf-8")).get("sentences") or []
        except (OSError, json.JSONDecodeError):
            sentences = []
    questions = [
        {"id": "story", "ask": "What happens in the clip, in one or two sentences? Who is playing (names), and what is the funny or impressive moment?",
         "why": "Drives which moments to keep, the punch text and the SFX choice."},
        {"id": "clip", "ask": "Which part of the raw footage should become the short? Give the source in/out for the setup and for each beat (seconds or mm:ss).",
         "why": "Each answer becomes one `gaming clip add --in ... --out ...`."},
        {"id": "cuts", "ask": "How should the cuts feel: hard cuts on action, cuts on the music beat, or the fade-to-black-between-shots montage style?",
         "why": "Sets clip speed / --fit-beats / fade_out and beat snapping."},
        {"id": "lighting", "ask": "Where should lighting change? Any overall look (teal, cinematic, vivid), flash on impact, spotlight on the fail, red tint, vignette or bloom?",
         "why": "Becomes `gaming look set`, `gaming clip set --fade-out/--blur-in` and `gaming fx add`."},
        {"id": "sfx", "ask": "Which sound effects do you want, and exactly when (which moment or line)? For example 'bruh' one frame after Clyde dies, a boom on the cut, a whoosh on the transition. Do you have the files, or should I fetch them?",
         "why": "Becomes `gaming sfx add --name ... --at-src ...`; the transient is aligned automatically."},
        {"id": "music", "ask": "What music track should play, how loud, and should it duck under voice lines or drop at a specific moment?",
         "why": "Becomes `gaming music set` + `gaming music duck add`."},
        {"id": "text", "ask": "Any on-screen text? A POV caption, a meme punch word (BRUH), speaker labels, or a glitch intro title?",
         "why": "Becomes `gaming text add --style meme|pov|glitch|label|subtitle`."},
        {"id": "format", "ask": "What format is the post: 9:16 Shorts/TikTok, 3:4, 16:9, 60 fps? (Current canvas is already set.)",
         "why": "Confirm the canvas before rendering."},
    ]
    return {
        "piece": str(project.root),
        "questions": questions,
        "hints": {
            "source_duration_ms": (plan.get("source") or {}).get("duration_ms"),
            "source_has_audio": (plan.get("source") or {}).get("has_audio"),
            "canvas": plan.get("canvas"),
            "clips": [{"id": c["id"], "src_in_ms": c["src_in_ms"], "src_out_ms": c["src_out_ms"], "start_ms": c["start_ms"], "label": c.get("label")} for c in resolved["clips"]],
            "template": plan.get("template"),
            "music": bool(plan.get("music")),
            "tempo_bpm": (beats or {}).get("tempo_bpm"),
            "beat_ms": (beats or {}).get("beat_ms"),
            "sentences": sentences[:40],
            "story_saved": plan.get("brief") or {},
        },
        "how_to_save": "Store answers in .cutline/gaming.json under `brief` (story, cast, answers) via `cutline gaming brief --set story=\"...\"` or just keep them in the plan.",
    }


def save_brief(project, *, story=None, notes=None, cast=None):
    plan = load_plan(project)
    brief = plan.setdefault("brief", {})
    if story is not None:
        brief["story"] = story
    if notes is not None:
        brief["notes"] = notes
    if cast is not None:
        brief["cast"] = cast if isinstance(cast, dict) else {"cast": cast}
    return _commit_plan(project, plan, "gaming brief", build=False)


def plan_summary(project):
    plan = load_plan(project)
    resolved = resolve_timeline(plan)
    issues = plan_issues(project, plan, resolved)
    beats = load_music_beats(project)
    return {
        "name": plan.get("name"), "template": plan.get("template"), "source": plan.get("source"),
        "canvas": plan.get("canvas"), "total_ms": resolved["total_ms"],
        "brief": plan.get("brief") or {},
        "clips": [
            {"id": c["id"], "label": c.get("label"), "src_in_ms": c["src_in_ms"], "src_out_ms": c["src_out_ms"],
             "start_ms": c["start_ms"], "end_ms": c["end_ms"], "duration_ms": c["duration_ms"],
             "speed": round(c["speed"], 3), "grade": c.get("grade"), "fade_out": c.get("fade_out"),
             "blur_in_ms": c.get("blur_in_ms") or 0, "audio": c.get("audio", True)}
            for c in resolved["clips"]
        ],
        "fx": [{"id": f["id"], "type": f["type"], "start_ms": f["start_ms"], "end_ms": f["end_ms"],
                "clip_id": f.get("clip_id"), "params": _fx_params(f)} for f in resolved["fx"]],
        "sfx": [{"id": s["id"], "name": s.get("name"), "target_ms": s.get("target_ms"), "start_ms": s["start_ms"],
                 "end_ms": s["end_ms"], "offset_ms": s.get("offset_ms"), "file": s.get("file"), "volume": s.get("volume")}
                for s in resolved["sfx"]],
        "text": [{"id": t["id"], "style": t.get("style"), "text": t.get("text"), "start_ms": t["start_ms"],
                  "end_ms": t["end_ms"], "params": t.get("params") or {}} for t in resolved["text"]],
        "music": ({"file": resolved["music"].get("file"), "gain": resolved["music"].get("gain"),
                   "fade_in_ms": resolved["music"].get("fade_in_ms"), "fade_out_ms": resolved["music"].get("fade_out_ms"),
                   "loop": resolved["music"].get("loop", True),
                   "ducks": [{"at_ms": d["at_ms"], "amount": d.get("amount"), "hold_ms": d.get("hold_ms")} for d in resolved["music"].get("ducks") or []]}
                  if resolved.get("music") else None),
        "beats": ({"tempo_bpm": beats.get("tempo_bpm"), "beat_ms": beats.get("beat_ms"), "count": len(_beat_times(beats))} if beats else None),
        "issues": issues,
        "ok": not any(i["severity"] == "error" for i in issues),
    }


# ---------------------------------------------------------------------------
# Sync checks (for `cutline sync check`)
# ---------------------------------------------------------------------------

def sync_checks(project):
    """Return sync-style checks derived from the gaming plan (for `cutline sync check`)."""
    plan = load_plan(project)
    resolved = resolve_timeline(plan)
    issues = plan_issues(project, plan, resolved)
    checks = []
    for sfx in resolved["sfx"]:
        aligned = int(sfx.get("aligned_onset_ms", 0) or 0)
        actual = sfx["start_ms"] + aligned
        target = sfx["target_ms"]
        offset = sfx["offset_ms"]
        delta = actual - (target + offset)
        checks.append({
            "code": "sfx_sync", "ok": abs(delta) <= 3, "severity": "error",
            "message": (
                f"SFX {sfx['id']} ({sfx.get('name')}): transient at {actual} ms, target {target} ms + {offset} ms lag "
                f"(delta {delta:+d} ms, file start {sfx['start_ms']} ms)."
            ),
            "time_ms": actual, "sfx_id": sfx["id"], "target_ms": target, "offset_ms": offset, "delta_ms": delta,
        })
    for fx in resolved["fx"]:
        checks.append({
            "code": "fx_window", "ok": fx["start_ms"] >= 0 and fx["end_ms"] <= resolved["total_ms"] + 2 and fx["duration_ms"] > 0,
            "severity": "error",
            "message": f"FX {fx['id']} ({fx.get('type')}) runs {fx['start_ms']}-{fx['end_ms']} ms.",
            "time_ms": fx["start_ms"], "fx_id": fx["id"],
        })
    beats = load_music_beats(project)
    if beats and plan.get("music"):
        times = _beat_times(beats)
        for clip in resolved["clips"][1:]:
            b, delta = nearest_beat_ms(times, clip["start_ms"])
            checks.append({
                "code": "cut_on_beat", "ok": abs(delta) <= int((plan.get("beat_sync") or {}).get("tolerance_ms", 80)),
                "severity": "warning",
                "message": f"Cut before {clip['id']} at {clip['start_ms']} ms is {delta:+d} ms from beat {b} ms.",
                "time_ms": clip["start_ms"], "scene": clip["id"], "delta_ms": delta,
            })
    for issue in issues:
        if issue["severity"] in ("error", "warning"):
            checks.append({
                "code": issue["code"], "ok": False, "severity": issue["severity"],
                "message": issue["message"], "time_ms": issue.get("time_ms"),
            })
    return checks


# ---------------------------------------------------------------------------
# Contact sheet and render
# ---------------------------------------------------------------------------

def _audio_levels(path):
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        return None
    proc = subprocess.run([ffmpeg, "-hide_banner", "-i", str(path), "-af", "volumedetect", "-vn", "-f", "null", "-"],
                          capture_output=True, text=True, timeout=120)
    text = (proc.stderr or "") + (proc.stdout or "")
    mean = re.search(r"mean_volume:\s*(-?[\d.]+)\s*dB", text)
    peak = re.search(r"max_volume:\s*(-?[\d.]+)\s*dB", text)
    if not mean and not peak:
        return None
    return {
        "mean_db": float(mean.group(1)) if mean else None,
        "max_db": float(peak.group(1)) if peak else None,
    }


def make_contact_sheet(project, *, fps=2, out=None, max_frames=12):
    """Capture stills across the cut with HyperFrames and save a contact sheet."""
    data = project.load_project()
    dur = int(data["canvas"]["duration_ms"])
    fps = max(0.25, float(fps or 2))
    step = 1000.0 / fps
    end = max(0, dur - 60)
    wanted = max(1, int(math.ceil(end / step)) + 1) if end > 0 else 1
    if wanted <= max_frames:
        times = [int(round(min(end, i * step))) for i in range(wanted)]
    else:
        # sample evenly across the whole cut so the ending is always covered
        times = [int(round(end * i / float(max_frames - 1))) for i in range(max_frames)]
    times = sorted(set(times)) or [0]
    hf = find_hyperframes(project.root)
    if not hf:
        raise MissingToolError("HyperFrames CLI not found; cannot capture stills. Install it with `npm install` or put it on PATH.")
    tmp = project.meta / "cache" / "sheet"
    if tmp.exists():
        shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True, exist_ok=True)
    cmd = [hf, "snapshot", str(project.root), "--at", ",".join(_sec(t) for t in times), "--no-end",
           "--output-dir", str(tmp), "--json"]
    proc = subprocess.run(cmd, cwd=str(project.root), capture_output=True, text=True, timeout=420, env=_hf_env())
    if proc.returncode != 0:
        tail = ((proc.stderr or "") + " " + (proc.stdout or "")).strip().splitlines()[-4:]
        raise EngineError(f"hyperframes snapshot failed: {' | '.join(tail)[:400]}", code="snapshot_failed")
    sheets = sorted(tmp.glob("contact-sheet*.jpg")) or sorted(tmp.glob("contact-sheet*.png"))
    if not sheets:
        raise EngineError("HyperFrames did not write a contact sheet", code="snapshot_failed")
    out_path = Path(out).expanduser().resolve() if out else (project.meta / "contact-sheet.jpg")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(sheets[0], out_path)
    pages = []
    for i, sheet in enumerate(sheets):
        if i == 0:
            pages.append(str(out_path))
        else:
            page = out_path.with_name(f"{out_path.stem}-{i + 1}{out_path.suffix}")
            shutil.copyfile(sheet, page)
            pages.append(str(page))
    return {"path": str(out_path), "pages": pages, "times_ms": times, "frames": len(times), "fps": fps}


def render_piece(project, *, output=None, draft=False, normalize=True, timeout=1800):
    """Gate with handoff, render with HyperFrames, optionally normalize loudness to -14 LUFS."""
    from .operations import cmd_handoff

    handoff = cmd_handoff(project, visual=True)
    if not handoff.get("ready"):
        return {
            "ready": False, "rendered": False,
            "gates": handoff.get("gates"),
            "issues": [i for i in handoff.get("issues", []) if i.get("severity") in ("error", "warning")],
            "output": None,
        }
    hf = find_hyperframes(project.root)
    if not hf:
        raise MissingToolError("HyperFrames CLI not found. Install it with `npm install` (or `npm i -g hyperframes`) and retry.")
    data = project.load_project()
    out = Path(output).expanduser().resolve() if output else (project.root.parent / f"{project.root.name}.mp4")
    out.parent.mkdir(parents=True, exist_ok=True)
    cmd = [hf, "render", "--output", str(out), "--quality", "draft" if draft else "looks"]
    started = _now()
    proc = subprocess.run(cmd, cwd=str(project.root), capture_output=True, text=True, timeout=timeout, env=_hf_env())
    if proc.returncode != 0 or not out.is_file():
        tail = ((proc.stderr or "") + "\n" + (proc.stdout or "")).strip().splitlines()[-8:]
        raise EngineError(f"HyperFrames render failed: {' | '.join(tail)[:700]}", code="render_failed")
    info = probe_video(out)
    levels = _audio_levels(out) if info.get("has_audio") else None
    normalized = False
    levels_after = levels
    if normalize and info.get("has_audio") and not draft:
        ffmpeg = require_tool("ffmpeg")
        tmp = out.with_name(out.stem + ".norm.mp4")
        _run([ffmpeg, "-y", "-v", "error", "-i", str(out), "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-ar", "48000",
              "-af", "loudnorm=I=-14:TP=-1.5:LRA=11", "-movflags", "+faststart", str(tmp)], timeout=600)
        tmp.replace(out)
        normalized = True
        info = probe_video(out)
        levels_after = _audio_levels(out)
    report = {
        "ready": True, "rendered": True, "output": str(out), "size_bytes": info["size_bytes"],
        "duration_ms": info["duration_ms"], "canvas": {"width": info["width"], "height": info["height"], "fps": info["fps"]},
        "has_audio": info["has_audio"], "audio_before": levels, "audio_after": levels_after,
        "normalized": normalized, "draft": bool(draft), "started_at": started, "finished_at": _now(),
        "gates": handoff.get("gates"), "issues": [],
    }
    write_json(project.meta / "render.json", report)
    return report
