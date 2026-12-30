"""Loopback HTTP inspector server: static piece files + JSON editing API."""

import base64
import json
import mimetypes
import os
import re
import signal
import subprocess
import sys
import threading
import time
import traceback
import urllib.parse
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import __version__, annotations as ann_mod, operations
from .beats import load_beats
from .errors import (
    ConflictError, CutlineError, InputError, MissingToolError, NotFoundError, StateError,
)
from .model import now_iso
from .project import Project
from .store import read_revisions, undo
from .timecode import parse_time
from .transcript import load_transcript

WEB_DIR = Path(__file__).resolve().parent / "web"
PIECE_PREFIX = "/piece/"
MAX_BODY = 2_000_000


def _to_ms(value, field):
    if isinstance(value, bool) or value is None:
        raise InputError(f"{field} must be a time value")
    if isinstance(value, (int, float)):
        if value < 0:
            raise InputError(f"{field} cannot be negative")
        return int(round(float(value) * 1000))
    return parse_time(value, field=field)


def _maybe_ms(body, ms_key, sec_key=None):
    if ms_key in body and body[ms_key] is not None:
        val = body[ms_key]
        if isinstance(val, bool) or not isinstance(val, (int, float)):
            raise InputError(f"{ms_key} must be an integer number of milliseconds")
        return int(round(float(val)))
    if sec_key and sec_key in body and body[sec_key] is not None:
        return _to_ms(body[sec_key], sec_key)
    return None


def _read_visual_summary(project):
    path = project.meta / "visual.json"
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return {
        "ok": data.get("ok"), "generated_at": data.get("generated_at"), "revision": data.get("revision"),
        "mode": data.get("mode"), "at_ms": data.get("at_ms"), "summary": data.get("summary"),
        "frames_captured": data.get("frames_captured"), "issues": data.get("issues") or [],
    }


def _read_retention_summary(project):
    path = project.meta / "retention.json"
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return {
        "ok": data.get("ok"), "generated_at": data.get("generated_at"), "revision": data.get("revision"),
        "mode": data.get("mode"), "at_ms": data.get("at_ms"), "summary": data.get("summary"),
        "frames_checked": data.get("frames_checked"), "metrics": data.get("metrics"),
        "skill_dir": data.get("skill_dir"), "issues": data.get("issues") or [],
    }


def project_snapshot(project):
    data = project.load_project()
    state = project.load_state()
    anns = project.load_annotations()
    transcript = load_transcript(project)
    index = project.load_index()
    issues = project.load_issues()
    try:
        beats = load_beats(project)
    except CutlineError:
        beats = None
    return {
        "project": data,
        "state": state,
        "annotations": anns,
        "transcript": transcript,
        "index": index,
        "issues": issues,
        "beats": beats,
        "visual": _read_visual_summary(project),
        "retention": _read_retention_summary(project),
        "revisions": read_revisions(project)["revisions"][-20:],
        "server": {"version": __version__, "time": now_iso()},
    }


