"""Wrappers for local engine CLIs: HyperFrames check/snapshot, Remotion still."""

import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

from .errors import CutlineError, EngineError, MissingToolError
from .timecode import fmt_time


def find_hyperframes(project_root=None):
    candidates = []
    env = os.environ.get("CUTLINE_HYPERFRAMES")
    if env and Path(env).expanduser().is_file():
        return str(Path(env).expanduser())
    if shutil.which("hyperframes"):
        return shutil.which("hyperframes")
    pkg_root = Path(__file__).resolve().parents[1]
    if project_root:
        candidates.append(Path(project_root) / "node_modules" / ".bin" / "hyperframes")
    candidates.append(pkg_root / "node_modules" / ".bin" / "hyperframes")
    candidates.append(Path.cwd() / "node_modules" / ".bin" / "hyperframes")
    content = Path(__file__).resolve().parents[3]
    candidates.extend([
        content / "pipeline" / "engines" / "experiments" / "hyperframes" / "node_modules" / ".bin" / "hyperframes",
        content / "pipeline" / "engines" / "hyperframes" / "node_modules" / ".bin" / "hyperframes",
    ])
    for candidate in candidates:
        if candidate.is_file() and (os.access(candidate, os.X_OK) or os.name == "nt"):
            return str(candidate)
    return None


def _hf_env():
    env = os.environ.copy()
    chrome_path = None
    if env.get("HYPERFRAMES_BROWSER_PATH"):
        chrome_path = env["HYPERFRAMES_BROWSER_PATH"]
    elif env.get("CHROME_PATH"):
        chrome_path = env["CHROME_PATH"]
    if not chrome_path:
        candidates = [
            "/usr/bin/chromium",
            "/usr/bin/chromium-browser",
            "/usr/bin/google-chrome",
            "/usr/bin/google-chrome-stable",
            "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
            "/Applications/Chromium.app/Contents/MacOS/Chromium",
            "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
            r"C:\Program Files\Google\Chrome\Application\chrome.exe",
            r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
            r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
            r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        ]
        # Playwright's bundled Chromium (present in this workspace) is a valid
        # browser for HyperFrames snapshot/check and avoids the pinned
        # chrome-headless-shell SIGTRAP crash seen in this environment.
        cache = Path(os.environ.get("PLAYWRIGHT_BROWSERS_PATH") or (Path.home() / ".cache" / "ms-playwright"))
        if cache.is_dir():
            found = None
            for pattern in ("chromium-*/chrome-linux*/chrome", "chromium-*/chrome-mac*/Google Chrome for Testing",
                            "chromium-*/chrome-win*/chrome.exe"):
                for chrome in sorted(cache.glob(pattern), reverse=True):
                    if chrome.is_file():
                        found = str(chrome)
                        break
                if found:
                    break
            if found:
                candidates.insert(0, found)
        for chrome in candidates:
            if Path(chrome).exists():
                chrome_path = chrome
                break
    if chrome_path:
        env["CHROME_PATH"] = chrome_path
        env["HYPERFRAMES_BROWSER_PATH"] = chrome_path
    # On hosts with restricted user namespaces HyperFrames first tries a
    # sandboxed Chrome launch, which crashes (SIGTRAP/SIGABRT notification)
    # before falling back to --no-sandbox. Skip that doomed attempt.
    env.setdefault("HYPERFRAMES_CHROME_SANDBOX", "0")
    return env


def _json_from_stdout(stdout):
    text = (stdout or "").strip()
    if not text:
        raise ValueError("empty stdout")
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        start = text.find("{")
        end = text.rfind("}")
        if start != -1 and end > start:
            return json.loads(text[start:end + 1])
        raise


