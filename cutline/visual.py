"""Pixel-level visual and transition inspection using still frames only.

Cutline never renders a video. This module asks HyperFrames (or Remotion) for
frame-accurate stills around every scene cut and transition, measures each
still (luminance, variance, flatness), compares neighbouring frames, and reads
the visible-element boxes captured by HyperFrames to catch overlapping or
clipped text.

Detected defects:
  flash_frame       one blank/black/gray frame between content frames
  blank_frames      two or more consecutive blank frames at a cut
  abrupt_transition content jumps to different content with no smooth blend
  transition_broken a declared transition still shows a hard jump / blank window
  text_overlap      two non-nested visible text boxes overlap
  element_clipped   a visible text box leaves the composition canvas
"""

import json
import math
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

import numpy as np

from .engine_tools import _hf_env, find_hyperframes
from .errors import CutlineError, EngineError, InputError, MissingToolError
from .model import now_iso
from .timecode import fmt_time, frame_to_ms, ms_to_frame

# Tuning constants (tuned on the 2-minute look D reference piece).
FLAT_STD = 6.0            # luminance std below this = flat frame
FLAT_RANGE = 18.0         # p95 - p05 luminance below this = flat frame
ABRUPT_JUMP = 9.0         # minimum mean |luma diff| between adjacent frames (0..255)
ABRUPT_MOTION_FACTOR = 1.4  # cut jump must exceed in-scene motion by this factor
ABRUPT_SEVERITY = "error"
CONTENT_STD = 9.0         # std above this = frame has visible content
MIN_OVERLAP_RATIO = 0.25  # intersection / smaller box area
MIN_OVERLAP_AREA_FRAC = 0.00035  # of canvas pixels
CLIP_MARGIN_PX = 3.0

_LUMA = np.array([0.2126, 0.7152, 0.0722], dtype=np.float32)

VISUAL_FIXES = {
    "flash_frame": "Remove the blank frame: start the scene on content, hold the outgoing scene, or add `cutline transition add <scene> --kind fade --duration 0.5`, then re-run `cutline visual check --at <time>`.",
    "blank_frames": "Remove the blank stretch: start the scene on content, hold the outgoing scene, or add `cutline transition add <scene> --kind fade --duration 0.5`, then re-run `cutline visual check --at <time>`.",
    "abrupt_transition": "Add a smooth transition: `cutline transition add <scene> --kind fade --duration 0.5`, then re-run `cutline visual check --at <time>`.",
    "transition_broken": "Run `cutline apply` so the transition runtime is injected, check the duration is shorter than both scenes, then re-run `cutline visual check --at <time>`.",
    "text_overlap": "Move or restyle the overlapping text in the composition code (or retime the managed overlay), then re-run `cutline visual check --at <time>`.",
    "element_clipped": "Move the clipped element inside the composition canvas, then re-run `cutline visual check --at <time>`.",
}


# ---------------------------------------------------------------------------
# Pixel helpers (pure numpy; unit-testable without ffmpeg)
# ---------------------------------------------------------------------------

def sample_size(canvas_width, canvas_height, long_side=160):
    if canvas_width >= canvas_height:
        return long_side, max(16, int(round(long_side * canvas_height / canvas_width)))
    return max(16, int(round(long_side * canvas_width / canvas_height))), long_side


def frame_stats(rgb):
    """Luminance / saturation / flatness statistics for one RGB frame (0..255)."""
    arr = np.asarray(rgb, dtype=np.float32)
    if arr.ndim != 3 or arr.shape[2] < 3:
        raise InputError("frame_stats expects an HxWx3 RGB array")
    rgb3 = arr[:, :, :3]
    luma = rgb3 @ _LUMA
    mean = float(np.mean(luma))
    std = float(np.std(luma))
    p05, p95 = (float(v) for v in np.percentile(luma, [5, 95]))
    sat = float(np.mean((np.max(rgb3, axis=2) - np.min(rgb3, axis=2)) / 255.0))
    gx = float(np.mean(np.abs(np.diff(luma, axis=1)))) if luma.shape[1] > 1 else 0.0
    gy = float(np.mean(np.abs(np.diff(luma, axis=0)))) if luma.shape[0] > 1 else 0.0
    detail = gx + gy
    flat = std < FLAT_STD and (p95 - p05) < FLAT_RANGE
    if mean < 24.0:
        tone = "black"
    elif mean > 232.0 and sat < 0.07:
        tone = "white"
    elif sat < 0.06:
        tone = "gray"
    else:
        tone = "blank"
    has_content = (not flat) and std >= CONTENT_STD
    return {
        "luma": luma,
        "mean": mean,
        "std": std,
        "p05": p05,
        "p95": p95,
        "sat": sat,
        "detail": detail,
        "flat": bool(flat),
        "tone": tone,
        "has_content": has_content,
        "blank": not has_content,
    }


