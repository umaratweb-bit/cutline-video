"""HyperFrames source scanner (HTML + GSAP timeline call sites)."""

import html as html_lib
import re
from html.parser import HTMLParser
from pathlib import Path

from ..errors import EngineError, InputError
from ..model import now_iso
from ..timecode import parse_time

TIMELINE_DECL_RE = re.compile(r"\b(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*gsap\.timeline\s*\(")
CALL_RE = re.compile(r"\b([A-Za-z_$][\w$]*)\.(fromTo|to|from|set)\s*\(")
NUMERIC_CONST_RE = re.compile(
    r"\b(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*(-?\d+(?:\.\d+)?)\s*;"
)


class _ScanParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.elements = []
        self.scripts = []
        self.audio = []
        self._script = None

    def handle_starttag(self, tag, attrs):
        line, col = self.getpos()
        ad = {}
        for key, value in attrs:
            ad[key] = value if value is not None else True
        element = {"tag": tag.lower(), "attrs": ad, "line": line, "col": col}
        self.elements.append(element)
        if tag.lower() == "audio":
            self.audio.append({**element, "src": ad.get("src")})
        if tag.lower() == "script":
            if "src" in ad:
                self._script = None
            else:
                self._script = {"start_line": line, "start_col": col, "code": []}

    def handle_endtag(self, tag):
        if tag.lower() == "script" and self._script is not None:
            code = "".join(self._script["code"])
            self.scripts.append({
                "start_line": self._script["start_line"],
                "start_col": self._script["start_col"],
                "code": code,
            })
            self._script = None

    def handle_data(self, data):
        if self._script is not None:
            self._script["code"].append(data)


def _attrs_text(attrs):
    parts = []
    for key, value in attrs.items():
        if value is True:
            parts.append(key)
        elif '"' in str(value):
            parts.append(f"{key}='{value}'")
        else:
            parts.append(f'{key}="{value}"')
    return " ".join(parts)


def _script_index(src):
    return src


def _timeline_pos(code, open_index, env, start_line, script):
    """Return (args, closing_index) for a call whose '(' is at open_index."""
    depth = 0
    quote = None
    escape = False
    args = []
    current = []
    i = open_index
    n = len(code)
    while i < n:
        ch = code[i]
        if quote:
            current.append(ch)
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == quote:
                quote = None
        elif ch in ("'", '"', "`"):
            quote = ch
            current.append(ch)
        elif ch in "([{":
            depth += 1
            if depth > 1:
                current.append(ch)
        elif ch in ")]}":
            depth -= 1
            if depth == 0:
                args.append("".join(current).strip())
                return args, i
            current.append(ch)
        elif ch == "," and depth == 1:
            args.append("".join(current).strip())
            current = []
        else:
            current.append(ch)
        i += 1
    return None, None


def _eval_numeric(expr, env):
    if expr is None:
        return None
    expr = expr.strip().rstrip(";")
    if not expr:
        return None
    expr = re.sub(r"\bMath\.(max|min)\b", r"\1", expr)
    allowed_names = {"max", "min"}
    for name in sorted(env, key=len, reverse=True):
        expr = re.sub(rf"\b{re.escape(name)}\b", f"({env[name]})", expr)
    # Reject everything that is not arithmetic or max/min calls.
    names = set(re.findall(r"[A-Za-z_$][\w$]*", expr))
    if not names.issubset(allowed_names):
        return None
    if not re.fullmatch(r"[0-9eE.+\-*/(), \t\n\r]+|[0-9eE.+\-*/(), \t\n\rmaxin]*", expr):
        # Character check above is permissive; the name check is the guard.
        if any(ch in expr for ch in ';:="\'[]{}`'):
            return None
    try:
        value = eval(expr, {"__builtins__": {}}, {"max": max, "min": min})  # noqa: S307 - restricted
    except Exception:
        return None
    try:
        f = float(value)
    except (TypeError, ValueError):
        return None
    if f != f or f in (float("inf"), float("-inf")):
        return None
    return f


