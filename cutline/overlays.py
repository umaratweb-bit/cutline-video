"""Pure overlay placement, word anchoring, collision, and update helpers."""

import copy
import re

from .errors import ConflictError, InputError, NotFoundError
from .geometry import (
    SLOTS, box_intersection, canvas, caption_layout, overlay_size,
    overlay_style_for, parse_box, slot_box,
)
from .transcript import resolve_phrase


def next_overlay_id(overlays):
    highest = 0
    for overlay in overlays:
        m = re.match(r"^ov-(\d+)$", str(overlay.get("id", "")))
        if m:
            highest = max(highest, int(m.group(1)))
    candidate = f"ov-{highest + 1}"
    existing = {o["id"] for o in overlays}
    while candidate in existing:
        highest += 1
        candidate = f"ov-{highest + 1}"
    return candidate


def _time_overlap(a_start, a_end, b_start, b_end):
    start = max(a_start, b_start)
    end = min(a_end, b_end)
    return (start, end) if end > start else None


def collisions_for(project, state, box, start_ms, end_ms, *, ignore_ids=()):
    """Return caption/overlay collisions for a candidate box over a time window."""
    ignore = set(ignore_ids)
    hits = []
    for cue in state["captions"].get("cues", []):
        if cue["id"] in ignore:
            continue
        window = _time_overlap(start_ms, end_ms, cue["start_ms"], cue["end_ms"])
        if not window:
            continue
        cbox = caption_layout(project, state, cue)["box"]
        inter = box_intersection(box, cbox)
        if inter:
            hits.append({
                "kind": "caption",
                "id": cue["id"],
                "label": f"caption {cue['id']}: {cue.get('text', '')[:36]}",
                "box": inter,
                "start_ms": window[0],
                "end_ms": window[1],
                "message": (
                    f"overlaps caption {cue['id']} from {window[0] / 1000:.1f}s to {window[1] / 1000:.1f}s"
                ),
            })
    for other in state.get("overlays", []):
        if other["id"] in ignore:
            continue
        window = _time_overlap(start_ms, end_ms, other["start_ms"], other["end_ms"])
        if not window:
            continue
        inter = box_intersection(box, other["box"])
        if inter:
            hits.append({
                "kind": "overlay",
                "id": other["id"],
                "label": f"overlay {other['id']}: {other.get('text', '')[:36]}",
                "box": inter,
                "start_ms": window[0],
                "end_ms": window[1],
                "message": (
                    f"overlaps overlay {other['id']} from {window[0] / 1000:.1f}s to {window[1] / 1000:.1f}s"
                ),
            })
    hits.sort(key=lambda h: (h["start_ms"], h["kind"], h["id"]))
    return hits


def slot_candidates(project, state, text, style_name="popup"):
    w, h, lines, style = overlay_size(project, state, text, style_name)
    out = []
    for slot in SLOTS:
        box = slot_box(project, slot, w, h)
        out.append({"slot": slot, "box": box, "lines": lines})
    return out


def find_space(project, state, text, style_name, start_ms, end_ms, *, ignore_ids=()):
    candidates = []
    for cand in slot_candidates(project, state, text, style_name):
        hits = collisions_for(project, state, cand["box"], start_ms, end_ms, ignore_ids=ignore_ids)
        candidates.append({
            "slot": cand["slot"],
            "box": cand["box"],
            "available": not hits,
            "collisions": hits,
        })
    return candidates


def _upsert_anchor(state, overlay):
    anchors = state["sync"].setdefault("anchors", [])
    anchors[:] = [a for a in anchors if a.get("target_overlay") != overlay["id"]]
    drive = overlay.get("drive") or {}
    if drive.get("mode") == "word":
        anchors.append({
            "id": f"anc-{overlay['id']}",
            "kind": "overlay_start",
            "target_overlay": overlay["id"],
            "phrase": drive.get("phrase"),
            "occurrence": drive.get("occurrence", 1),
            "word_start_ms": drive["word_start_ms"],
            "word_end_ms": drive.get("word_end_ms"),
            "offset_ms": drive.get("offset_ms", 0),
            "expected_ms": drive["word_start_ms"] + drive.get("offset_ms", 0),
        })