def frame_diff_luma(luma_a, luma_b):
    if luma_a.shape != luma_b.shape:
        raise InputError("frame_diff_luma needs equal shapes")
    return float(np.mean(np.abs(np.asarray(luma_a, dtype=np.float32) - np.asarray(luma_b, dtype=np.float32))))


def frame_diff_rgb(a, b):
    return float(np.mean(np.abs(np.asarray(a, dtype=np.float32) - np.asarray(b, dtype=np.float32))))


def _tone_phrase(tone):
    return {
        "black": "black",
        "gray": "gray",
        "white": "white (blank canvas)",
        "blank": "blank",
    }.get(tone, tone)


# ---------------------------------------------------------------------------
# Still capture (never video)
# ---------------------------------------------------------------------------

def _fmt_seconds(ms):
    return f"{int(ms) / 1000:.3f}".rstrip("0").rstrip(".") or "0"


def _load_rgb_png(path, width, height):
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise MissingToolError("ffmpeg is required to analyze stills")
    proc = subprocess.run(
        [ffmpeg, "-v", "error", "-i", str(path), "-vf", f"scale={width}:{height}:flags=area",
         "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
        capture_output=True, timeout=60,
    )
    if proc.returncode != 0:
        tail = proc.stderr.decode("utf-8", "replace").strip().splitlines()[-2:]
        raise EngineError(f"ffmpeg could not decode still {path}: {' | '.join(tail)}")
    buf = np.frombuffer(proc.stdout, dtype=np.uint8)
    if buf.size != width * height * 3:
        raise EngineError(f"Unexpected still size for {path}: got {buf.size} bytes, wanted {width * height * 3}")
    return buf.reshape(height, width, 3).astype(np.float32)


def capture_stills(project, times_ms, *, elements=False, timeout=300, sample_long_side=160):
    """Capture stills at exact millisecond times. Returns [{time_ms, rgb, elements}]."""
    data = project.load_project()
    width, height, fps, duration_ms = (
        data["canvas"]["width"], data["canvas"]["height"], data["canvas"]["fps"], data["canvas"]["duration_ms"],
    )
    times_ms = sorted({max(0, min(int(t), max(0, duration_ms - 1))) for t in times_ms})
    if not times_ms:
        return []
    sw, sh = sample_size(width, height, long_side=sample_long_side)
    results = []
    if data["engine"] == "hyperframes":
        hf = find_hyperframes(project.root)
        if not hf:
            raise MissingToolError(
                "HyperFrames CLI not found; visual inspection needs it for frame-accurate stills. "
                "Install HyperFrames or use `cutline frame` with an engine on PATH."
            )
        cache_dir = project.meta / "cache"
        cache_dir.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix=".visual-", dir=str(cache_dir)) as td:
            outdir = Path(td) / "frames"
            elpath = Path(td) / "elements.json"
            cmd = [
                hf, "snapshot", str(project.root), "--at", ",".join(_fmt_seconds(t) for t in times_ms),
                "--no-end", "--json", "--output-dir", str(outdir),
            ]
            if elements:
                cmd += ["--elements", str(elpath)]
            try:
                proc = subprocess.run(cmd, cwd=str(project.root), capture_output=True, text=True, timeout=timeout, env=_hf_env())
            except subprocess.TimeoutExpired as exc:
                raise EngineError(f"Frame capture timed out after {timeout}s", code="visual_timeout") from exc
            if proc.returncode != 0:
                tail = ((proc.stderr or "") + "\n" + (proc.stdout or "")).strip().splitlines()[-5:]
                raise EngineError(f"Frame capture failed (exit {proc.returncode}): {' | '.join(tail)[:500]}", code="visual_capture_failed")
            try:
                payload = json.loads(proc.stdout[proc.stdout.find("{"): proc.stdout.rfind("}") + 1])
            except Exception as exc:
                raise EngineError(f"Frame capture returned non-JSON output: {exc}", code="visual_capture_failed") from exc
            frames = payload.get("frames") or []
            el_by_time = {}
            if elements and elpath.is_file():
                try:
                    el_data = json.loads(elpath.read_text(encoding="utf-8"))
                    for fr in el_data.get("frames") or []:
                        el_by_time[int(round(float(fr.get("time", 0)) * 1000))] = fr.get("elements") or []
                except Exception:
                    el_by_time = {}
            file_by_time = {}
            for fr in frames:
                t_ms = int(round(float(fr.get("time", 0)) * 1000))
                file_by_time[t_ms] = fr.get("path")
            for t in times_ms:
                path = file_by_time.get(t)
                if not path:
                    # Snap to the closest returned frame time.
                    match = min(file_by_time, key=lambda k: abs(k - t)) if file_by_time else None
                    path = file_by_time.get(match) if match is not None else None
                if not path or not Path(path).is_file():
                    raise EngineError(f"Frame capture did not return a still for {t} ms", code="visual_capture_failed")
                rgb = _load_rgb_png(path, sw, sh)
                results.append({"time_ms": t, "rgb": rgb, "elements": el_by_time.get(t)})
        return results
    if data["engine"] == "remotion":
        from .engine_tools import snapshot as remotion_snapshot
        tmp = tempfile.mkdtemp(prefix="cutline-remotion-visual-")
        try:
            for t in times_ms:
                out = Path(tmp) / f"frame-{t}.png"
                remotion_snapshot(data, project.root, t, str(out))
                results.append({"time_ms": t, "rgb": _load_rgb_png(out, sw, sh), "elements": None})
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        return results
    raise EngineError(f"Unsupported engine {data['engine']!r}")


