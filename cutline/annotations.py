"""Annotation validation, context capture, persistence, and export."""

import copy
import math

from .errors import InputError, NotFoundError
from .geometry import canvas
from .inspect import inspect_at
from .model import now_iso
from .store import commit
from .timecode import fmt_time, ms_to_frame
from .transcript import load_transcript


def _num(value, label, lo, hi):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise InputError(f"{label} must be a number")
    if not math.isfinite(float(value)):
        raise InputError(f"{label} must be finite")
    clamped = max(lo, min(hi, float(value)))
    return round(clamped, 1)


def _normalize_shape(shape, width, height):
    if not isinstance(shape, dict):
        raise InputError("shape must be an object")
    kind = shape.get("kind")
    if kind == "rect":
        if all(k in shape for k in ("x", "y", "w", "h")):
            x1, y1 = _num(shape["x"], "x", 0, width), _num(shape["y"], "y", 0, height)
            x2 = _num(float(shape["x"]) + float(shape["w"]), "x+w", 0, width)
            y2 = _num(float(shape["y"]) + float(shape["h"]), "y+h", 0, height)
        elif "points" in shape:
            pts = shape.get("points") or []
            if len(pts) < 2:
                raise InputError("rect points must contain two corners")
            xs = [float(p[0]) for p in pts]
            ys = [float(p[1]) for p in pts]
            x1, x2 = max(0, min(width, min(xs))), max(0, min(width, max(xs)))
            y1, y2 = max(0, min(height, min(ys))), max(0, min(height, max(ys)))
        else:
            raise InputError("rect shape needs x,y,w,h")
        x, y = min(x1, x2), min(y1, y2)
        w, h = abs(x2 - x1), abs(y2 - y1)
        if w < 2 or h < 2:
            raise InputError("Annotation rectangle is too small (needs at least 2x2 composition pixels)")
        return {
            "kind": "rect",
            "x": round(x, 1), "y": round(y, 1), "w": round(w, 1), "h": round(h, 1),
        }
    if kind == "ellipse":
        if all(k in shape for k in ("cx", "cy", "rx", "ry")):
            cx = _num(shape["cx"], "cx", 0, width)
            cy = _num(shape["cy"], "cy", 0, height)
            rx = _num(shape["rx"], "rx", 0, width)
            ry = _num(shape["ry"], "ry", 0, height)
        elif all(k in shape for k in ("x", "y", "w", "h")):
            x1 = _num(shape["x"], "x", 0, width)
            y1 = _num(shape["y"], "y", 0, height)
            x2 = _num(float(shape["x"]) + float(shape["w"]), "x+w", 0, width)
            y2 = _num(float(shape["y"]) + float(shape["h"]), "y+h", 0, height)
            cx, cy = (x1 + x2) / 2, (y1 + y2) / 2
            rx, ry = abs(x2 - x1) / 2, abs(y2 - y1) / 2
        elif "points" in shape:
            pts = shape.get("points") or []
            if len(pts) < 2:
                raise InputError("ellipse points must contain two corners")
            xs = [_num(p[0], "point x", 0, width) for p in pts]
            ys = [_num(p[1], "point y", 0, height) for p in pts]
            cx, cy = (min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2
            rx, ry = (max(xs) - min(xs)) / 2, (max(ys) - min(ys)) / 2
        else:
            raise InputError("ellipse shape needs x,y,w,h or cx,cy,rx,ry")
        rx = min(rx, min(cx, width - cx))
        ry = min(ry, min(cy, height - cy))
        if rx < 1 or ry < 1:
            raise InputError("ellipse is too small")
        return {
            "kind": "ellipse",
            "cx": round(cx, 1), "cy": round(cy, 1),
            "rx": round(rx, 1), "ry": round(ry, 1),
        }
    if kind == "freehand":
        raw = shape.get("points")
        if not isinstance(raw, list) or len(raw) < 2:
            raise InputError("freehand shape needs at least two points")
        pts = [[_num(p[0], "point x", 0, width), _num(p[1], "point y", 0, height)] for p in raw[:500]]
        return {"kind": "freehand", "points": pts}
    if kind == "arrow":
        start = shape.get("from") or shape.get("start")
        end = shape.get("to") or shape.get("end")
        if not start or not end:
            raise InputError("arrow shape needs from:[x,y] and to:[x,y]")
        a = [_num(start[0], "from x", 0, width), _num(start[1], "from y", 0, height)]
        b = [_num(end[0], "to x", 0, width), _num(end[1], "to y", 0, height)]
        if abs(a[0] - b[0]) < 2 and abs(a[1] - b[1]) < 2:
            raise InputError("Arrow is too short")
        return {"kind": "arrow", "from": a, "to": b}
    raise InputError("shape.kind must be rect, ellipse, freehand, or arrow")


def _shape_point(shape):
    if shape["kind"] == "rect":
        return (shape["x"] + shape["w"] / 2, shape["y"] + shape["h"] / 2)
    if shape["kind"] == "ellipse":
        return (shape["cx"], shape["cy"])
    if shape["kind"] == "freehand":
        pts = shape["points"]
        return (sum(p[0] for p in pts) / len(pts), sum(p[1] for p in pts) / len(pts))
    return ((shape["from"][0] + shape["to"][0]) / 2, (shape["from"][1] + shape["to"][1]) / 2)


def _compact_context(project, state, transcript, index, at_ms, shape, beats=None):
    width, height, fps, _ = canvas(project)
    px, py = _shape_point(shape)
    info = inspect_at(project, state, transcript, index, at_ms, point=(px, py), beats=beats)
    active = info["active"]
    return {
        "at_ms": info["at_ms"],
        "ms": info["at_ms"],
        "tenths": round(info["at_ms"] / 100, 1),
        "frame": info["frame"],
        "sentence": (info.get("sentence") or {}).get("text"),
        "words": [w["text"] for w in active["words"]],
        "captions": [{"id": c["id"], "text": c["text"]} for c in active["captions"]],
        "overlays": [{"id": o["id"], "text": o["text"]} for o in active["overlays"]],
        "scenes": [{"id": s.get("id"), "label": s.get("label")} for s in active["scenes"]],
        "refs": info["refs"][:8],
        "point_hits": info["point"]["hits"] if info["point"] else [],
    }


def create_annotation(project, payload):
    if not isinstance(payload, dict):
        raise InputError("Annotation payload must be an object")
    project_data = project.load_project()
    width, height, fps, duration_ms = canvas(project_data)
    raw_time = payload.get("time_ms")
    if isinstance(raw_time, bool) or not isinstance(raw_time, (int, float)):
        raise InputError("time_ms is required as a number of milliseconds")
    raw_time = int(round(float(raw_time)))
    raw_time = max(0, min(duration_ms, raw_time))
    # Exact millisecond precision: never round annotations to 0.1 s.
    time_ms = raw_time
    shape = _normalize_shape(payload.get("shape"), width, height)
    note = payload.get("note", "")
    if note is None:
        note = ""
    if not isinstance(note, str):
        raise InputError("note must be a string")
    note = note.strip()
    if len(note) > 2000:
        raise InputError("note is too long (2000 characters max)")

    state = project.load_state()
    transcript = load_transcript(project)
    index = project.load_index()
    try:
        from .beats import load_beats
        beats_data = load_beats(project)
    except Exception:
        beats_data = None
    context = _compact_context(project_data, state, transcript, index, time_ms, shape, beats=beats_data)

    holder = {}

    def mutate(annotations):
        n = int(annotations.get("next_number", 1))
        ident = f"n-{n:03d}"
        while any(a["id"] == ident for a in annotations["annotations"]):
            n += 1
            ident = f"n-{n:03d}"
        ann = {
            "id": ident,
            "created_at": now_iso(),
            "status": "open",
            "resolved_at": None,
            "time_ms": time_ms,
            "requested_time_ms": raw_time,
            "time_exact_ms": time_ms,
            "frame": ms_to_frame(time_ms, fps),
            "shape": shape,
            "canvas": {"width": width, "height": height, "fps": fps},
            "note": note,
            "context": context,
        }
        annotations["annotations"].append(ann)
        annotations["next_number"] = n + 1
        holder["id"] = ident
        return annotations

    result = commit(project, "note add", annotations_mutator=mutate)
    ann_id = holder.get("id")
    saved = next(
        (a for a in result.get("annotations", {}).get("annotations", []) if a.get("id") == ann_id),
        None,
    )
    return {"annotation": saved, "revision": result.get("revision")}


def get_annotations(project):
    return project.load_annotations()


def update_annotation(project, annotation_id, *, status=None, note=None):
    if status is not None and status not in ("open", "resolved"):
        raise InputError("status must be 'open' or 'resolved'")
    if note is not None and not isinstance(note, str):
        raise InputError("note must be a string")
    if status is None and note is None:
        raise InputError("Nothing to update: pass status and/or note")

    def mutate(annotations):
        target = next((a for a in annotations["annotations"] if a["id"] == annotation_id), None)
        if target is None:
            raise NotFoundError(f"Annotation not found: {annotation_id}", code="annotation_not_found")
        if status is not None:
            if status == "resolved":
                if target.get("status") != "resolved" or not target.get("resolved_at"):
                    target["resolved_at"] = now_iso()
            else:
                target["resolved_at"] = None
            target["status"] = status
        if note is not None:
            target["note"] = note.strip()[:2000]
        return annotations

    result = commit(project, f"note update {annotation_id}", annotations_mutator=mutate)
    target = next(a for a in result["annotations"]["annotations"] if a["id"] == annotation_id)
    return {"annotation": target, "revision": result.get("revision")}


def delete_annotation(project, annotation_id):
    removed = {}

    def mutate(annotations):
        target = next((a for a in annotations["annotations"] if a["id"] == annotation_id), None)
        if target is None:
            raise NotFoundError(f"Annotation not found: {annotation_id}", code="annotation_not_found")
        annotations["annotations"] = [a for a in annotations["annotations"] if a["id"] != annotation_id]
        removed["annotation"] = target
        return annotations

    result = commit(project, f"note remove {annotation_id}", annotations_mutator=mutate)
    return {"removed": removed["annotation"], "revision": result.get("revision")}


def _shape_line(shape):
    if shape["kind"] == "rect":
        return f"rect x={shape['x']:g} y={shape['y']:g} w={shape['w']:g} h={shape['h']:g}"
    if shape["kind"] == "ellipse":
        return f"ellipse cx={shape['cx']:g} cy={shape['cy']:g} rx={shape['rx']:g} ry={shape['ry']:g}"
    if shape["kind"] == "arrow":
        return f"arrow ({shape['from'][0]:g},{shape['from'][1]:g}) -> ({shape['to'][0]:g},{shape['to'][1]:g})"
    pts = shape.get("points") or []
    return f"freehand {len(pts)} points, start ({pts[0][0]:g},{pts[0][1]:g})"


def export_markdown(project, annotations_data):
    project_data = project.load_project()
    anns = sorted(annotations_data.get("annotations", []), key=lambda a: (a["time_ms"], a["id"]))
    open_count = sum(1 for a in anns if a.get("status") != "resolved")
    lines = [
        f"# Review notes — {project_data.get('name') or project.root.name}",
        "",
        f"_{len(anns)} note(s), {open_count} open. Times are exact milliseconds (1/1000 s); coordinates are composition pixels "
        f"({project_data['canvas']['width']}x{project_data['canvas']['height']} @ {project_data['canvas']['fps']} fps)._",
        "",
    ]
    if not anns:
        lines += ["No annotations yet.", ""]
    for ann in anns:
        ctx = ann.get("context") or {}
        lines.append(
            f"## {fmt_time(ann['time_ms'], digits=3)} · {ann['time_ms']} ms ({ann['time_ms'] / 1000:.3f}s) · "
            f"frame {ann.get('frame')} · {ann['id']} [{ann.get('status', 'open')}]"
        )
        lines.append(f"- **Mark:** {_shape_line(ann['shape'])}")
        scene = ", ".join(s.get("label") or s.get("id") or "" for s in ctx.get("scenes") or []) or "—"
        caps = " / ".join(f"\"{c.get('text')}\"" for c in ctx.get("captions") or []) or "—"
        ovs = " / ".join(f"{o.get('id')} \"{o.get('text')}\"" for o in ctx.get("overlays") or []) or "—"
        hits = " / ".join(
            f"{h.get('kind')} {h.get('id')}" for h in ctx.get("point_hits") or []
        ) or "none"
        lines.append(f"- **Scene:** {scene}")
        lines.append(f"- **Caption:** {caps}")
        lines.append(f"- **Overlay:** {ovs}")
        lines.append(f"- **Point hits:** {hits}")
        if ctx.get("refs"):
            refs = "; ".join(
                f"{r.get('file')}:{r.get('line')} ({r.get('selector') or r.get('label') or ''})"
                for r in ctx["refs"][:4]
            )
            lines.append(f"- **Code:** {refs}")
        lines.append(f"- **Note:** {ann.get('note') or '(no prose note)'}")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"