class InspectorHandler(BaseHTTPRequestHandler):
    server_version = f"CutlineInspector/{__version__}"
    protocol_version = "HTTP/1.1"

    # -- plumbing ---------------------------------------------------------
    def log_message(self, fmt, *args):
        if getattr(self.server, "verbose", False):
            sys.stderr.write("[cutline] " + (fmt % args) + "\n")

    @property
    def project(self):
        return self.server.project

    def _send(self, status, body=b"", content_type="application/json; charset=utf-8", headers=None):
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        if self.command != "HEAD" and body:
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass

    def _json(self, status, payload):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self._send(status, body, "application/json; charset=utf-8",
                   {"Cache-Control": "no-store"})

    def _ok(self, data, status=200, command=None):
        self._json(status, {"ok": True, "command": command, "data": data, "warnings": [], "error": None})

    def _error(self, status, code, message, details=None):
        error = {"code": code, "message": message}
        if details:
            error["details"] = details
        self._json(status, {"ok": False, "command": None, "data": None, "warnings": [], "error": error})

    def _read_json(self):
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError as exc:
            raise InputError("Invalid Content-Length") from exc
        if length > MAX_BODY:
            raise InputError("Request body is too large")
        if length == 0:
            return {}
        raw = self.rfile.read(length)
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise InputError(f"Request body is not valid JSON: {exc}") from exc
        if not isinstance(data, dict):
            raise InputError("Request body must be a JSON object")
        return data

    def _dispatch(self, handler):
        try:
            return handler()
        except NotFoundError as exc:
            self._error(404, exc.code or "not_found", exc.message, exc.details)
        except ConflictError as exc:
            self._error(409, exc.code or "conflict", exc.message, exc.details)
        except MissingToolError as exc:
            self._error(503, exc.code or "missing_tool", exc.message, exc.details)
        except (InputError, StateError) as exc:
            self._error(400, exc.code or "input_error", exc.message, exc.details)
        except CutlineError as exc:
            self._error(400, exc.code or "error", exc.message, exc.details)
        except (BrokenPipeError, ConnectionResetError):
            return
        except Exception as exc:  # never silently swallow unexpected failures
            traceback.print_exc(file=sys.stderr)
            self._error(500, "internal_error", f"{type(exc).__name__}: {exc}")

    # -- static files -----------------------------------------------------
    def _safe_path(self, base, rel):
        rel = urllib.parse.unquote(rel)
        if "\x00" in rel:
            raise NotFoundError("Invalid path")
        base_resolved = Path(base).resolve()
        candidate = (base_resolved / rel).resolve()
        if candidate != base_resolved and base_resolved not in candidate.parents:
            raise NotFoundError("Path leaves the served folder")
        return candidate

    def _serve_file(self, path, download_name=None):
        path = Path(path)
        if not path.is_file():
            raise NotFoundError(f"File not found: {path.name}")
        size = path.stat().st_size
        ctype = mimetypes.guess_type(str(path))[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype in ("application/javascript", "application/json", "image/svg+xml"):
            ctype += "; charset=utf-8"
        headers = {
            "Cache-Control": "no-store, max-age=0",
            "Accept-Ranges": "bytes",
            "X-Content-Type-Options": "nosniff",
            "Referrer-Policy": "no-referrer",
        }
        if download_name:
            headers["Content-Disposition"] = f'attachment; filename="{download_name}"'
        range_header = self.headers.get("Range")
        start, end = 0, size - 1
        status = 200
        if range_header and size > 0:
            m = re.match(r"^bytes=(\d*)-(\d*)$", range_header.strip())
            if not m or (not m.group(1) and not m.group(2)):
                self._send(416, b"", ctype, {"Content-Range": f"bytes */{size}"})
                return
            if m.group(1):
                start = int(m.group(1))
                end = int(m.group(2)) if m.group(2) else size - 1
            else:
                suffix = int(m.group(2))
                start = max(0, size - suffix)
                end = size - 1
            if start >= size or end < start:
                self._send(416, b"", ctype, {"Content-Range": f"bytes */{size}"})
                return
            end = min(end, size - 1)
            status = 206
            headers["Content-Range"] = f"bytes {start}-{end}/{size}"
        length = max(0, end - start + 1)
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(length))
        for key, value in headers.items():
            self.send_header(key, value)
        self.end_headers()
        if self.command == "HEAD" or length == 0:
            return
        try:
            with open(path, "rb") as fh:
                fh.seek(start)
                remaining = length
                while remaining > 0:
                    chunk = fh.read(min(65536, remaining))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    remaining -= len(chunk)
        except (BrokenPipeError, ConnectionResetError):
            pass

    # -- GET --------------------------------------------------------------
    def do_GET(self):
        self._dispatch(self._get)

    def do_HEAD(self):
        self._dispatch(self._get)

    def _get(self):
        parsed = urllib.parse.urlsplit(self.path)
        path = parsed.path
        query = urllib.parse.parse_qs(parsed.query)
        if path in ("/", "/index.html"):
            return self._serve_file(WEB_DIR / "index.html")
        if path.startswith("/static/"):
            return self._serve_file(self._safe_path(WEB_DIR, path[len("/static/"):]))
        if path.startswith(PIECE_PREFIX):
            rel = path[len(PIECE_PREFIX):] or self.project.load_project()["entry"]
            candidate = self._safe_path(self.project.root, rel)
            # Never expose the sidecar through the static route.
            try:
                rel_resolved = candidate.relative_to(self.project.root.resolve()).as_posix()
            except ValueError:
                raise NotFoundError("Invalid piece path")
            if rel_resolved == ".cutline" or rel_resolved.startswith(".cutline/"):
                raise NotFoundError("Sidecar is not served as static content")
            return self._serve_file(candidate)
        if path == "/api/health":
            return self._ok({"version": __version__, "project": self.project.load_project()["name"]}, command="health")
        if path == "/api/project":
            return self._ok(project_snapshot(self.project), command="project")
        if path == "/api/source":
            rel = (query.get("file") or [self.project.load_project()["entry"]])[0]
            candidate = self._safe_path(self.project.root, rel)
            rel_resolved = candidate.relative_to(self.project.root.resolve()).as_posix()
            if rel_resolved == ".cutline" or rel_resolved.startswith(".cutline/"):
                raise NotFoundError("Sidecar is not served as source")
            if not candidate.is_file():
                raise NotFoundError(f"Source file not found: {rel}")
            try:
                line_no = int((query.get("line") or ["1"])[0])
                context = max(1, min(60, int((query.get("context") or ["8"])[0])))
            except ValueError as exc:
                raise InputError("line and context must be integers") from exc
            all_lines = candidate.read_text(encoding="utf-8", errors="replace").splitlines()
            line_no = max(1, min(len(all_lines), line_no))
            start = max(1, line_no - context)
            end = min(len(all_lines), line_no + context)
            lines = [{"n": n, "text": all_lines[n - 1]} for n in range(start, end + 1)]
            return self._ok({
                "file": rel_resolved, "line": line_no, "start_line": start, "end_line": end,
                "lines": lines,
            }, command="source")
        if path == "/api/notes/export":
            fmt = (query.get("format") or ["md"])[0]
            if fmt not in ("md", "json"):
                raise InputError("format must be md or json")
            anns = self.project.load_annotations()
            if fmt == "md":
                content = ann_mod.export_markdown(self.project, anns)
                filename = "review-notes.md"
            else:
                data = {"project": self.project.load_project(),
                        "annotations": sorted(anns["annotations"], key=lambda a: (a["time_ms"], a["id"]))}
                content = json.dumps(data, indent=2, ensure_ascii=False) + "\n"
                filename = "review-notes.json"
            return self._ok({"format": fmt, "content": content, "filename": filename}, command="notes export")
        if path == "/api/visual":
            visual_path = self.project.meta / "visual.json"
            if not visual_path.is_file():
                raise NotFoundError("No visual report yet. Run `cutline visual check` or POST /api/visual.")
            report = json.loads(visual_path.read_text(encoding="utf-8"))
            return self._ok(report, command="visual check")
        if path == "/api/retention":
            retention_path = self.project.meta / "retention.json"
            if not retention_path.is_file():
                raise NotFoundError("No retention report yet. Run `cutline retention check` or POST /api/retention.")
            report = json.loads(retention_path.read_text(encoding="utf-8"))
            return self._ok(report, command="retention check")
        if path == "/api/context":
            if "time_ms" in query:
                point = None
                try:
                    time_ms = max(0, int(query["time_ms"][0]))
                except ValueError as exc:
                    raise InputError("time_ms must be an integer number of milliseconds") from exc
            elif "time" in query:
                time_ms = _to_ms(query["time"][0], "time")
            else:
                raise InputError("time or time_ms query parameter is required")
            point = None
            if "x" in query and "y" in query:
                try:
                    point = (float(query["x"][0]), float(query["y"][0]))
                except ValueError as exc:
                    raise InputError("x and y must be numbers") from exc
            return self._ok(operations.cmd_inspect(self.project, time_ms, point=point), command="context")
        raise NotFoundError(f"No route for GET {path}")

    # -- POST -------------------------------------------------------------
    def do_POST(self):
        self._dispatch(self._post)

    def _post(self):
        path = urllib.parse.urlsplit(self.path).path
        body = self._read_json()
        if path == "/api/annotations":
            result = ann_mod.create_annotation(self.project, body)
            return self._ok(result, status=201, command="note add")
        if path == "/api/overlays":
            kwargs = {}
            for key in ("text", "style", "slot", "box", "from_word", "overlay_id"):
                if key in body and body[key] is not None:
                    kwargs[key] = body[key]
            if "occurrence" in body and body["occurrence"] is not None:
                kwargs["occurrence"] = int(body["occurrence"])
            for ms_key, sec_key, target in (
                ("start_ms", "start", "start_ms"),
                ("end_ms", "end", "end_ms"),
                ("hold_ms", "hold", "hold_ms"),
                ("offset_ms", "offset", "offset_ms"),
            ):
                value = _maybe_ms(body, ms_key, sec_key)
                if value is not None:
                    kwargs[target] = value
            kwargs["force"] = bool(body.get("force", False))
            result = operations.cmd_overlay_add(self.project, **kwargs)
            return self._ok(result, status=201, command="overlay add")
        if path == "/api/undo":
            result = undo(self.project, force=bool(body.get("force")))
            state = self.project.load_state()
            return self._ok({**result, "state": state, "annotations": self.project.load_annotations()}, command="undo")
        if path == "/api/check":
            visual_at = _maybe_ms(body, "visual_at_ms", "visual_at")
            report = operations.cmd_check(
                self.project,
                engine_check=bool(body.get("engine_check", False)),
                strict=bool(body.get("strict", False)),
                visual=bool(body.get("visual", False)) or visual_at is not None,
                visual_at=visual_at,
                visual_elements=body.get("elements", True) is not False,
            )
            return self._ok(report, command="check")
        if path == "/api/visual":
            at_ms = _maybe_ms(body, "at_ms", "at")
            try:
                timeout = int(body.get("timeout", 300) or 300)
            except (TypeError, ValueError) as exc:
                raise InputError("timeout must be an integer number of seconds") from exc
            if timeout <= 0 or timeout > 1800:
                raise InputError("timeout must be between 1 and 1800 seconds")
            report = operations.cmd_visual_check(
                self.project, at_ms=at_ms,
                layout=body.get("elements", True) is not False,
                timeout=timeout,
            )
            return self._ok(report, command="visual check")
        if path == "/api/retention":
            at_ms = _maybe_ms(body, "at_ms", "at")
            try:
                timeout = int(body.get("timeout", 300) or 300)
            except (TypeError, ValueError) as exc:
                raise InputError("timeout must be an integer number of seconds") from exc
            if timeout <= 0 or timeout > 1800:
                raise InputError("timeout must be between 1 and 1800 seconds")
            report = operations.cmd_retention_check(self.project, at_ms=at_ms, timeout=timeout)
            return self._ok(report, command="retention check")
        if path == "/api/apply":
            return self._ok(operations.cmd_apply(self.project), command="apply")
        if path == "/api/still":
            time_ms = _maybe_ms(body, "time_ms", "time")
            if time_ms is None:
                raise InputError("time_ms is required")
            out = self.project.meta / "cache" / "stills" / f"still-{int(time_ms)}.png"
            result = operations.cmd_frame(self.project, int(time_ms), str(out), zoom=body.get("zoom"))
            data = base64.b64encode(out.read_bytes()).decode("ascii")
            return self._ok({**result, "data_url": f"data:image/png;base64,{data}"}, command="frame")
        raise NotFoundError(f"No route for POST {path}")

    # -- PATCH ------------------------------------------------------------
    def do_PATCH(self):
        self._dispatch(self._patch)

    def _patch(self):
        path = urllib.parse.urlsplit(self.path).path
        body = self._read_json()
        m = re.match(r"^/api/annotations/([^/]+)$", path)
        if m:
            result = ann_mod.update_annotation(
                self.project, urllib.parse.unquote(m.group(1)),
                status=body.get("status"), note=body.get("note"),
            )
            return self._ok(result, command="note update")
        m = re.match(r"^/api/captions/([^/]+)$", path)
        if m:
            cue_id = urllib.parse.unquote(m.group(1))
            start_ms = _maybe_ms(body, "start_ms", "start")
            end_ms = _maybe_ms(body, "end_ms", "end")
            result = operations.cmd_caption_update(
                self.project, cue_id,
                text=body.get("text") if "text" in body else None,
                start_ms=start_ms, end_ms=end_ms,
            )
            return self._ok(result, command="caption update")
        m = re.match(r"^/api/overlays/([^/]+)$", path)
        if m:
            overlay_id = urllib.parse.unquote(m.group(1))
            kwargs = {}
            for key in ("text", "style", "slot", "box", "from_word"):
                if key in body:
                    kwargs[key] = body[key]
            if "occurrence" in body:
                kwargs["occurrence"] = body["occurrence"]
            start_ms = _maybe_ms(body, "start_ms", "start")
            end_ms = _maybe_ms(body, "end_ms", "end")
            hold_ms = _maybe_ms(body, "hold_ms", "hold")
            offset_ms = _maybe_ms(body, "offset_ms", "offset")
            if start_ms is not None:
                kwargs["start_ms"] = start_ms
            if end_ms is not None:
                kwargs["end_ms"] = end_ms
            if hold_ms is not None:
                kwargs["hold_ms"] = hold_ms
            if offset_ms is not None:
                kwargs["offset_ms"] = offset_ms
            kwargs["force"] = bool(body.get("force", False))
            result = operations.cmd_overlay_update(self.project, overlay_id, **kwargs)
            return self._ok(result, command="overlay update")
        raise NotFoundError(f"No route for PATCH {path}")

    # -- DELETE -----------------------------------------------------------
    def do_DELETE(self):
        self._dispatch(self._delete)

    def _delete(self):
        path = urllib.parse.urlsplit(self.path).path
        m = re.match(r"^/api/annotations/([^/]+)$", path)
        if m:
            result = ann_mod.delete_annotation(self.project, urllib.parse.unquote(m.group(1)))
            return self._ok(result, command="note delete")
        m = re.match(r"^/api/captions/([^/]+)$", path)
        if m:
            result = operations.cmd_caption_remove(self.project, urllib.parse.unquote(m.group(1)))
            return self._ok(result, command="caption remove")
        m = re.match(r"^/api/overlays/([^/]+)$", path)
        if m:
            result = operations.cmd_overlay_remove(self.project, urllib.parse.unquote(m.group(1)))
            return self._ok(result, command="overlay remove")
        raise NotFoundError(f"No route for DELETE {path}")


class InspectorServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address, project, verbose=False):
        self.project = project
        self.verbose = verbose
        super().__init__(address, InspectorHandler)


def create_server(project, port=8787, bind="127.0.0.1", verbose=False):
    try:
        return InspectorServer((bind, int(port)), project, verbose=verbose)
    except OSError as exc:
        raise CutlineError(
            f"Cannot listen on {bind}:{port} ({exc}). Is another inspector already running? "
            "Try `cutline serve stop` or pass --port.",
            code="port_unavailable",
        ) from exc


def _server_file(project):
    return project.meta / "server.json"


def _read_server_file(project):
    path = _server_file(project)
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None


def run_server(project, port=8787, open_browser=True, verbose=False):
    server = create_server(project, port, verbose=verbose)
    actual_port = server.server_address[1]
    url = f"http://127.0.0.1:{actual_port}/"
    info = {
        "pid": os.getpid(),
        "port": actual_port,
        "url": url,
        "project": str(project.root),
        "started_at": now_iso(),
    }
    _server_file(project).write_text(json.dumps(info, indent=2) + "\n", encoding="utf-8")
    print(f"Cutline inspector: {url} (piece: {project.root})", flush=True)
    if open_browser:
        threading.Timer(0.5, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever(poll_interval=0.2)
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        current = _read_server_file(project)
        if current and current.get("pid") == os.getpid():
            try:
                _server_file(project).unlink()
            except FileNotFoundError:
                pass
    return {"stopped": True, "url": url}


def _url_ok(url):
    try:
        with urllib.request.urlopen(url + "api/health", timeout=0.5) as resp:
            return resp.status == 200
    except Exception:
        return False


def start_daemon(project, port=8787, timeout=10.0):
    """Spawn a detached inspector process and wait until it answers."""
    existing = _read_server_file(project)
    if existing and existing.get("pid") and _url_ok(existing.get("url", "")):
        return {**existing, "already_running": True}
    log_path = project.meta / "server.log"
    env = os.environ.copy()
    pkg_root = str(Path(__file__).resolve().parents[1])
    env["PYTHONPATH"] = pkg_root + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    log_file = open(log_path, "ab")
    proc = subprocess.Popen(
        [sys.executable, "-m", "cutline.cli", "-p", str(project.root), "serve", "--port", str(port), "--no-open"],
        stdout=log_file, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
        start_new_session=True, env=env, cwd=str(project.root),
    )
    log_file.close()
    deadline = time.time() + timeout
    while time.time() < deadline:
        info = _read_server_file(project)
        if info and info.get("pid") == proc.pid and _url_ok(info.get("url", "")):
            return {**info, "log": str(log_path)}
        if proc.poll() is not None:
            tail = ""
            try:
                tail = log_path.read_text(encoding="utf-8", errors="replace").strip().splitlines()[-5:]
            except Exception:
                pass
            raise CutlineError(
                f"Inspector daemon exited with code {proc.returncode}: {' | '.join(tail)}",
                code="daemon_failed",
            )
        time.sleep(0.1)
    try:
        proc.terminate()
    except Exception:
        pass
    raise CutlineError(f"Inspector did not become ready within {timeout:.0f}s. See {log_path}", code="daemon_timeout")


def _pid_alive(pid):
    """True if a process with this PID exists. Safe on POSIX and Windows."""
    if os.name == "nt":
        try:
            import ctypes
            kernel32 = ctypes.windll.kernel32
            handle = kernel32.OpenProcess(0x1000, False, int(pid))  # PROCESS_QUERY_LIMITED_INFORMATION
            if not handle:
                return False
            try:
                code = ctypes.c_ulong()
                ok = kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
                return bool(ok) and code.value == 259  # STILL_ACTIVE
            finally:
                kernel32.CloseHandle(handle)
        except Exception:
            return False
    try:
        os.kill(pid, 0)  # signal 0 only checks existence on POSIX
        return True
    except PermissionError:
        return True
    except OSError:
        return False


def stop_server(project):
    info = _read_server_file(project)
    if not info:
        return {"stopped": False, "detail": "No inspector is recorded as running for this project."}
    pid = info.get("pid")
    url = info.get("url")
    alive = isinstance(pid, int) and pid > 0 and _pid_alive(pid)
    if alive:
        cmdline = ""
        try:
            cmdline = Path(f"/proc/{pid}/cmdline").read_bytes().replace(b"\x00", b" ").decode("utf-8", "replace")
        except Exception:
            cmdline = ""
        if cmdline and "cutline" not in cmdline:
            try:
                _server_file(project).unlink()
            except FileNotFoundError:
                pass
            return {"stopped": False, "detail": "Recorded PID is now an unrelated process; removed stale server.json."}
        os.kill(pid, signal.SIGTERM)
        for _ in range(30):
            if not _pid_alive(pid):
                break
            time.sleep(0.1)
        else:
            raise CutlineError(f"Inspector process {pid} did not stop after SIGTERM", code="stop_failed")
    try:
        _server_file(project).unlink()
    except FileNotFoundError:
        pass
    return {"stopped": bool(alive), "pid": pid, "url": url}