def _validate_overlay_box(project, box, *, allow_outside=False):
    width, height, _, _ = canvas(project)
    if box["x"] < 0 or box["y"] < 0 or box["w"] <= 0 or box["h"] <= 0:
        raise InputError("Overlay box must have x>=0, y>=0 and positive width/height")
    if not allow_outside and (box["x"] + box["w"] > width or box["y"] + box["h"] > height):
        raise InputError(
            f"Overlay box {box['x']},{box['y']},{box['w']},{box['h']} extends outside the "
            f"{width}x{height} canvas. Try `cutline overlay find-space`."
        )


def _resolve_anchor_for_phrase(transcript, phrase, occurrence, offset_ms):
    hit = resolve_phrase(transcript.get("words") or [], phrase, occurrence=occurrence)
    return {
        "mode": "word",
        "phrase": phrase,
        "occurrence": occurrence,
        "offset_ms": int(offset_ms),
        "word_start_ms": hit["start_ms"],
        "word_end_ms": hit["end_ms"],
        "matched_text": hit["matched_text"],
        "first_word_id": hit["first_word_id"],
        "last_word_id": hit["last_word_id"],
    }


def add_overlay(
    state, project, transcript, *,
    text, style="popup", slot=None, box=None,
    from_word=None, occurrence=1, offset_ms=0,
    start_ms=None, end_ms=None, hold_ms=None,
    force=False, overlay_id=None,
):
    text = " ".join(str(text).split())
    if not text:
        raise InputError("Overlay text cannot be empty")
    width, height, _, duration_ms = canvas(project)
    overlay_style_for(state, project, style)
    max_w, max_h, _, _ = overlay_size(project, state, text, style)

    if box is not None:
        parsed = parse_box(box)
        _validate_overlay_box(project, parsed)
        slot_name = None
        final_box = parsed
    else:
        slot_name = slot or "top-right"
        if slot_name not in SLOTS:
            raise InputError(f"Unknown slot {slot_name!r}. Use one of: {', '.join(SLOTS)}")
        final_box = slot_box(project, slot_name, max_w, max_h)

    drive = {"mode": "absolute"}
    if from_word:
        if start_ms is not None or end_ms is not None:
            raise InputError("Use either --from-word or explicit --start/--end, not both")
        occurrence = int(occurrence or 1)
        offset_ms = int(offset_ms or 0)
        drive = _resolve_anchor_for_phrase(transcript, from_word, occurrence, offset_ms)
        final_start = drive["word_start_ms"] + offset_ms
        if hold_ms is None:
            hold_ms = 2500
        final_end = final_start + int(hold_ms)
    else:
        if start_ms is None or end_ms is None:
            missing = "start" if start_ms is None else "end"
            raise InputError(
                f"Overlay timing needs --from-word (with --hold) or both --start and --end (missing {missing})"
            )
        final_start = int(start_ms)
        final_end = int(end_ms)
    if final_start < 0:
        raise InputError("Overlay starts before 0")
    if final_end <= final_start:
        raise InputError("Overlay end must be greater than start")
    if final_end > duration_ms:
        raise InputError(
            f"Overlay ends at {final_end / 1000:.1f}s, past the composition duration "
            f"{duration_ms / 1000:.1f}s. Use a shorter --hold, an earlier word, or --offset."
        )

    ident = overlay_id or next_overlay_id(state["overlays"])
    if any(o["id"] == ident for o in state["overlays"]):
        raise InputError(f"Overlay id already exists: {ident}")
    overlay = {
        "id": ident,
        "text": text,
        "style": style,
        "slot": slot_name,
        "box": final_box,
        "start_ms": final_start,
        "end_ms": final_end,
        "drive": drive,
    }
    hits = collisions_for(project, state, final_box, final_start, final_end)
    if hits and not force:
        first = hits[0]
        raise ConflictError(
            f"Placement for {ident} collides with {first['label']} ({first['message']}). "
            "Choose another slot/box, run `cutline overlay find-space`, or pass --force to keep it.",
            details={"collisions": hits, "proposed_box": final_box},
        )
    state["overlays"].append(overlay)
    _upsert_anchor(state, overlay)
    return overlay


