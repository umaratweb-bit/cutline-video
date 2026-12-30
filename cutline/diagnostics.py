"""Environment diagnostics for `cutline doctor`."""

import importlib.util
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

from . import __version__
from .engine_tools import find_hyperframes
from .transcript import load_transcript


def _cmd_version(cmd):
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=8)
        text = (proc.stdout or proc.stderr or "").strip().splitlines()
        return text[0][:120] if text else "ok"
    except Exception as exc:
        return f"error: {exc}"


def _hf_model_cached(model_name="base.en"):
    hub = Path.home() / ".cache" / "huggingface" / "hub" / f"models--Systran--faster-whisper-{model_name}"
    if not hub.is_dir():
        return False
    return any((snap / "model.bin").exists() for snap in (hub / "snapshots").glob("*")) if (hub / "snapshots").is_dir() else False


def run_doctor(project=None):
    checks = []

    def add(name, ok, detail, required=False, hint=None):
        item = {"name": name, "ok": bool(ok), "required": bool(required), "detail": detail}
        if not ok and hint:
            item["hint"] = hint
        checks.append(item)

    py_ok = sys.version_info >= (3, 10)
    add("python", py_ok, f"{sys.version.split()[0]} at {sys.executable}", True)
    for tool in ("ffmpeg", "ffprobe"):
        exe = shutil.which(tool)
        add(tool, bool(exe), exe or "not on PATH", True, f"Install {tool} to decode/probe audio and capture stills.")

    node = shutil.which("node")
    add("node", bool(node), (_cmd_version([node, "--version"]) if node else "not on PATH"), False,
        "Needed for Remotion scanning and the browser verification test.")

    chromium = next((c for c in ("/usr/bin/chromium", "/usr/bin/chromium-browser", "/usr/bin/google-chrome") if Path(c).exists()), None)
    add("chromium", bool(chromium), chromium or "not found in common paths", False,
        "Needed by HyperFrames check/snapshot and the browser test (set CHROME_PATH).")

    has_fw = importlib.util.find_spec("faster_whisper") is not None
    model_name = os.environ.get("CUTLINE_WHISPER_MODEL", "base.en")
    cached = _hf_model_cached(model_name)
    detail = f"installed in {sys.executable}" if has_fw else "not importable in this Python"
    if has_fw:
        detail += f"; cache {model_name}: {'present' if cached else 'not found (will try download)'}"
    add("faster_whisper", has_fw and cached, detail, False,
        "Run through cutline/bin/cutline (its .venv) or install faster-whisper; cached base.en gives local word timings.")

    sw = shutil.which("superwhisper")
    add("superwhisper", bool(sw), sw or "not on PATH (optional text-corrected transcription)", False)

    hf = find_hyperframes(project.root if project else None)
    add("hyperframes", bool(hf), hf or "not found (optional engine check/snapshot)", False,
        "Install HyperFrames locally to enable `check --engine-check` and `frame` on HyperFrames pieces.")

    remotion_ok = False
    details = []
    for base in ([project.root] if project else []) + [Path(__file__).resolve().parents[3] / "pipeline" / "engines" / "experiments" / "remotion"]:
        cli = Path(base) / "node_modules" / "@remotion" / "cli"
        parser = Path(base) / "node_modules" / "@babel" / "parser"
        if cli.exists() and parser.exists():
            remotion_ok = True
            details.append(str(base / "node_modules"))
            break
    add("remotion", remotion_ok, details[0] if details else "not found (optional, for Remotion pieces)", False)

    if project is not None:
        try:
            data = project.load_project()
            state = project.load_state()
            transcript = load_transcript(project)
            audio_ok = True
            audio_detail = "no audio configured"
            if data.get("audio"):
                audio_ok = (project.root / data["audio"]).is_file()
                audio_detail = data["audio"] if audio_ok else f"missing: {data['audio']}"
            add("project", True, f"{data['name']} ({data['engine']}, {data['canvas']['duration_ms'] / 1000:.1f}s)", True)
            add("project audio", audio_ok or not data.get("audio"), audio_detail, False)
            add("transcript", bool(transcript.get("words")), f"{len(transcript.get('words') or [])} words"
                + (f" ({transcript.get('engine')}/{transcript.get('model')})" if transcript.get("engine") else ""), False)
            add("captions", bool(state["captions"].get("cues")), f"{len(state['captions'].get('cues', []))} cues", False)
            add("overlays", True, f"{len(state.get('overlays', []))} overlays", False)
        except Exception as exc:
            add("project", False, f"{type(exc).__name__}: {exc}", True)

    ok = all(c["ok"] for c in checks if c["required"])
    return {"ok": ok, "version": __version__, "checks": checks}