# ---------------------------------------------------------------------------
# Analysis
# ---------------------------------------------------------------------------

def _issue(code, severity, message, *, time_ms=None, end_ms=None, items=None, box=None, refs=None, metrics=None, suffix=""):
    base = f"{code}:{suffix}" if suffix else code
    issue = {
        "id": base,
        "code": code,
        "severity": severity,
        "source": "visual",
        "message": message,
        "fix": VISUAL_FIXES.get(code, "Inspect the frame window with `cutline visual check --at <time>`."),
    }
    if time_ms is not None:
        issue["time_ms"] = int(time_ms)
    if end_ms is not None:
        issue["end_ms"] = int(end_ms)
    if items:
        issue["items"] = list(items)
    if box is not None:
        issue["box"] = box
    if refs:
        issue["refs"] = refs
    if metrics:
        issue["metrics"] = metrics
    return issue


def analyze_cut_window(frames, cut_ms, *, fps, outgoing=None, incoming=None, transition=None, refs=None, scene_id=None, gaming=False):
    """Analyze stills around one cut.

    frames: list of {time_ms, rgb, stats} sorted by time. Returns (issues, cut_info).
    """
    frame_ms = 1000.0 / float(fps)
    frames = sorted(frames, key=lambda f: f["time_ms"])
    issues = []
    cut_ms = int(cut_ms)
    trans = transition if (transition and transition.get("duration_ms")) else None
    trans_start = int(trans["at_ms"]) if trans else None
    trans_end = int(trans["at_ms"] + trans["duration_ms"]) if trans else None
    is_dip = bool(trans and trans.get("kind") == "dip")

    def in_declared_window(t):
        return bool(trans and trans_start <= t < trans_end)

    # ---- Flash / blank frame runs --------------------------------------
    flash_runs = []
    run = []
    for i, fr in enumerate(frames):
        allowed_flat = is_dip and in_declared_window(fr["time_ms"])
        if fr["stats"]["blank"] and not allowed_flat:
            run.append(fr)
        else:
            if run:
                flash_runs.append(run)
                run = []
    if run:
        flash_runs.append(run)

    flash_times = []
    for run in flash_runs:
        i0 = frames.index(run[0])
        i1 = frames.index(run[-1])
        before = frames[i0 - 1] if i0 > 0 else None
        after = frames[i1 + 1] if i1 + 1 < len(frames) else None
        near_cut = run[0]["time_ms"] - 2 * frame_ms <= cut_ms <= run[-1]["time_ms"] + 2 * frame_ms
        # A flat run counts as a defect when content exists on at least one side
        # and it sits at/next to the cut (or is a lone flat frame in the window).
        content_neighbours = sum(1 for nb in (before, after) if nb is not None and nb["stats"]["has_content"])
        lone_in_window = len(run) == 1 and before is not None and after is not None
        if not (near_cut or lone_in_window) or content_neighbours == 0:
            continue
        tone = max(set(f["stats"]["tone"] for f in run), key=[f["stats"]["tone"] for f in run].count)
        t0, t1 = run[0]["time_ms"], run[-1]["time_ms"] + int(round(frame_ms))
        for fr in run:
            flash_times.append(fr["time_ms"])
        first_frame = ms_to_frame(t0, fps)
        last_frame = ms_to_frame(t1 - 1, fps)
        n_frames = len(run)
        span_ms = t1 - t0
        mean_luma = float(np.mean([f["stats"]["mean"] for f in run]))
        std_luma = float(np.mean([f["stats"]["std"] for f in run]))
        if n_frames == 1:
            code = "flash_frame"
            message = (
                f"1-frame {_tone_phrase(tone)} flash at {fmt_time(t0, digits=3)} ({t0} ms, frame {first_frame}) "
                f"between content frames at cut {cut_ms} ms. Mean luminance {mean_luma:.0f}, std {std_luma:.1f}."
            )
        else:
            code = "blank_frames"
            message = (
                f"{n_frames} {_tone_phrase(tone)} frames ({span_ms} ms) at {fmt_time(t0, digits=3)} "
                f"({t0}-{t1} ms, frames {first_frame}-{last_frame}) at cut {cut_ms} ms. "
                f"Mean luminance {mean_luma:.0f}."
            )
        if not gaming:
            issues.append(_issue(
                code, "error", message, time_ms=t0, end_ms=t1,
                items=[x for x in (outgoing, incoming) if x], refs=refs,
                metrics={"tone": tone, "frames": n_frames, "cut_ms": cut_ms, "mean": round(mean_luma, 1), "std": round(std_luma, 2)},
                suffix=f"{scene_id or incoming or 'cut'}@{t0}",
            ))

    # ---- Jump and smoothness -------------------------------------------
    content = [f for f in frames if f["stats"]["has_content"]]
    before_c = [f for f in content if f["time_ms"] < cut_ms]
    after_c = [f for f in content if f["time_ms"] >= cut_ms]
    jump = None
    if before_c and after_c:
        jump = frame_diff_luma(before_c[-1]["stats"]["luma"], after_c[0]["stats"]["luma"])
    near_before = [f for f in frames if f["time_ms"] < cut_ms]
    near_after = [f for f in frames if f["time_ms"] >= cut_ms]
    raw_jump = frame_diff_luma(near_before[-1]["stats"]["luma"], near_after[0]["stats"]["luma"]) if (near_before and near_after) else None

    smooth = None
    if trans:
        interior = [f for f in frames if trans_start <= f["time_ms"] <= trans_end]
        pre_chain = [f for f in frames if f["time_ms"] < trans_start]
        chain = ([pre_chain[-1]] if pre_chain else []) + interior
        steps = [
            round(frame_diff_luma(a["stats"]["luma"], b["stats"]["luma"]), 2)
            for a, b in zip(chain, chain[1:])
        ]
        total_change = (
            frame_diff_luma(chain[0]["stats"]["luma"], chain[-1]["stats"]["luma"])
            if len(chain) >= 2 else None
        )
        max_step = max(steps) if steps else None
        smooth = True
        broken_reason = None
        if len(interior) < 3 or total_change is None:
            broken_reason = "not enough stills inside the transition window to verify a blend"
        elif total_change >= 10.0:
            # A smooth crossfade/dip spreads the change over several frames,
            # including the step from the outgoing frame into the window. A
            # missing runtime shows one big jump instead of a gradual blend.
            limit = 0.72 if is_dip else 0.62
            if max_step is not None and max_step >= max(8.0, limit * total_change):
                if max_step >= 0.85 * max(raw_jump or 0.0, total_change):
                    broken_reason = (
                        f"frames jump {max_step:.1f} luminance levels in one step inside the {trans.get('duration_ms')} ms "
                        f"{trans.get('kind')} transition (total change {total_change:.1f}); the blend is missing"
                    )
            if broken_reason is None:
                interior_blank = [f for f in interior if f["stats"]["blank"]]
                if interior_blank and not is_dip:
                    broken_reason = f"{len(interior_blank)} blank frame(s) appear inside the {trans.get('kind')} transition window"
        if broken_reason:
            smooth = None if gaming else False
            if not gaming:
                issues.append(_issue(
                    "transition_broken", "error",
                f"Transition {trans.get('id')} ({trans.get('kind')}, {trans.get('duration_ms')} ms) at cut {cut_ms} ms is broken: {broken_reason}.",
                time_ms=cut_ms, end_ms=trans_end, items=[trans.get("id")] + [x for x in (outgoing, incoming) if x],
                refs=refs, metrics={"kind": trans.get("kind"), "steps": steps, "total_change": round(total_change, 2) if total_change is not None else None},
                suffix=f"{trans.get('id')}",
            ))
    else:
        # No declared transition: compare the jump across the cut with the
        # motion between neighbouring frames on each side (in-scene motion).
        pre = [f for f in frames if f["time_ms"] < cut_ms - 1]
        post = [f for f in frames if f["time_ms"] >= cut_ms + 1]
        baseline_steps = []
        if len(pre) >= 2:
            baseline_steps.append(frame_diff_luma(pre[-2]["stats"]["luma"], pre[-1]["stats"]["luma"]))
        if len(post) >= 2:
            baseline_steps.append(frame_diff_luma(post[0]["stats"]["luma"], post[1]["stats"]["luma"]))
        baseline = max(baseline_steps) if baseline_steps else 0.0
        if raw_jump is not None and raw_jump >= ABRUPT_JUMP and not flash_times:
            smooth = None if gaming else False
            lbl = f"{outgoing or '?'} -> {incoming or '?'}"
            if not gaming:
                issues.append(_issue(
                    "abrupt_transition", ABRUPT_SEVERITY,
                    f"Abrupt cut {lbl} at {fmt_time(cut_ms, digits=3)} ({cut_ms} ms, frame {ms_to_frame(cut_ms, fps)}): "
                    f"neighbouring frames jump {raw_jump:.1f} luminance levels in one frame with no transition animation "
                    f"(normal in-scene motion {baseline:.1f}).",
                    time_ms=cut_ms, items=[x for x in (outgoing, incoming) if x], refs=refs,
                    metrics={"jump": round(raw_jump, 2), "baseline_motion": round(baseline, 2), "outgoing": outgoing, "incoming": incoming},
                    suffix=f"{scene_id or incoming or 'cut'}@{cut_ms}",
                ))

    # ---- Per-frame stats summary ---------------------------------------
    frames_out = []
    for fr in frames:
        st = fr["stats"]
        frames_out.append({
            "time_ms": fr["time_ms"], "frame": ms_to_frame(fr["time_ms"], fps),
            "mean": round(st["mean"], 1), "std": round(st["std"], 2), "sat": round(st["sat"], 3),
            "flat": st["flat"], "tone": st["tone"], "has_content": st["has_content"], "blank": st["blank"],
        })
    info = {
        "at_ms": cut_ms,
        "outgoing": outgoing,
        "incoming": incoming,
        "frame": ms_to_frame(cut_ms, fps),
        "jump": round(raw_jump, 2) if raw_jump is not None else None,
        "content_jump": round(jump, 2) if jump is not None else None,
        "transition": (
            {"id": trans.get("id"), "kind": trans.get("kind"), "at_ms": trans_start, "duration_ms": trans.get("duration_ms")}
            if trans else None
        ),
        "smooth": smooth,
        "flash_frames": flash_times,
        "frames": frames_out,
    }
    return issues, info