def scan_scripts(scripts, root_duration_s):
    """Extract GSAP timeline events with file line numbers and times."""
    events = []
    for script in scripts:
        code = script["code"]
        start_line = script["start_line"]
        env = {"TOTAL": root_duration_s} if root_duration_s else {}
        for m in NUMERIC_CONST_RE.finditer(code):
            env[m.group(1)] = float(m.group(2))
        if root_duration_s:
            env["TOTAL"] = root_duration_s
        tl_vars = set(m.group(1) for m in TIMELINE_DECL_RE.finditer(code))
        tl_vars.add("tl")
        for m in CALL_RE.finditer(code):
            var, method = m.group(1), m.group(2)
            if var not in tl_vars:
                continue
            open_index = m.end() - 1
            args, close_index = _timeline_pos(code, open_index, env, start_line, script)
            if args is None or not args:
                continue
            raw_target = args[0].strip()
            selector = None
            if len(raw_target) >= 2 and raw_target[0] == raw_target[-1] and raw_target[0] in ("'", '"', "`"):
                selector = raw_target[1:-1]
            if not selector:
                # e.g. .to(counter, ...) is an object tween, not a DOM target.
                continue
            vars_arg = args[2] if method == "fromTo" and len(args) > 2 else (args[1] if len(args) > 1 else "")
            position_arg = args[3] if method == "fromTo" and len(args) > 3 else (args[2] if len(args) > 2 else None)
            pos_s = _eval_numeric(position_arg, env) if position_arg is not None else None
            dur_match = re.search(r"\bduration\s*:\s*([^,}]+)", vars_arg or "")
            dur_s = _eval_numeric(dur_match.group(1), env) if dur_match else None
            line = start_line + code[:m.start()].count("\n")
            event = {
                "selector": selector,
                "method": method,
                "raw_position": position_arg,
                "raw_duration": dur_match.group(1).strip() if dur_match else None,
                "line": line,
                "code": f".{method}({selector!r})",
            }
            if pos_s is not None:
                event["start_ms"] = int(round(pos_s * 1000))
            if dur_s is not None:
                event["duration_ms"] = int(round(dur_s * 1000))
            events.append(event)
    return events


def parse_html_meta(root, entry):
    path = Path(root) / entry
    if not path.is_file():
        raise InputError(f"Composition entry not found: {path}")
    text = path.read_text(encoding="utf-8", errors="replace")
    return parse_html_text(text, entry)


def parse_html_text(text, entry="index.html"):
    parser = _ScanParser()
    parser.feed(text)
    parser.close()
    root_el = next(
        (el for el in parser.elements if "data-composition-id" in el["attrs"]),
        None,
    )
    if root_el is None:
        raise InputError(
            f"{entry} has no element with data-composition-id; is this a HyperFrames composition?"
        )
    attrs = root_el["attrs"]

    def num_attr(name, default=None):
        raw = attrs.get(name)
        if raw in (None, True, ""):
            return default
        try:
            return int(round(float(raw)))
        except (TypeError, ValueError):
            return default

    width = num_attr("data-width", 1920)
    height = num_attr("data-height", 1080)
    fps = num_attr("data-fps", 30)
    duration_s = None
    if attrs.get("data-duration") not in (None, True, ""):
        duration_s = float(attrs["data-duration"])
    elif attrs.get("data-duration-ms") not in (None, True, ""):
        duration_s = float(attrs["data-duration-ms"]) / 1000.0
    duration_ms = int(round(duration_s * 1000)) if duration_s is not None else None
    audio_src = None
    audio_attrs = {}
    for item in parser.audio:
        if item.get("src"):
            audio_src = item["src"]
            audio_attrs = item.get("attrs") or {}
            break
    audio_start_ms = 0
    audio_duration_ms = None
    try:
        if audio_attrs.get("data-start") not in (None, True, ""):
            audio_start_ms = parse_time(str(audio_attrs["data-start"]), field="audio data-start")
        if audio_attrs.get("data-duration") not in (None, True, ""):
            audio_duration_ms = parse_time(str(audio_attrs["data-duration"]), field="audio data-duration")
    except Exception:
        pass
    return {
        "text": text,
        "elements": parser.elements,
        "scripts": parser.scripts,
        "root": root_el,
        "width": width,
        "height": height,
        "fps": fps,
        "duration_ms": duration_ms,
        "duration_s": duration_s,
        "audio_src": audio_src,
        "audio_start_ms": audio_start_ms,
        "audio_duration_ms": audio_duration_ms,
        "composition_id": attrs.get("data-composition-id"),
    }


