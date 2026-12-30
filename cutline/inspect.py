"""Point-in-time inspection (`at`) and lookup (`find`)."""

import re

from .errors import InputError
from .geometry import canvas, caption_layout, point_in_box
from .timecode import fmt_time, ms_to_frame, seconds_str
from .beats import nearest_beat
from .transcript import (
    active_words, find_phrase_occurrences, nearest_words, normalize_tokens, sentence_at,
)


def _event_active(event, at_ms):
    start = event.get("start_ms")
    if start is None:
        return False
    duration = event.get("duration_ms")
    if duration is None:
        return False
    return start <= at_ms < start + max(duration, 1)


def inspect_at(project, state, transcript, index, at_ms, point=None, beats=None, visual=None):
    width, height, fps, duration_ms = canvas(project)
    at_ms = max(0, min(int(at_ms), duration_ms))
    words = (transcript or {}).get("words") or []
    active_w = active_words(words, at_ms)
    prev_w, next_w = nearest_words(words, at_ms)
    sentence = sentence_at(words, at_ms) if words else None
    if sentence is not None:
        sentence = {**sentence, "active": sentence["start_ms"] <= at_ms < sentence["end_ms"]}
    beat = nearest_beat((beats or {}).get("beats") or [], at_ms) if beats else None

    captions = []
    for cue in sorted(state["captions"].get("cues", []), key=lambda c: c["start_ms"]):
        if cue["start_ms"] <= at_ms < cue["end_ms"]:
            layout = caption_layout(project, state, cue)
            captions.append({
                "id": cue["id"],
                "text": cue.get("text", ""),
                "start_ms": cue["start_ms"],
                "end_ms": cue["end_ms"],
                "box": layout["box"],
                "lines": layout["lines"],
            })

    overlays = []
    for ov in state.get("overlays", []):
        if ov["start_ms"] <= at_ms < ov["end_ms"]:
            overlays.append({
                "id": ov["id"],
                "text": ov.get("text", ""),
                "style": ov.get("style"),
                "start_ms": ov["start_ms"],
                "end_ms": ov["end_ms"],
                "box": ov["box"],
                "drive": ov.get("drive"),
            })

    scenes = [
        s for s in (index or {}).get("scenes", [])
        if s.get("start_ms", 0) <= at_ms < s.get("end_ms", 0)
    ]
    events = []
    refs = []
    entry = project.get("entry")
    for scene in scenes:
        refs.append({
            "kind": "scene", "label": scene.get("label") or scene.get("id"),
            "file": entry, "line": scene.get("line"), "selector": scene.get("selector"),
        })
    for event in (index or {}).get("events", []):
        is_active = _event_active(event, at_ms)
        if is_active:
            item = {
                "selector": event.get("selector"),
                "method": event.get("method"),
                "start_ms": event.get("start_ms"),
                "duration_ms": event.get("duration_ms"),
                "line": event.get("line"),
                "file": event.get("file") or entry,
                "raw_position": event.get("raw_position"),
            }
            events.append(item)
            if len(refs) < 24:
                refs.append({
                    "kind": "event", "label": f".{item['method']}({item['selector']})",
                    "file": item["file"], "line": item["line"], "selector": item["selector"],
                })
    # Point resolution against managed layer boxes and the title-safe box.
    point_out = None
    if point is not None:
        try:
            px, py = float(point[0]), float(point[1])
        except (TypeError, ValueError, IndexError) as exc:
            raise InputError("--point must be x,y in composition pixels") from exc
        if not (0 <= px <= width and 0 <= py <= height):
            raise InputError(f"Point {px:g},{py:g} is outside the {width}x{height} canvas")
        hits = []
        for ov in reversed(overlays):
            if point_in_box(px, py, ov["box"]):
                hits.append({"kind": "overlay", "id": ov["id"], "label": ov["text"], "box": ov["box"]})
        for cap in captions:
            if point_in_box(px, py, cap["box"]):
                hits.append({"kind": "caption", "id": cap["id"], "label": cap["text"], "box": cap["box"]})
        point_out = {"x": round(px, 1), "y": round(py, 1), "hits": hits}

    active_transitions = []
    for tr in state.get("transitions") or []:
        start, end = int(tr["at_ms"]), int(tr["at_ms"] + tr["duration_ms"])
        if start <= at_ms < end:
            active_transitions.append({
                **tr,
                "progress": round((at_ms - start) / float(tr["duration_ms"]), 4),
                "end_ms": end,
            })
    frame_ms = 1000.0 / fps
    visual_hits = []
    if visual:
        for iss in visual.get("issues") or []:
            t = iss.get("time_ms")
            if t is None:
                continue
            end_t = iss.get("end_ms") or (t + frame_ms)
            if t - 2 * frame_ms <= at_ms <= end_t + 2 * frame_ms:
                visual_hits.append({
                    "id": iss.get("id"), "code": iss.get("code"), "severity": iss.get("severity"),
                    "message": iss.get("message"),
                })
    return {
        "at_ms": at_ms,
        "seconds": round(at_ms / 1000, 3),
        "seconds_str": seconds_str(at_ms),
        "display": fmt_time(at_ms, digits=1),
        "frame": ms_to_frame(at_ms, fps),
        "duration_ms": duration_ms,
        "fps": fps,
        "canvas": {"width": width, "height": height},
        "active": {
            "words": active_w,
            "captions": captions,
            "overlays": overlays,
            "scenes": scenes,
        },
        "prev_word": prev_w,
        "next_word": next_w,
        "sentence": sentence,
        "nearest_beat": beat,
        "active_transitions": active_transitions,
        "visual_issues": visual_hits,
        "events": events,
        "refs": refs,
        "point": point_out,
    }