def analyze_layout(elements, canvas, time_ms, *, scene_id=None, refs=None):
    """Find overlapping and clipped visible text boxes in a HyperFrames `--elements` frame."""
    width, height = canvas["width"], canvas["height"]
    if not elements:
        return []
    texts = []
    seen = set()
    for el in elements:
        if el.get("kind") != "text":
            continue
        box = el.get("box")
        if not isinstance(box, (list, tuple)) or len(box) != 4:
            continue
        try:
            x1, y1, x2, y2 = (float(v) for v in box)
        except (TypeError, ValueError):
            continue
        selector = str(el.get("selector") or "")
        label = str(el.get("label") or "").strip()
        key = (selector, label, round(x1, 4), round(y1, 4), round(x2, 4), round(y2, 4))
        if key in seen:
            continue
        seen.add(key)
        texts.append({
            "selector": selector, "label": label,
            "x1": x1 * width, "y1": y1 * height, "x2": x2 * width, "y2": y2 * height,
        })
    issues = []
    idx = f"{scene_id or 'frame'}@{int(time_ms)}"
    # Clipping.
    for t in texts:
        overflow_l = max(0.0, -t["x1"])
        overflow_t = max(0.0, -t["y1"])
        overflow_r = max(0.0, t["x2"] - width)
        overflow_b = max(0.0, t["y2"] - height)
        if max(overflow_l, overflow_t, overflow_r, overflow_b) > CLIP_MARGIN_PX:
            bx = int(round(min(t["x1"], width - 1)))
            by = int(round(min(t["y1"], height - 1)))
            bw = int(round(max(8.0, min(t["x2"], width) - max(t["x1"], 0))))
            bh = int(round(max(8.0, min(t["y2"], height) - max(t["y1"], 0))))
            issues.append(_issue(
                "element_clipped", "error",
                f"Element {t['selector']} '{t['label'][:40]}' is clipped by the canvas at {fmt_time(time_ms)} "
                f"({time_ms} ms): box {int(round(t['x1']))},{int(round(t['y1']))} to {int(round(t['x2']))},{int(round(t['y2']))} on {width}x{height}.",
                time_ms=time_ms, items=[t["selector"]], box={"x": bx, "y": by, "w": bw, "h": bh}, refs=refs,
                suffix=f"{t['selector']}@{int(time_ms)}",
            ))
    # Overlaps (ignore nested/contained boxes such as spans inside headings).
    min_area = MIN_OVERLAP_AREA_FRAC * width * height
    def _is_descendant(sel_child, sel_parent):
        return sel_child.startswith((sel_parent + " ", sel_parent + ">", sel_parent + ".", sel_parent + ":", sel_parent + "["))

    def _is_nested(sel_a, sel_b):
        # Parent and child boxes legitimately overlap (for example a heading and
        # its inline <em> highlight). Selector ancestry tells them apart.
        return _is_descendant(sel_a, sel_b) or _is_descendant(sel_b, sel_a)

    # Overlap checks use top-level text boxes only; child boxes (a heading's
    # inline <em>, nested spans) would otherwise report the same collision twice.
    top_texts = [
        t for t in texts
        if not any(other is not t and _is_descendant(t["selector"], other["selector"]) for other in texts)
    ]
    for i, a in enumerate(top_texts):
        for b in top_texts[i + 1:]:
            if _is_nested(a["selector"], b["selector"]):
                continue
            ix1, iy1 = max(a["x1"], b["x1"]), max(a["y1"], b["y1"])
            ix2, iy2 = min(a["x2"], b["x2"]), min(a["y2"], b["y2"])
            iw, ih = ix2 - ix1, iy2 - iy1
            if iw <= 0 or ih <= 0:
                continue
            inter = iw * ih
            if inter < min_area:
                continue
            area_a = max(1.0, (a["x2"] - a["x1"]) * (a["y2"] - a["y1"]))
            area_b = max(1.0, (b["x2"] - b["x1"]) * (b["y2"] - b["y1"]))
            if inter / area_a >= 0.80 or inter / area_b >= 0.80:
                continue  # nested or identical box
            ratio = inter / min(area_a, area_b)
            if ratio < MIN_OVERLAP_RATIO:
                continue
            issues.append(_issue(
                "text_overlap", "error",
                f"Text overlap at {fmt_time(time_ms)} ({time_ms} ms): {a['selector']} '{a['label'][:32]}' and "
                f"{b['selector']} '{b['label'][:32]}' overlap {int(round(ratio * 100))}% over {int(round(iw))}x{int(round(ih))} px.",
                time_ms=time_ms, end_ms=None, items=[a["selector"], b["selector"]],
                box={"x": int(round(ix1)), "y": int(round(iy1)), "w": int(round(iw)), "h": int(round(ih))},
                refs=refs, suffix=f"{a['selector']}|{b['selector']}",
            ))
    return issues