def _get_overlay(state, overlay_id):
    for overlay in state["overlays"]:
        if overlay["id"] == overlay_id:
            return overlay
    raise NotFoundError(f"Overlay not found: {overlay_id}", code="overlay_not_found")


def update_overlay(
    state, project, transcript, overlay_id, *,
    text=None, style=None, slot=None, box=None,
    from_word=None, occurrence=None, offset_ms=None,
    hold_ms=None, start_ms=None, end_ms=None,
    force=False,
):
    overlay = _get_overlay(state, overlay_id)
    width, height, _, duration_ms = canvas(project)
    old = copy.deepcopy(overlay)
    new = copy.deepcopy(overlay)

    if text is not None:
        new["text"] = " ".join(str(text).split())
        if not new["text"]:
            raise InputError("Overlay text cannot be empty")
    if style is not None:
        overlay_style_for(state, project, style)
        new["style"] = style

    drive = copy.deepcopy(new.get("drive") or {"mode": "absolute"})
    if from_word:
        occ = int(occurrence) if occurrence is not None else int(drive.get("occurrence", 1))
        off = int(offset_ms) if offset_ms is not None else 0
        drive = _resolve_anchor_for_phrase(transcript, from_word, occ, off)
        new["drive"] = drive
        new["start_ms"] = drive["word_start_ms"] + off
        new["end_ms"] = new["start_ms"] + (int(hold_ms) if hold_ms is not None else (old["end_ms"] - old["start_ms"]))
    elif drive.get("mode") == "word" and (occurrence is not None or offset_ms is not None):
        occ = int(occurrence) if occurrence is not None else int(drive.get("occurrence", 1))
        off = int(offset_ms) if offset_ms is not None else int(drive.get("offset_ms", 0))
        drive = _resolve_anchor_for_phrase(transcript, drive["phrase"], occ, off)
        new["drive"] = drive
        shift = (drive["word_start_ms"] + off) - old["start_ms"]
        new["start_ms"] = old["start_ms"] + shift
        new["end_ms"] = old["end_ms"] + shift

    if start_ms is not None:
        new["start_ms"] = int(start_ms)
        if new["drive"].get("mode") == "word":
            new["drive"]["offset_ms"] = new["start_ms"] - new["drive"]["word_start_ms"]
    if end_ms is not None:
        new["end_ms"] = int(end_ms)
    elif hold_ms is not None:
        new["end_ms"] = new["start_ms"] + int(hold_ms)
    elif new["start_ms"] != old["start_ms"]:
        new["end_ms"] = new["start_ms"] + (old["end_ms"] - old["start_ms"])
    if new["start_ms"] != old["start_ms"] and end_ms is None and hold_ms is None and new["end_ms"] == old["end_ms"]:
        new["end_ms"] = new["start_ms"] + (old["end_ms"] - old["start_ms"])

    if new["end_ms"] <= new["start_ms"]:
        raise InputError(f"Overlay end ({new['end_ms']} ms) must be greater than start ({new['start_ms']} ms)")
    if new["start_ms"] < 0:
        raise InputError("Overlay start cannot be negative")
    if new["end_ms"] > duration_ms:
        raise InputError(
            f"Overlay ends at {new['end_ms'] / 1000:.1f}s, past composition duration {duration_ms / 1000:.1f}s"
        )

    changed_text_or_style = (text is not None or style is not None)
    if box is not None:
        parsed = parse_box(box)
        _validate_overlay_box(project, parsed)
        if parsed == old["box"] and slot is None:
            pass
        new["box"] = parsed
        new["slot"] = None
    elif slot is not None:
        if slot not in SLOTS:
            raise InputError(f"Unknown slot {slot!r}. Use one of: {', '.join(SLOTS)}")
        w, h, _, _ = overlay_size(project, state, new["text"], new["style"])
        new["box"] = slot_box(project, slot, w, h)
        new["slot"] = slot
    elif changed_text_or_style:
        if new.get("slot"):
            w, h, _, _ = overlay_size(project, state, new["text"], new["style"])
            new["box"] = slot_box(project, new["slot"], w, h)
        else:
            w, h, _, _ = overlay_size(project, state, new["text"], new["style"])
            x, y = old["box"]["x"], old["box"]["y"]
            x = max(0, min(x, width - w))
            y = max(0, min(y, height - h))
            new["box"] = {"x": x, "y": y, "w": w, "h": h}

    hits = collisions_for(project, state, new["box"], new["start_ms"], new["end_ms"], ignore_ids={overlay_id})
    if hits and not force:
        first = hits[0]
        raise ConflictError(
            f"Overlay {overlay_id} would collide with {first['label']} ({first['message']}). "
            "Move it, nudge timing, or pass --force to keep the overlap.",
            details={"collisions": hits, "proposed_box": new["box"]},
        )
    overlay.clear()
    overlay.update(new)
    _upsert_anchor(state, overlay)
    return overlay


