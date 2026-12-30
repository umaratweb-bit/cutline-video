"""Combined deterministic checks: layout, collisions, safe areas, sync, markers."""

from pathlib import Path

from .geometry import (
    box_inside, box_intersection, canvas, canvas_bounds, caption_layout,
    overlay_size, safe_bounds,
)
from .beats import load_beats
from .model import now_iso
from .sync import run_sync
from .timecode import fmt_time

SEVERITY_LABEL = {"error": "ERROR", "warning": "WARN", "info": "INFO"}
SEVERITY_ORDER = {"error": 0, "warning": 1, "info": 2}

SYNC_FIXES = {
    "audio_duration": "Match the root composition duration to the audio, or trim the audio and re-run transcribe.",
    "script_mismatch": "Listen at the timestamp or update the script/caption text to what was actually said.",
    "cut_inside_word": "Move the cut to the nearest word boundary or pause (for example `cutline align <scene> --to-word \"<phrase>\"` or `cutline cut <scene> --to <seconds> --dry-run` first).",
    "cut_off_sentence": "Move the cut to the sentence or pause boundary: `cutline align <scene> --to-word \"<first words>\"` or `cutline cut <scene> --to <seconds> --dry-run`.",
    "cut_off_beat": "Snap the cut to the nearest vocal beat: `cutline align <scene> --to-nearest-beat --dry-run` then without --dry-run.",
    "audio_offset": "Set the audio element's data-start to 0 so words, beats and cuts share one zero point.",
    "caption_off_speech": "Retime the caption onto spoken words: `cutline captions update <id> --start ... --end ...` or rebuild with `cutline captions build`.",
    "caption_drift": "Align the caption with its words: `cutline align <caption-id> --to-word \"<phrase>\"` or rebuild with `cutline captions build`.",
    "anchor_drift": "Run `cutline overlay update <id> --from-word <phrase> --hold <seconds>` to restore the word anchor.",
    "word_moved": "Re-run `cutline overlay update <id> --from-word <phrase> --hold <seconds>` after checking the new transcript.",
    "phrase_not_found": "Re-anchor the overlay with a phrase that exists in the current transcript.",
    "missing_anchor": "Re-run `cutline overlay update <id> --from-word <phrase> --hold <seconds>`.",
    "missing_overlay": "Remove the stale anchor by rebuilding the overlay or `cutline overlay list`.",
    "captions_missing": "Run `cutline captions build`.",
    "caption_overlap": "Trim one of the overlapping cues with `cutline captions update <id> --end ...`.",
}


def _overlap_window(a_start, a_end, b_start, b_end):
    start, end = max(a_start, b_start), min(a_end, b_end)
    return (start, end) if end > start else None