def _sample_times(project, state):
    duration_ms = project["canvas"]["duration_ms"]
    points = {0, max(0, duration_ms // 2)}
    for ov in state.get("overlays", []):
        for ms in (ov["start_ms"] + 40, (ov["start_ms"] + ov["end_ms"]) // 2, ov["end_ms"] - 40):
            points.add(max(0, min(duration_ms - 1, int(ms))))
    if len(points) <= 2:
        for frac in (0.25, 0.5, 0.75):
            points.add(int(duration_ms * frac))
    ordered = sorted(points)
    if len(ordered) > 24:
        step = len(ordered) / 24
        ordered = [ordered[int(i * step)] for i in range(24)]
    return [round(ms / 1000, 3) for ms in ordered]


def hyperframes_check(project, state, root, *, lenient=True):
    """Run `hyperframes check --json` at overlay windows; map findings to issues."""
    hf = find_hyperframes(root)
    meta = {"ran": False, "tool": "hyperframes", "detail": None, "samples": []}
    if not hf:
        return ([{
            "id": "engine_check_failed", "code": "engine_check_failed", "severity": "warning",
            "source": "hyperframes",
            "message": "HyperFrames CLI was not found, so the browser-based engine check was skipped.",
            "fix": "Install HyperFrames locally or make the hyperframes binary available on PATH.",
            "time_ms": None,
        }], {**meta, "detail": "hyperframes binary not found"})
    duration_ms = project["canvas"]["duration_ms"]
    times = _sample_times(project, state)
    meta["samples"] = times
    cmd = [
        hf, "check", "--json", "--no-cache", "--timeout", "30000", "--budget", "90s",
        "--at", ",".join(str(t) for t in times),
    ]
    try:
        proc = subprocess.run(
            cmd, cwd=str(root), capture_output=True, text=True, timeout=130,
            env=_hf_env(),
        )
    except subprocess.TimeoutExpired:
        return ([{
            "id": "engine_check_failed", "code": "engine_check_failed", "severity": "warning",
            "source": "hyperframes",
            "message": "HyperFrames check timed out after 130s.",
            "fix": "Run `hyperframes check --json` manually in the piece folder and inspect browser startup.",
            "time_ms": None,
        }], {**meta, "detail": "timeout"})
    try:
        data = _json_from_stdout(proc.stdout)
    except Exception as exc:
        tail = ((proc.stderr or "") + "\n" + (proc.stdout or "")).strip().splitlines()[-4:]
        return ([{
            "id": "engine_check_failed", "code": "engine_check_failed", "severity": "warning",
            "source": "hyperframes",
            "message": f"HyperFrames check did not return JSON (exit {proc.returncode}): {' | '.join(tail)[:400]}",
            "fix": "Run `hyperframes check --json` directly in the piece folder to see the full error.",
            "time_ms": None,
        }], {**meta, "detail": f"exit={proc.returncode}; parse={exc}"})
    meta["ran"] = True
    meta["ok"] = bool(data.get("ok"))
    issues = []
    sections = ("lint", "runtime", "layout", "motion", "contrast", "craft", "audio", "hdr")
    counters = {}
    for section in sections:
        block = data.get(section)
        if not isinstance(block, dict):
            continue
        for finding in block.get("findings") or []:
            severity = str(finding.get("severity") or "warning").lower()
            if severity not in ("error", "warning", "info"):
                severity = "warning"
            if severity == "info":
                continue
            code = f"hf_{section}_{finding.get('code') or 'finding'}"
            n = counters.get(code, 0) + 1
            counters[code] = n
            time_s = finding.get("time")
            time_ms = int(round(float(time_s) * 1000)) if isinstance(time_s, (int, float)) else None
            box = None
            rect = finding.get("rect") or finding.get("bbox")
            if isinstance(rect, dict):
                if all(k in rect for k in ("left", "top", "width", "height")):
                    box = {
                        "x": int(round(rect["left"])), "y": int(round(rect["top"])),
                        "w": int(round(rect["width"])), "h": int(round(rect["height"])),
                    }
                elif all(k in rect for k in ("x", "y", "width", "height")):
                    box = {
                        "x": int(round(rect["x"])), "y": int(round(rect["y"])),
                        "w": int(round(rect["width"])), "h": int(round(rect["height"])),
                    }
            refs = []
            if finding.get("sourceFile") or finding.get("selector"):
                refs.append({
                    "file": finding.get("sourceFile") or project.get("entry"),
                    "selector": finding.get("selector"),
                })
            message = f"HyperFrames {section}: {finding.get('message') or finding.get('code') or 'finding'}"
            if finding.get("selector"):
                message += f" [{finding.get('selector')}]"
            issue = {
                "id": code if n == 1 else f"{code}#{n}",
                "code": code,
                "severity": severity,
                "source": "hyperframes",
                "message": message,
                "fix": finding.get("fixHint") or "Inspect this time in the inspector and move or restyle the element.",
                "time_ms": time_ms,
            }
            if box:
                issue["box"] = box
            if finding.get("selector"):
                issue["items"] = [finding["selector"]]
            if refs:
                issue["refs"] = refs
            issues.append(issue)
    return issues, meta


def snapshot(project, root, time_ms, out_path, *, zoom=None):
    """Capture a single still with `hyperframes snapshot`; never creates video."""
    out_path = Path(out_path).expanduser().resolve()
    if out_path.suffix.lower() not in (".png", ".jpg", ".jpeg", ".webp"):
        raise CutlineError("Frame output must be an image path (.png, .jpg, .webp); video files are refused.")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    engine = project["engine"]
    if engine == "hyperframes":
        hf = find_hyperframes(root)
        if not hf:
            raise MissingToolError("HyperFrames CLI not found; cannot snapshot")
        root = Path(root)
        with tempfile.TemporaryDirectory(prefix=".cutline-frame-", dir=str(root)) as td:
            sec = f"{int(time_ms) / 1000:.3f}".rstrip("0").rstrip(".")
            cmd = [hf, "snapshot", str(root), "--at", sec, "--no-end", "--output-dir", td, "--json"]
            if zoom:
                cmd += ["--zoom", str(zoom)]
            proc = subprocess.run(cmd, cwd=str(root), capture_output=True, text=True, timeout=120, env=_hf_env())
            if proc.returncode != 0:
                tail = (proc.stderr or proc.stdout or "").strip().splitlines()[-4:]
                raise EngineError(f"hyperframes snapshot failed: {' | '.join(tail)[:400]}", code="snapshot_failed")
            pngs = sorted(Path(td).glob("*.png"))
            if not pngs:
                raise EngineError("hyperframes snapshot reported success but wrote no PNG", code="snapshot_failed")
            shutil.copyfile(pngs[0], out_path)
        return {"path": str(out_path), "time_ms": time_ms, "engine": "hyperframes", "zoom": zoom}
    if engine == "remotion":
        return _remotion_still(project, root, time_ms, out_path)
    raise EngineError(f"Unsupported engine {engine!r}")


def _remotion_still(project, root, time_ms, out_path):
    root = Path(root).resolve()
    fps = project["canvas"]["fps"]
    frame = int(round(time_ms * fps / 1000))
    local = root / "node_modules" / ".bin" / "remotion"
    if not local.exists():
        content = Path(__file__).resolve().parents[3]
        alt = content / "pipeline" / "engines" / "experiments" / "remotion" / "node_modules" / ".bin" / "remotion"
        if alt.exists():
            local = alt
    if not local.exists():
        raise MissingToolError("Remotion CLI not found in this piece or the experiments folder")
    comp_id = None
    try:
        idx = json.loads((root / ".cutline" / "index.json").read_text(encoding="utf-8"))
        comp_id = idx.get("composition_id")
    except Exception:
        pass
    if not comp_id:
        raise EngineError("No composition id in index; run `cutline adopt` again", code="snapshot_failed")
    entry = project["entry"]
    cmd = [str(local), "still", entry, comp_id, str(out_path), f"--frame={frame}"]
    proc = subprocess.run(cmd, cwd=str(root), capture_output=True, text=True, timeout=180)
    if proc.returncode != 0:
        tail = (proc.stderr or proc.stdout or "").strip().splitlines()[-4:]
        raise EngineError(f"remotion still failed: {' | '.join(tail)[:400]}", code="snapshot_failed")
    return {"path": str(out_path), "time_ms": time_ms, "frame": frame, "engine": "remotion", "zoom": None}