def remove_overlay(state, overlay_id):
    overlay = _get_overlay(state, overlay_id)
    state["overlays"].remove(overlay)
    anchors = state["sync"].setdefault("anchors", [])
    anchors[:] = [a for a in anchors if a.get("target_overlay") != overlay_id]
    return overlay


def check_overlay_sync(project, state, transcript):
    """Return anchor checks for overlays (used by sync check and check)."""
    results = []
    words = transcript.get("words") or []
    overlays_by_id = {o["id"]: o for o in state.get("overlays", [])}
    anchored = set()
    for anchor in state.get("sync", {}).get("anchors", []):
        if anchor.get("kind") != "overlay_start":
            continue
        target = anchor.get("target_overlay")
        anchored.add(target)
        expected = anchor.get("word_start_ms", 0) + anchor.get("offset_ms", 0)
        overlay = overlays_by_id.get(target)
        if overlay is None:
            results.append({
                "id": anchor.get("id"),
                "target": target,
                "ok": False,
                "code": "missing_overlay",
                "message": f"Sync anchor {anchor.get('id')} points to missing overlay {target}",
                "expected_ms": expected,
                "actual_ms": None,
                "delta_ms": None,
            })
            continue
        # Re-resolve the phrase against the current transcript.
        resolved_start = None
        resolve_error = None
        try:
            hit = resolve_phrase(words, anchor.get("phrase", ""), occurrence=anchor.get("occurrence", 1))
            resolved_start = hit["start_ms"]
        except Exception as exc:
            resolve_error = exc.message if hasattr(exc, "message") else str(exc)
        delta = overlay["start_ms"] - expected
        ok = True
        code = "anchor_ok"
        message = f"{target} starts on '{anchor.get('phrase')}' + {anchor.get('offset_ms', 0)} ms"
        if delta != 0:
            ok = False
            code = "anchor_drift"
            message = (
                f"{target} starts {delta:+d} ms from its word anchor "
                f"'{anchor.get('phrase')}' (expected {expected} ms, actual {overlay['start_ms']} ms)"
            )
        elif resolved_start is not None and resolved_start != anchor.get("word_start_ms"):
            ok = False
            code = "word_moved"
            message = (
                f"{target} anchor '{anchor.get('phrase')}' was at {anchor.get('word_start_ms')} ms, "
                f"but the transcript now has it at {resolved_start} ms"
            )
        elif resolved_start is None:
            ok = False
            code = "phrase_not_found"
            message = f"{target} anchor phrase '{anchor.get('phrase')}' no longer resolves: {resolve_error}"
        results.append({
            "id": anchor.get("id"),
            "target": target,
            "ok": ok,
            "code": code,
            "message": message,
            "expected_ms": expected,
            "actual_ms": overlay["start_ms"],
            "delta_ms": delta,
            "resolved_word_start_ms": resolved_start,
            "word_start_ms": anchor.get("word_start_ms"),
            "phrase": anchor.get("phrase"),
            "offset_ms": anchor.get("offset_ms", 0),
        })
    for overlay in state.get("overlays", []):
        if overlay["id"] in anchored:
            continue
        drive = overlay.get("drive") or {}
        if drive.get("mode") == "word":
            results.append({
                "id": f"anc-{overlay['id']}",
                "target": overlay["id"],
                "ok": False,
                "code": "missing_anchor",
                "message": f"{overlay['id']} is marked word-driven but has no sync anchor",
                "expected_ms": drive.get("word_start_ms", 0) + drive.get("offset_ms", 0),
                "actual_ms": overlay["start_ms"],
                "delta_ms": None,
                "phrase": drive.get("phrase"),
            })
    return results