def _code_matches(query, index):
    entry = (index or {}).get("entry")
    raw = query.strip()
    needle = raw.lstrip("#.")
    matches = []
    if not needle:
        return matches
    for scene in (index or {}).get("scenes", []):
        hay = " ".join(str(x or "") for x in (scene.get("id"), scene.get("label"), scene.get("selector")))
        if needle.lower() in hay.lower():
            matches.append({
                "kind": "scene", "label": scene.get("label") or scene.get("id"),
                "time_ms": scene.get("start_ms"), "end_ms": scene.get("end_ms"),
                "file": entry, "line": scene.get("line"), "selector": scene.get("selector"),
            })
    for el in (index or {}).get("elements", []):
        hay = " ".join(str(x or "") for x in ([el.get("id")] + list(el.get("classes") or []) + [el.get("selector")]))
        if needle.lower() in hay.lower():
            matches.append({
                "kind": "element", "label": el.get("selector"),
                "time_ms": None, "end_ms": None,
                "file": entry, "line": el.get("line"), "selector": el.get("selector"),
            })
    for event in (index or {}).get("events", []):
        hay = f"{event.get('selector', '')} {event.get('code', '')} {event.get('method', '')}"
        if needle.lower() in hay.lower():
            matches.append({
                "kind": "event",
                "label": f".{event.get('method')}({event.get('selector')})",
                "time_ms": event.get("start_ms"), "end_ms": (event.get("start_ms") + event.get("duration_ms")) if event.get("start_ms") is not None and event.get("duration_ms") is not None else None,
                "file": event.get("file") or entry, "line": event.get("line"),
                "selector": event.get("selector"),
            })
    # Deduplicate element matches that duplicate scene selectors.
    seen = set()
    unique = []
    for m in matches:
        key = (m["kind"], m["label"], m["line"], m.get("time_ms"))
        if key in seen:
            continue
        seen.add(key)
        unique.append(m)
    unique.sort(key=lambda m: (m["time_ms"] is None, m.get("time_ms") or 0, m["kind"], m["line"] or 0))
    return unique


def find(project, transcript, index, query):
    if not isinstance(query, str) or not query.strip():
        raise InputError("Find query cannot be empty")
    query = query.strip()
    words = (transcript or {}).get("words") or []
    phrase_matches = []
    if normalize_tokens(query):
        for hit in find_phrase_occurrences(words, query):
            phrase_matches.append({
                "start_ms": hit["start_ms"],
                "end_ms": hit["end_ms"],
                "text": hit["matched_text"],
                "display": fmt_time(hit["start_ms"]),
                "phrase": hit["phrase"],
            })
    code_matches = _code_matches(query, index)
    if phrase_matches and code_matches:
        kind = "mixed"
    elif phrase_matches:
        kind = "phrase"
    elif code_matches:
        kind = "code"
    else:
        kind = "none"
    return {
        "query": query,
        "type": kind,
        "phrase_matches": phrase_matches[:50],
        "code_matches": code_matches[:50],
    }
