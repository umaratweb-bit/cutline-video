"""Project/state schema defaults and validation."""

import copy
import datetime
import os
import re

from .errors import StateError
from .geometry import (
    canvas, caption_style_defaults, overlay_style_defaults, safe_area_defaults,
)

SCHEMA_VERSION = 1
ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")


def now_iso():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def default_project(engine, entry, width, height, fps, duration_ms, audio=None, name=None, root=None):
    safe = safe_area_defaults(width, height)
    return {
        "version": SCHEMA_VERSION,
        "name": name or (os.path.basename(str(root)) if root else "untitled"),
        "engine": engine,
        "entry": entry,
        "canvas": {
            "width": int(width),
            "height": int(height),
            "fps": int(fps),
            "duration_ms": int(duration_ms),
        },
        "audio": audio,
        "script": None,
        "safe_area": safe,
    }


def default_state(project):
    width = project["canvas"]["width"]
    height = project["canvas"]["height"]
    return {
        "version": SCHEMA_VERSION,
        "revision": 0,
        "updated_at": None,
        "captions": {
            "enabled": True,
            "max_chars": 46,
            "style": caption_style_defaults(width, height),
            "cues": [],
        },
        "overlays": [],
        "overlay_styles": overlay_style_defaults(width, height),
        "transitions": [],
        "sync": {"anchors": []},
        "managed": {"files": {}},
    }


def default_annotations():
    return {"version": SCHEMA_VERSION, "annotations": [], "next_number": 1}


def validate_project(project):
    if not isinstance(project, dict):
        raise StateError("project.json must contain an object")
    if project.get("engine") not in ("hyperframes", "remotion"):
        raise StateError("project.engine must be 'hyperframes' or 'remotion'")
    entry = project.get("entry")
    if not isinstance(entry, str) or not entry or entry.startswith("/") or ".." in entry.split("/"):
        raise StateError("project.entry must be a relative path inside the piece folder")
    canvas(project)
    if not isinstance(project.get("safe_area"), dict):
        raise StateError("project.safe_area must be an object")
    style_keys = ("width", "height", "fps", "duration_ms")
    if not all(isinstance(project["canvas"].get(k), int) for k in style_keys):
        raise StateError("project.canvas values must be integers")
    return project


def _check_common_item(item, label, duration_ms):
    if not isinstance(item, dict):
        raise StateError(f"{label} must be an object")
    ident = item.get("id")
    if not isinstance(ident, str) or not ID_RE.match(ident):
        raise StateError(f"{label} id must match {ID_RE.pattern}: {ident!r}")
    for key in ("start_ms", "end_ms"):
        if not isinstance(item.get(key), int) or isinstance(item.get(key), bool):
            raise StateError(f"{label} {ident}: {key} must be an integer (milliseconds)")
    if item["start_ms"] < 0:
        raise StateError(f"{label} {ident}: start_ms cannot be negative")
    if item["end_ms"] <= item["start_ms"]:
        raise StateError(f"{label} {ident}: end_ms must be greater than start_ms")
    if item["end_ms"] > duration_ms:
        raise StateError(
            f"{label} {ident}: ends at {item['end_ms']} ms, beyond composition duration {duration_ms} ms"
        )


ANIMATION_PRESETS = ("fade", "fade-up", "pop", "slide-left", "none")
TRANSITION_KINDS = ("fade", "dip", "slide")


def _check_animation(item, label):
    anim = item.get("animation")
    if anim is None:
        return
    if not isinstance(anim, dict):
        raise StateError(f"{label} {item.get('id')}: animation must be an object")
    unknown = set(anim) - {"preset", "in_ms", "out_ms"}
    if unknown:
        raise StateError(f"{label} {item.get('id')}: unknown animation keys {sorted(unknown)}")
    preset = anim.get("preset", "fade")
    if preset not in ANIMATION_PRESETS:
        raise StateError(f"{label} {item.get('id')}: animation preset must be one of {', '.join(ANIMATION_PRESETS)}")
    in_ms = anim.get("in_ms", 0)
    out_ms = anim.get("out_ms", 0)
    for key, value in (("in_ms", in_ms), ("out_ms", out_ms)):
        if not isinstance(value, int) or isinstance(value, bool) or value < 0:
            raise StateError(f"{label} {item.get('id')}: animation {key} must be a non-negative integer (ms)")
    if in_ms > 3000 or out_ms > 3000:
        raise StateError(f"{label} {item.get('id')}: animation timing above 3000 ms is not supported")
    if in_ms + out_ms > item["end_ms"] - item["start_ms"]:
        raise StateError(f"{label} {item.get('id')}: animation in_ms + out_ms exceeds item duration")