def build_issues(project, state, transcript, index, *, root=None, engine_check=False, strict=False, beats_data=None, visual_report=None, skip_sync=False):
    width, height, _, duration_ms = canvas(project)
    safe = safe_bounds(project)
    cbound = canvas_bounds(project)
    issues = []
    counters = {}

    def add(code, severity, message, fix, *, time_ms=None, end_ms=None, items=None,
            box=None, refs=None, source="cutline", suffix=""):
        base = f"{code}:{suffix}" if suffix else code
        n = counters.get(base, 0) + 1
        counters[base] = n
        issue = {
            "id": base if n == 1 else f"{base}#{n}",
            "code": code,
            "severity": severity,
            "message": message,
            "fix": fix,
            "source": source,
        }
        if time_ms is not None:
            issue["time_ms"] = int(time_ms)
        if end_ms is not None:
            issue["end_ms"] = int(end_ms)
        if items:
            issue["items"] = list(items)
        if box:
            issue["box"] = box
        if refs:
            issue["refs"] = refs
        issues.append(issue)
        return issue

    cues = sorted(state["captions"].get("cues", []), key=lambda c: c["start_ms"])
    overlay_styles = state.get("overlay_styles", {})

    # ---- Captions -------------------------------------------------------
    cue_layouts = {}
    for cue in cues:
        layout = caption_layout(project, state, cue)
        cue_layouts[cue["id"]] = layout
        if len(layout["lines"]) > layout["max_lines"]:
            add(
                "caption_lines", "error",
                f"Caption {cue['id']} wraps to {len(layout['lines'])} lines (limit {layout['max_lines']}): "
                f"'{cue.get('text', '')}'. Lower-third captions must stay within {layout['max_lines']} lines.",
                "Shorten the cue with `cutline captions update <id> --text ...` or rebuild with `--max-chars` lower.",
                time_ms=cue["start_ms"], end_ms=cue["end_ms"], items=[cue["id"]],
                box=layout["box"], suffix=cue["id"], refs=[{"file": project.get("entry"), "selector": ".cl-caption"}],
            )
        if not box_inside(layout["box"], safe):
            add(
                "caption_safe_area", "error",
                f"Caption {cue['id']} box extends outside the safe area.",
                "Adjust the caption style (bottom_margin / max_width_ratio) or project safe_area.",
                time_ms=cue["start_ms"], end_ms=cue["end_ms"], items=[cue["id"]],
                box=layout["box"], suffix=cue["id"],
            )
        dur = cue["end_ms"] - cue["start_ms"]
        if dur < 600:
            add(
                "caption_too_short", "warning",
                f"Caption {cue['id']} is on screen for only {dur} ms around {fmt_time(cue['start_ms'])}.",
                "Extend its end with `cutline captions update <id> --end ...` or merge it with the next cue.",
                time_ms=cue["start_ms"], end_ms=cue["end_ms"], items=[cue["id"]],
                box=layout["box"], suffix=cue["id"],
            )
        style_max = int(state["captions"].get("style", {}).get("max_lines", 2))
        if dur > 5000:
            add(
                "caption_too_long", "warning",
                f"Caption {cue['id']} stays on screen for {dur / 1000:.1f}s around {fmt_time(cue['start_ms'])}.",
                "Split the cue so viewers see a change, or check for a long pause.",
                time_ms=cue["start_ms"], end_ms=cue["end_ms"], items=[cue["id"]],
                box=layout["box"], suffix=cue["id"],
            )
    for prev, cur in zip(cues, cues[1:]):
        if cur["start_ms"] < prev["end_ms"]:
            add(
                "caption_overlap", "error",
                f"Captions {prev['id']} and {cur['id']} overlap at {fmt_time(cur['start_ms'])} by "
                f"{prev['end_ms'] - cur['start_ms']} ms.",
                f"Trim {cur['id']} start or {prev['id']} end so the cues do not stack.",
                time_ms=cur["start_ms"], end_ms=prev["end_ms"], items=[prev["id"], cur["id"]],
                box=cue_layouts[prev["id"]]["box"], suffix=f"{prev['id']}-{cur['id']}",
            )

    # ---- Overlays -------------------------------------------------------
    overlays = state.get("overlays", [])
    for ov in overlays:
        box = ov["box"]
        if not isinstance(box, dict):
            continue
        if not box_inside(box, cbound):
            add(
                "overlay_out_of_canvas", "error",
                f"Overlay {ov['id']} box {box['x']},{box['y']},{box['w']},{box['h']} leaves the "
                f"{width}x{height} canvas.",
                f"Move it back with `cutline overlay update {ov['id']} --slot top-right` or a valid --box.",
                time_ms=ov["start_ms"], end_ms=ov["end_ms"], items=[ov["id"]], box=box,
                suffix=ov["id"],
            )
            continue
        if not box_inside(box, safe):
            add(
                "overlay_safe_area", "warning",
                f"Overlay {ov['id']} sits outside the title-safe area.",
                f"Snap it to a safe slot: `cutline overlay update {ov['id']} --slot top-right`.",
                time_ms=ov["start_ms"], end_ms=ov["end_ms"], items=[ov["id"]], box=box,
                suffix=ov["id"],
            )
        try:
            need_w, need_h, _, _ = overlay_size(project, state, ov.get("text", ""), ov.get("style", "popup"))
        except Exception:
            need_w = need_h = 0
        if need_w and (need_w > box["w"] + 2 or need_h > box["h"] + 2):
            add(
                "overlay_text_overflow", "error",
                f"Overlay {ov['id']} text needs about {need_w}x{need_h} px but its box is "
                f"{box['w']}x{box['h']} px, so the text will clip.",
                f"Reset the box: `cutline overlay update {ov['id']} --slot top-right` or shorten the text.",
                time_ms=ov["start_ms"], end_ms=ov["end_ms"], items=[ov["id"]], box=box,
                suffix=ov["id"],
            )
        if ov["end_ms"] - ov["start_ms"] < 500:
            add(
                "overlay_too_short", "warning",
                f"Overlay {ov['id']} is visible for only {ov['end_ms'] - ov['start_ms']} ms.",
                f"Increase --hold when updating {ov['id']} (aim for at least 1.2s).",
                time_ms=ov["start_ms"], end_ms=ov["end_ms"], items=[ov["id"]], box=box,
                suffix=ov["id"],
            )

    for i, a in enumerate(overlays):
        for b in overlays[i + 1:]:
            window = _overlap_window(a["start_ms"], a["end_ms"], b["start_ms"], b["end_ms"])
            if not window:
                continue
            inter = box_intersection(a["box"], b["box"])
            if not inter:
                continue
            add(
                "collision", "error",
                f"Overlay {a['id']} overlaps overlay {b['id']} from {window[0] / 1000:.1f}s to "
                f"{window[1] / 1000:.1f}s ({inter['w']}x{inter['h']} px overlap).",
                f"Move {b['id']} to a free slot: `cutline overlay find-space --text ... --from-word ... --hold ...`.",
                time_ms=window[0], end_ms=window[1], items=[a["id"], b["id"]], box=inter,
                suffix=f"{a['id']}-{b['id']}",
            )
        for cue in cues:
            window = _overlap_window(a["start_ms"], a["end_ms"], cue["start_ms"], cue["end_ms"])
            if not window:
                continue
            cbox = cue_layouts[cue["id"]]["box"]
            inter = box_intersection(a["box"], cbox)
            if not inter:
                continue
            add(
                "collision", "error",
                f"Overlay {a['id']} overlaps caption {cue['id']} from {window[0] / 1000:.1f}s to "
                f"{window[1] / 1000:.1f}s ({inter['w']}x{inter['h']} px overlap).",
                f"Move {a['id']} with `cutline overlay update {a['id']} --slot top-...` or shorten --hold.",
                time_ms=window[0], end_ms=window[1], items=[a["id"], cue["id"]], box=inter,
                suffix=f"{a['id']}-{cue['id']}",
            )

    # ---- Sync -----------------------------------------------------------
    if beats_data is None and root is not None:
        try:
            beats_data = load_beats(root)
        except Exception:
            beats_data = None
    checks = [] if skip_sync else run_sync(project, state, transcript, index, beats_data)
    cut_codes = ("cut_inside_word", "cut_off_sentence", "cut_off_beat")
    for chk in checks:
        if chk["ok"]:
            continue
        code = chk["code"]
        if code == "caption_overlap":
            continue  # already reported above with a box
        severity = chk.get("severity", "error")
        items = []
        for key in ("target_overlay", "caption_id"):
            if chk.get(key):
                items.append(chk[key])
        if code in cut_codes and chk.get("scene"):
            items.append(chk["scene"])
        box = None
        if chk.get("target_overlay"):
            ov = next((o for o in overlays if o["id"] == chk["target_overlay"]), None)
            if ov:
                box = ov["box"]
        refs = chk.get("refs")
        if code in cut_codes and index:
            scene = next((s for s in index.get("scenes", []) if s.get("id") == chk.get("scene")), None)
            if scene:
                refs = [{"file": project.get("entry"), "line": scene.get("line"), "selector": scene.get("selector")}]
        add(
            code, severity, chk["message"], SYNC_FIXES.get(code, "Inspect with `cutline sync at <time>`."),
            time_ms=chk.get("time_ms") if chk.get("time_ms") is not None else (chk.get("actual_ms") if chk.get("actual_ms") is not None else chk.get("start_ms")),
            end_ms=chk.get("end_ms"), items=items, box=box, refs=refs, suffix="-".join(items) or code,
        )

    # ---- Visual (still-frame) diagnostics ---------------------------------
    if visual_report:
        for vis in visual_report.get("issues") or []:
            entry = dict(vis)
            entry.setdefault("source", "visual")
            issues.append(entry)

    # ---- Managed layer markers -----------------------------------------
    has_managed_items = bool(overlays) or bool(state.get("transitions")) or any(
        c.get("animation") for c in cues
    ) or (state["captions"].get("enabled", True) and bool(cues))
    entry = project.get("entry")
    if root is not None and entry:
        entry_path = Path(root) / entry
        if project.get("engine") == "hyperframes" and entry_path.is_file():
            html = entry_path.read_text(encoding="utf-8", errors="replace")
            begins = html.count("<!-- cutline:begin layer -->")
            ends = html.count("<!-- cutline:end layer -->")
            if begins != ends or begins > 1:
                add(
                    "marker_corrupt", "error",
                    f"Managed layer markers in {entry} are unbalanced (begin={begins}, end={ends}).",
                    "Restore the file from git or re-run `cutline apply` after removing stray marker lines.",
                    refs=[{"file": entry, "selector": "#cutline-layer"}],
                )
            elif has_managed_items and begins == 0:
                add(
                    "layer_not_applied", "warning",
                    f"Captions/overlays exist in state but {entry} has no managed layer block.",
                    "Run `cutline apply` to inject the managed layer.",
                    refs=[{"file": entry, "selector": "#cutline-layer"}],
                )
        elif project.get("engine") == "remotion" and has_managed_items:
            generated = Path(root) / "src" / "cutline" / "ManagedLayer.jsx"
            if not generated.is_file():
                add(
                    "layer_not_applied", "warning",
                    "Captions/overlays exist in state but src/cutline/ManagedLayer.jsx is missing.",
                    "Run `cutline apply` to regenerate the Remotion managed layer.",
                    refs=[{"file": "src/cutline/ManagedLayer.jsx"}],
                )

    engine_meta = {"requested": bool(engine_check), "ran": False}
    if engine_check:
        from .engine_tools import hyperframes_check
        if project.get("engine") == "hyperframes" and root is not None:
            hf_issues, meta = hyperframes_check(project, state, root, lenient=not strict)
            engine_meta = {"requested": True, **meta}
            issues.extend(hf_issues)
        else:
            engine_meta = {
                "requested": True, "ran": False,
                "detail": "Engine check is implemented for HyperFrames projects; skipped for this engine.",
            }

    issues.sort(key=lambda i: (SEVERITY_ORDER.get(i["severity"], 9), i.get("time_ms") is None, i.get("time_ms", 0), i["code"]))
    summary = {
        "error": sum(1 for i in issues if i["severity"] == "error"),
        "warning": sum(1 for i in issues if i["severity"] == "warning"),
        "info": sum(1 for i in issues if i["severity"] == "info"),
    }
    passed = summary["error"] == 0 and (not strict or summary["warning"] == 0)
    result = {
        "ok": passed,
        "strict": bool(strict),
        "checked_at": now_iso(),
        "revision": state.get("revision"),
        "summary": {**summary, "total": len(issues)},
        "engine_check": engine_meta,
        "issues": issues,
    }
    if visual_report is not None:
        result["visual"] = {
            "ok": visual_report.get("ok"),
            "mode": visual_report.get("mode"),
            "at_ms": visual_report.get("at_ms"),
            "frames_captured": visual_report.get("frames_captured"),
            "cuts": len(visual_report.get("cuts") or []),
            "summary": visual_report.get("summary"),
            "generated_at": visual_report.get("generated_at"),
            "revision": visual_report.get("revision"),
        }
    return result
