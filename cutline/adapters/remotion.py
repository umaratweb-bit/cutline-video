"""Remotion adapter: AST scan via local Node + @babel/parser."""

import json
import os
import shutil
import subprocess
from pathlib import Path

from ..errors import EngineError, InputError, MissingToolError
from ..model import now_iso

SCANNER = Path(__file__).resolve().parent / "remotion_scan.mjs"


def find_node():
    node = shutil.which("node")
    if not node:
        raise MissingToolError("node is required for the Remotion adapter")
    return node


def run_scan(root, entry):
    path = Path(root) / entry
    if not path.is_file():
        raise InputError(f"Remotion entry not found: {path}")
    proc = subprocess.run(
        [find_node(), str(SCANNER), str(path)],
        capture_output=True,
        text=True,
        timeout=30,
        env=os.environ.copy(),
    )
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()
        try:
            parsed = json.loads(detail)
            detail = parsed.get("error", detail)
        except Exception:
            pass
        if proc.returncode == 3:
            raise MissingToolError(f"Remotion scanner dependency missing: {detail}")
        raise EngineError(f"Remotion scan failed: {detail}", code="remotion_scan_failed")
    try:
        data = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        raise EngineError(f"Remotion scanner returned invalid JSON: {exc}") from exc
    if not data.get("ok"):
        raise EngineError(f"Remotion scan failed: {data.get('error')}")
    return data


def scan(root, entry, *, duration_override_ms=None):
    root = Path(root)
    raw = run_scan(root, entry)
    comps = raw.get("compositions") or []
    warnings = []
    if not comps:
        warnings.append("No <Composition> found in the scanned entry file.")
        comp = {"id": "main", "fps": 30, "width": 1920, "height": 1080, "durationInFrames": 0, "line": 1}
    else:
        comp = comps[0]
        if len(comps) > 1:
            warnings.append(
                f"{len(comps)} compositions found; indexing the first ({comp.get('id')}). "
                "Point project.entry at a Root file with one composition for exact timing."
            )
    fps = int(comp.get("fps") or 30)
    width = int(comp.get("width") or 1920)
    height = int(comp.get("height") or 1080)
    dur_frames = comp.get("durationInFrames")
    duration_ms = int(round(float(dur_frames) * 1000 / fps)) if dur_frames else None
    if duration_override_ms is not None:
        duration_ms = int(duration_override_ms)
    if duration_ms is None:
        warnings.append("Composition duration could not be evaluated; pass --duration.")
        duration_ms = 0

    scenes = []
    seqs = raw.get("sequences") or []
    if seqs:
        ordered = sorted(seqs, key=lambda s: (s.get("from") or 0, s.get("line") or 0))
        for i, seq in enumerate(ordered):
            start_frames = int(seq.get("from") or 0)
            start_ms = int(round(start_frames * 1000 / fps))
            if seq.get("durationInFrames") is not None:
                end_ms = start_ms + int(round(float(seq["durationInFrames"]) * 1000 / fps))
            elif i + 1 < len(ordered):
                end_ms = int(round(float(ordered[i + 1].get("from") or 0) * 1000 / fps))
            else:
                end_ms = duration_ms or start_ms + 3000
            if end_ms <= start_ms:
                continue
            ident = seq.get("name") or f"sequence-{i + 1}"
            scenes.append({
                "id": str(ident),
                "label": str(seq.get("name") or f"Sequence {i + 1}"),
                "selector": f"Sequence:{seq.get('line')}",
                "start_ms": start_ms,
                "end_ms": end_ms,
                "line": seq.get("line") or 1,
                "from_frames": start_frames,
                "duration_frames": seq.get("durationInFrames"),
            })
    else:
        if duration_ms:
            scenes.append({
                "id": str(comp.get("id") or "main"),
                "label": str(comp.get("id") or "Composition"),
                "selector": f"Composition:{comp.get('id') or 'main'}",
                "start_ms": 0,
                "end_ms": duration_ms,
                "line": comp.get("line") or 1,
            })

    audio = None
    for item in raw.get("audio") or []:
        src = item.get("src")
        if not src:
            continue
        for candidate in (root / "public" / src, root / src):
            if candidate.is_file():
                audio = {"src": candidate.relative_to(root).as_posix()}
                break
        if audio:
            break

    events = []
    for call in raw.get("interpolates") or []:
        events.append({
            "selector": f"interpolate@{call.get('line')}",
            "method": "interpolate",
            "line": call.get("line") or 1,
            "code": call.get("text") or "",
            "file": entry,
        })

    elements = []
    for el in raw.get("elements") or []:
        elements.append({"tag": el.get("tag"), "id": el.get("id"), "selector": f"#{el['id']}", "line": el.get("line") or 1})

    return {
        "engine": "remotion",
        "entry": entry,
        "generated_at": now_iso(),
        "duration_ms": duration_ms,
        "canvas": {"width": width, "height": height, "fps": fps},
        "composition_id": comp.get("id") or "main",
        "audio": audio,
        "scenes": scenes,
        "events": events,
        "calls": raw.get("interpolates") or [],
        "elements": elements,
        "compositions": comps,
        "warnings": warnings,
    }