def _scene_from_element(el, index, duration_ms, next_start=None):
    attrs = el["attrs"]
    classes = str(attrs.get("class", "")).split()
    if "data-scene" not in attrs and "scene" not in classes:
        return None
    raw_start = attrs.get("data-start")
    if raw_start in (None, True, ""):
        return None
    start_ms = parse_time(str(raw_start), field="data-start")
    raw_end = attrs.get("data-end")
    raw_dur = attrs.get("data-duration")
    end_ms = None
    if raw_end not in (None, True, ""):
        end_ms = parse_time(str(raw_end), field="data-end")
    elif raw_dur not in (None, True, ""):
        end_ms = start_ms + parse_time(str(raw_dur), field="data-duration")
    elif next_start is not None:
        end_ms = next_start
    elif duration_ms is not None:
        end_ms = duration_ms
    if end_ms is None or end_ms <= start_ms:
        return None
    scene_id = attrs.get("data-scene") or attrs.get("id") or f"scene-{index + 1}"
    if scene_id is True:
        scene_id = attrs.get("id") or f"scene-{index + 1}"
    return {
        "id": str(scene_id),
        "label": str(attrs.get("data-label") or attrs.get("aria-label") or attrs.get("id") or scene_id),
        "selector": f"#{attrs['id']}" if attrs.get("id") else f'[data-scene="{scene_id}"]',
        "start_ms": start_ms,
        "end_ms": end_ms,
        "line": el["line"],
        "data_beat": attrs.get("data-beat"),
    }


def scan(root, entry):
    meta = parse_html_meta(root, entry)
    root_path = Path(root)
    elements = []
    for el in meta["elements"]:
        attrs = el["attrs"]
        elements.append({
            "tag": el["tag"],
            "id": attrs.get("id") if isinstance(attrs.get("id"), str) else None,
            "classes": str(attrs.get("class", "")).split() if attrs.get("class") not in (None, True) else [],
            "data_scene": attrs.get("data-scene") if isinstance(attrs.get("data-scene"), str) else None,
            "line": el["line"],
            "selector": (
                f"#{attrs['id']}" if isinstance(attrs.get("id"), str)
                else (f".{str(attrs.get('class')).split()[0]}" if attrs.get("class") not in (None, True) else el["tag"])
            ),
        })
    duration_ms = meta["duration_ms"]
    raw_scene_candidates = []
    for el in meta["elements"]:
        attrs = el["attrs"]
        classes = str(attrs.get("class", "")).split() if attrs.get("class") not in (None, True) else []
        if ("data-scene" not in attrs and "scene" not in classes):
            continue
        if attrs.get("data-start") in (None, True, ""):
            continue
        raw_scene_candidates.append((parse_time(str(attrs["data-start"]), field="data-start"), el))
    raw_scene_candidates.sort(key=lambda pair: (pair[0], pair[1]["line"]))
    scenes = []
    for i, (start_ms, el) in enumerate(raw_scene_candidates):
        next_start = None
        for later_start, _later_el in raw_scene_candidates[i + 1:]:
            if later_start > start_ms:
                next_start = later_start
                break
        scene = _scene_from_element(el, i, duration_ms, next_start=next_start)
        if scene:
            scenes.append(scene)
    if duration_ms is None and scenes:
        duration_ms = scenes[-1]["end_ms"]
    events = scan_scripts(meta["scripts"], meta["duration_s"])
    for event in events:
        event["file"] = entry
    return {
        "engine": "hyperframes",
        "entry": entry,
        "generated_at": now_iso(),
        "duration_ms": duration_ms,
        "canvas": {"width": meta["width"], "height": meta["height"], "fps": meta["fps"]},
        "composition_id": meta["composition_id"],
        "audio": (
            {
                "src": meta["audio_src"],
                "data_start_ms": int(meta.get("audio_start_ms") or 0),
                "data_duration_ms": meta.get("audio_duration_ms"),
            }
            if meta["audio_src"] else None
        ),
        "scenes": scenes,
        "events": events,
        "elements": elements,
        "warnings": [],
    }


def audio_relative_path(root, src):
    """Resolve an HTML audio src to a piece-relative file path, if local."""
    if not src:
        return None
    src = src.split("?")[0]
    if re.match(r"^[a-z]+://", src) or src.startswith("data:"):
        return None
    root = Path(root).resolve()
    candidate = (root / src.lstrip("/")).resolve() if src.startswith("/") else (root / src).resolve()
    if not str(candidate).startswith(str(root) + "/") and candidate != root:
        return None
    if candidate.is_file():
        return candidate.relative_to(root).as_posix()
    return None