def _scene_refs(project, index, scene_ids):
    entry = project.get("entry")
    refs = []
    for sid in scene_ids:
        if not sid:
            continue
        scene = next((s for s in (index or {}).get("scenes", []) if s.get("id") == sid), None)
        if scene:
            refs.append({"file": entry, "line": scene.get("line"), "selector": scene.get("selector"), "label": f"scene {sid}"})
    return refs


def cut_points(index, state):
    """Scene boundaries plus declared transitions, in time order."""
    scenes = sorted((index or {}).get("scenes") or [], key=lambda s: (s.get("start_ms") or 0, s.get("line") or 0))
    cuts = {}
    for i, scene in enumerate(scenes):
        start = scene.get("start_ms")
        if not start or start <= 0:
            continue
        prev = None
        for earlier in scenes[:i]:
            if (earlier.get("end_ms") or 0) <= start:
                prev = earlier
        if prev is None and i > 0:
            prev = scenes[i - 1]
        cuts[int(start)] = {
            "at_ms": int(start), "outgoing": prev.get("id") if prev else None,
            "incoming": scene.get("id"), "scene_id": scene.get("id"),
        }
    for tr in state.get("transitions") or []:
        at = int(tr.get("at_ms", 0))
        base = min(cuts.items(), key=lambda kv: abs(kv[0] - at))[1] if cuts else None
        if base and abs(base["at_ms"] - at) <= 40:
            continue
        cuts[at] = {
            "at_ms": at, "outgoing": tr.get("from_scene"), "incoming": tr.get("scene") or base and base.get("incoming"),
            "scene_id": tr.get("scene") or (base and base.get("scene_id")),
        }
    return [cuts[k] for k in sorted(cuts)]