def validate_state(project, state, *, check_overlaps=True):
    if not isinstance(state, dict):
        raise StateError("state.json must contain an object")
    if state.get("version") != SCHEMA_VERSION:
        raise StateError(f"Unsupported state version {state.get('version')!r}")
    duration_ms = project["canvas"]["duration_ms"]
    seen_ids = set()

    captions = state.get("captions")
    if not isinstance(captions, dict) or not isinstance(captions.get("cues"), list):
        raise StateError("state.captions.cues must be a list")
    if not isinstance(captions.get("style"), dict):
        raise StateError("state.captions.style must be an object")
    cues = captions["cues"]
    for cue in cues:
        _check_common_item(cue, "caption", duration_ms)
        if cue["id"] in seen_ids:
            raise StateError(f"Duplicate id {cue['id']!r}")
        seen_ids.add(cue["id"])
        if not isinstance(cue.get("text"), str) or not cue["text"].strip():
            raise StateError(f"caption {cue['id']}: text must be non-empty")
        _check_animation(cue, "caption")
    if check_overlaps:
        ordered = sorted(cues, key=lambda c: (c["start_ms"], c["end_ms"]))
        for prev, cur in zip(ordered, ordered[1:]):
            if cur["start_ms"] < prev["end_ms"]:
                raise StateError(
                    f"Captions {prev['id']} and {cur['id']} overlap "
                    f"({prev['start_ms']}-{prev['end_ms']} ms vs {cur['start_ms']}-{cur['end_ms']} ms). "
                    "Adjust timing so captions never stack."
                )

    overlays = state.get("overlays")
    if not isinstance(overlays, list):
        raise StateError("state.overlays must be a list")
    styles = state.get("overlay_styles")
    if not isinstance(styles, dict):
        raise StateError("state.overlay_styles must be an object")
    for overlay in overlays:
        _check_common_item(overlay, "overlay", duration_ms)
        if overlay["id"] in seen_ids:
            raise StateError(f"Duplicate id {overlay['id']!r}")
        seen_ids.add(overlay["id"])
        if not isinstance(overlay.get("text"), str) or not overlay["text"].strip():
            raise StateError(f"overlay {overlay['id']}: text must be non-empty")
        box = overlay.get("box")
        if not isinstance(box, dict) or not all(isinstance(box.get(k), int) for k in ("x", "y", "w", "h")):
            raise StateError(f"overlay {overlay['id']}: box must have integer x,y,w,h")
        if box["w"] <= 0 or box["h"] <= 0:
            raise StateError(f"overlay {overlay['id']}: box must have positive width and height")
        if overlay.get("style") not in styles:
            raise StateError(
                f"overlay {overlay['id']}: style {overlay.get('style')!r} is not defined in overlay_styles"
            )
        _check_animation(overlay, "overlay")

    transitions = state.setdefault("transitions", [])
    if not isinstance(transitions, list):
        raise StateError("state.transitions must be a list")
    seen_tr = set()
    normalized = []
    for tr in transitions:
        if not isinstance(tr, dict):
            raise StateError("Every transition must be an object")
        ident = tr.get("id")
        if not isinstance(ident, str) or not ID_RE.match(ident):
            raise StateError(f"transition id is invalid: {ident!r}")
        if ident in seen_tr:
            raise StateError(f"Duplicate transition id {ident!r}")
        seen_tr.add(ident)
        if tr.get("kind") not in ("fade", "dip", "slide"):
            raise StateError(f"transition {ident}: kind must be fade, dip or slide")
        for key in ("scene", "from_scene"):
            value = tr.get(key)
            if value is not None and (not isinstance(value, str) or not value.strip()):
                raise StateError(f"transition {ident}: {key} must be a scene id string")
        if not isinstance(tr.get("at_ms"), int) or isinstance(tr.get("at_ms"), bool) or tr["at_ms"] < 0:
            raise StateError(f"transition {ident}: at_ms must be a non-negative integer")
        if not isinstance(tr.get("duration_ms"), int) or isinstance(tr.get("duration_ms"), bool) or tr["duration_ms"] <= 0:
            raise StateError(f"transition {ident}: duration_ms must be a positive integer")
        if tr["at_ms"] + tr["duration_ms"] > duration_ms:
            raise StateError(f"transition {ident}: ends beyond composition duration {duration_ms} ms")
        normalized.append(tr)
    if check_overlaps:
        ordered = sorted(normalized, key=lambda t: (t["at_ms"], t["id"]))
        for prev, cur in zip(ordered, ordered[1:]):
            if cur["at_ms"] < prev["at_ms"] + prev["duration_ms"]:
                raise StateError(
                    f"Transitions {prev['id']} and {cur['id']} overlap in time "
                    f"({prev['at_ms']}-{prev['at_ms'] + prev['duration_ms']} ms vs "
                    f"{cur['at_ms']}-{cur['at_ms'] + cur['duration_ms']} ms)."
                )

    sync = state.get("sync")
    if not isinstance(sync, dict) or not isinstance(sync.get("anchors"), list):
        raise StateError("state.sync.anchors must be a list")
    return state


def validate_annotations(data):
    if not isinstance(data, dict) or not isinstance(data.get("annotations"), list):
        raise StateError("annotations.json must contain an annotations list")
    seen = set()
    for ann in data["annotations"]:
        if not isinstance(ann, dict) or not isinstance(ann.get("id"), str):
            raise StateError("Every annotation needs a string id")
        if ann["id"] in seen:
            raise StateError(f"Duplicate annotation id {ann['id']!r}")
        seen.add(ann["id"])
    return data


def clone(value):
    return copy.deepcopy(value)