def transition_sample_times(at_ms, duration_ms, frame_ms, dense_limit=18):
    """Still times across a transition window. Short transitions are sampled on
    every frame so a single-frame flash inside the blend cannot slip through."""
    steps = max(1, int(math.floor(duration_ms / frame_ms + 1e-6)))
    if steps <= dense_limit:
        ks = list(range(0, steps + 1))
    else:
        ks = sorted(set([0, 1, 2, 3, steps // 4, steps // 2, (3 * steps) // 4, steps - 3, steps - 2, steps - 1, steps]))
    out = [int(round(at_ms + k * frame_ms)) for k in ks]
    out.append(int(round(at_ms + duration_ms)))
    return sorted(set(out))


def build_sample_plan(index, state, project):
    fps = project["canvas"]["fps"]
    duration_ms = project["canvas"]["duration_ms"]
    frame_ms = 1000.0 / float(fps)
    cuts = cut_points(index, state)
    transitions = state.get("transitions") or []
    times = set()

    def add(t):
        t = int(round(t))
        if 0 <= t < duration_ms:
            times.add(t)

    for cut in cuts:
        at = cut["at_ms"]
        tr = next((t for t in transitions if abs(int(t.get("at_ms", -10**9)) - at) <= 40), None)
        cut["transition"] = tr
        if tr:
            d = int(tr["duration_ms"])
            for t in (at - 2 * frame_ms, at - frame_ms):
                add(t)
            for t in transition_sample_times(at, d, frame_ms):
                add(t)
            add(at + d + frame_ms)
        else:
            for k in (-2, -1, 0, 1, 2):
                add(at + k * frame_ms)
    # Stable moments for layout checks: scene start + 0.8 s and midpoint.
    for scene in (index or {}).get("scenes") or []:
        s, e = scene.get("start_ms"), scene.get("end_ms")
        if s is None or e is None:
            continue
        add(s + 800)
        add((s + e) / 2.0)
    for ov in state.get("overlays") or []:
        add((ov["start_ms"] + ov["end_ms"]) / 2.0)
    return {"cuts": cuts, "times_ms": sorted(times)}


def _dedupe_issues(issues):
    out = []
    seen = {}
    for issue in issues:
        key = issue["id"]
        if key in seen:
            n = seen[key] + 1
            seen[key] = n
            issue = dict(issue)
            issue["id"] = f"{key}#{n}"
        else:
            seen[key] = 0
        out.append(issue)
    return out


def run_visual(project, *, at_ms=None, layout=True, save=True, timeout=300):
    """Run visual diagnostics. With at_ms, inspect only the window around that time."""
    data = project.load_project()
    state = project.load_state()
    index = project.load_index(refresh=True)
    fps = data["canvas"]["fps"]
    duration_ms = data["canvas"]["duration_ms"]
    frame_ms = 1000.0 / float(fps)
    gaming = bool(state.get("gaming_skill"))
    warnings = []
    issues = []
    cuts_info = []
    plan_meta = {}

    if at_ms is not None:
        at_ms = max(0, min(int(at_ms), max(0, duration_ms - 1)))
        times = sorted({int(round(min(max(0.0, at_ms + k * frame_ms), max(0, duration_ms - 1)))) for k in (-2, -1, 0, 1, 2)})
        plan_cuts = []
        for cut in cut_points(index, state):
            if abs(cut["at_ms"] - at_ms) <= 2.5 * frame_ms:
                tr = next((t for t in state.get("transitions") or [] if abs(int(t.get("at_ms", -10**9)) - cut["at_ms"]) <= 40), None)
                cut = dict(cut, transition=tr)
                plan_cuts.append(cut)
                if tr:
                    d = int(tr["duration_ms"])
                    for t in transition_sample_times(cut["at_ms"], d, frame_ms):
                        times.append(int(round(min(max(0.0, t), max(0, duration_ms - 1)))))
        if layout:
            times.append(at_ms)
        times = sorted(set(times))
        plan_meta = {"at_ms": at_ms, "window_ms": [times[0], times[-1]]}
    else:
        plan = build_sample_plan(index, state, data)
        plan_cuts = plan["cuts"]
        times = plan["times_ms"]
        plan_meta = {"at_ms": None, "window_ms": [times[0], times[-1]] if times else None}

    stills = capture_stills(project, times, elements=bool(layout), timeout=timeout) if times else []
    analyzed = []
    for fr in stills:
        st = frame_stats(fr["rgb"])
        analyzed.append({**fr, "stats": st})
    by_time = {f["time_ms"]: f for f in analyzed}

    if at_ms is not None:
        # Quick window: analyze known cuts nearby; otherwise look for a flash in the sequence.
        if not plan_cuts:
            near = [f for f in analyzed if 0 <= f["time_ms"] - times[0] <= 4 * frame_ms + 2]
            # Treat the window centre as a pseudo-cut for flash detection.
            temp = {
                "at_ms": at_ms, "outgoing": None, "incoming": None, "scene_id": None, "transition": None,
            }
            fl_issues, info = analyze_cut_window(analyzed, at_ms, fps=fps, outgoing=None, incoming=None, transition=None, refs=[], scene_id=None)
            # Only keep blank-frame findings for non-cut windows; an abrupt jump at an arbitrary
            # moment is not classified without a scene boundary.
            for iss in fl_issues:
                if iss["code"] in ("flash_frame", "blank_frames") and not gaming:
                    issues.append(iss)
            if not fl_issues:
                info["smooth"] = None
            cuts_info.append(info)
        else:
            for cut in plan_cuts:
                at = cut["at_ms"]
                tr_cut = cut.get("transition")
                scope = max(3.2 * frame_ms, (int(tr_cut["duration_ms"]) + 2.6 * frame_ms) if tr_cut else 3.2 * frame_ms)
                window = [f for f in analyzed if abs(f["time_ms"] - at) <= scope]
                refs = _scene_refs(data, index, [cut.get("outgoing"), cut.get("incoming")])
                cut_issues, info = analyze_cut_window(
                    window, at, fps=fps, outgoing=cut.get("outgoing"), incoming=cut.get("incoming"),
                    transition=cut.get("transition"), refs=refs, scene_id=cut.get("scene_id"), gaming=gaming,
                )
                issues.extend(cut_issues)
                cuts_info.append(info)
    else:
        for cut in plan_cuts:
            at = cut["at_ms"]
            tr = cut.get("transition")
            if tr:
                scope = int(tr["duration_ms"]) + 2.6 * frame_ms
            else:
                scope = 2.6 * frame_ms
            window = [f for f in analyzed if abs(f["time_ms"] - at) <= scope]
            refs = _scene_refs(data, index, [cut.get("outgoing"), cut.get("incoming")])
            cut_issues, info = analyze_cut_window(
                window, at, fps=fps, outgoing=cut.get("outgoing"), incoming=cut.get("incoming"),
                transition=tr, refs=refs, scene_id=cut.get("scene_id"), gaming=gaming,
            )
            issues.extend(cut_issues)
            cuts_info.append(info)

    # ---- Layout analysis (stable frames only) ---------------------------
    if layout:
        layout_times = set()
        if at_ms is not None:
            layout_times.add(at_ms)
        else:
            for scene in index.get("scenes") or []:
                s, e = scene.get("start_ms"), scene.get("end_ms")
                if s is None or e is None:
                    continue
                for t in (s + 800, (s + e) // 2):
                    if s <= t < e:
                        layout_times.add(int(t))
            for ov in state.get("overlays") or []:
                layout_times.add(int((ov["start_ms"] + ov["end_ms"]) // 2))
        for t in sorted(layout_times):
            fr = by_time.get(t)
            if not fr or fr.get("elements") is None:
                continue
            scene = next((s for s in index.get("scenes") or [] if s.get("start_ms", 0) <= t < s.get("end_ms", 0)), None)
            refs = _scene_refs(data, index, [scene.get("id")] if scene else [])
            issues.extend(analyze_layout(fr["elements"], data["canvas"], t, scene_id=scene.get("id") if scene else None, refs=refs))

    issues = _dedupe_issues(sorted(issues, key=lambda i: (0 if i["severity"] == "error" else 1 if i["severity"] == "warning" else 2, i.get("time_ms") is None, i.get("time_ms", 0), i["code"], i["id"])))
    summary = {
        "error": sum(1 for i in issues if i["severity"] == "error"),
        "warning": sum(1 for i in issues if i["severity"] == "warning"),
        "info": sum(1 for i in issues if i["severity"] == "info"),
    }
    report = {
        "ok": summary["error"] == 0,
        "generated_at": now_iso(),
        "revision": state.get("revision"),
        "engine": data["engine"],
        "fps": fps,
        "duration_ms": duration_ms,
        "mode": "window" if at_ms is not None else "full",
        **plan_meta,
        "frames_captured": len(analyzed),
        "sample_times_ms": [f["time_ms"] for f in analyzed],
        "cuts": cuts_info,
        "summary": {**summary, "total": len(issues)},
        "issues": issues,
        "warnings": warnings,
    }
    if save:
        out = project.meta / "visual.json"
        out.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return report
