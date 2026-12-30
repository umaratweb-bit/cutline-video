"""Millisecond-precise timeline edits on HyperFrames HTML: cuts, scene timing,
plus state-level transitions.

`move_cut` edits the underlying code (scene data-start/data-end and the GSAP
scene-switch calls) and shifts the moved scene's own animations by the same
delta so the scene stays internally in sync. Everything goes through
`store.commit`, so every edit is hash-guarded and undoable.
"""

import re

from .adapters.hyperframes import NUMERIC_CONST_RE, TIMELINE_DECL_RE, _eval_numeric
from .errors import ConflictError, InputError, NotFoundError
from .store import commit
from .timecode import fmt_time

MIN_SCENE_MS = 300
CALL_RE = re.compile(r"\b([A-Za-z_$][\w$]*)\s*\.\s*(fromTo|to|from|set)\s*\(")
SCENE_ATTR_RE = re.compile(
    r"<[A-Za-z][^>]*\b(?:data-scene|id)\s*=\s*([\"']){id}\1[^>]*>"
)
SCRIPT_RE = re.compile(r"<script(?P<attrs>[^>]*)>(?P<code>.*?)</script>", re.S | re.I)
OPACITY_RE = re.compile(r"\b(?:autoAlpha|opacity)\s*:\s*(-?\d+(?:\.\d+)?)")


def fmt_seconds(ms):
    text = f"{int(ms) / 1000:.3f}".rstrip("0").rstrip(".")
    return text or "0"


# ---------------------------------------------------------------------------
# HTML / GSAP call scanner with exact character spans
# ---------------------------------------------------------------------------

def _split_args_spans(code, open_idx):
    """Split a call's argument list. Returns ([(text, start, end)], close_idx)."""
    depth = 0
    quote = None
    escape = False
    args = []
    arg_start = None
    i = open_idx
    n = len(code)

    def _push(start, end):
        while start < end and code[start].isspace():
            start += 1
        while end > start and code[end - 1].isspace():
            end -= 1
        if end > start:
            args.append((code[start:end], start, end))

    while i < n:
        ch = code[i]
        if quote:
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == quote:
                quote = None
        elif ch in ("'", '"', "`"):
            if depth == 1 and arg_start is None:
                arg_start = i
            quote = ch
        elif ch in "([{":
            if depth == 1 and arg_start is None:
                arg_start = i
            depth += 1
        elif ch in ")]}":
            depth -= 1
            if depth == 0:
                if arg_start is not None:
                    _push(arg_start, i)
                return args, i
        elif ch == "," and depth == 1:
            if arg_start is not None:
                _push(arg_start, i)
            arg_start = None
        elif depth == 1 and arg_start is None and not ch.isspace():
            arg_start = i
        i += 1
    return None, None


def scan_html_calls(text):
    """Return timeline calls in inline <script> blocks with absolute spans."""
    calls = []
    for script in SCRIPT_RE.finditer(text):
        if re.search(r"\bsrc\s*=", script.group("attrs") or ""):
            continue
        code = script.group("code")
        code_base = script.start("code")
        env = {}
        for m in NUMERIC_CONST_RE.finditer(code):
            env[m.group(1)] = float(m.group(2))
        tl_vars = {m.group(1) for m in TIMELINE_DECL_RE.finditer(code)}
        tl_vars.add("tl")
        for m in CALL_RE.finditer(code):
            var, method = m.group(1), m.group(2)
            if var not in tl_vars:
                continue
            open_idx = m.end() - 1
            args, close_idx = _split_args_spans(code, open_idx)
            if not args:
                continue
            raw_selector = args[0][0].strip()
            selector = None
            if len(raw_selector) >= 2 and raw_selector[0] == raw_selector[-1] and raw_selector[0] in ("'", '"', "`"):
                selector = raw_selector[1:-1]
            if not selector:
                continue
            vars_idx = 2 if method == "fromTo" and len(args) > 2 else (1 if len(args) > 1 else None)
            pos_idx = 3 if method == "fromTo" and len(args) > 3 else (2 if len(args) > 2 else None)
            vars_text, vars_span = (args[vars_idx][0], (args[vars_idx][1], args[vars_idx][2])) if vars_idx is not None and vars_idx < len(args) else ("", None)
            pos_text, pos_span = (args[pos_idx][0], (args[pos_idx][1], args[pos_idx][2])) if pos_idx is not None and pos_idx < len(args) else (None, None)
            pos_s = _eval_numeric(pos_text, env) if pos_text is not None else None
            time_ms = int(round(pos_s * 1000)) if pos_s is not None else None
            op = OPACITY_RE.search(vars_text or "")
            opacity = float(op.group(1)) if op else None
            line = text.count("\n", 0, code_base + m.start()) + 1
            calls.append({
                "method": method,
                "selector": selector,
                "vars": vars_text,
                "opacity": opacity,
                "position_text": pos_text,
                "time_ms": time_ms,
                "line": line,
                "pos_span": (code_base + pos_span[0], code_base + pos_span[1]) if pos_span else None,
                "call_span": (code_base + m.start(), code_base + close_idx + 1) if close_idx is not None else None,
            })
    return calls


def _tag_span(text, scene_id):
    if not scene_id:
        return None
    pattern = re.compile(
        r"<[A-Za-z][^>]*\b(?:data-scene|id)\s*=\s*([\"'])" + re.escape(str(scene_id)) + r"\1[^>]*>"
    )
    m = pattern.search(text)
    return (m.start(), m.end()) if m else None


def _set_attr(tag, name, value):
    pattern = re.compile(r"(\b" + re.escape(name) + r"\s*=\s*)([\"'])(.*?)\2")
    if pattern.search(tag):
        return pattern.sub(lambda m: f"{m.group(1)}{m.group(2)}{value}{m.group(2)}", tag, count=1)
    return None


def _scene_tag_span(text, scene_id):
    m = re.search(r"<section\b[^>]*\bdata-scene\s*=\s*([\"'])" + re.escape(scene_id) + r"\1[^>]*>", text)
    if m:
        return m.start(), m.end()
    m = re.search(r"<section\b[^>]*\bid\s*=\s*([\"'])" + re.escape(scene_id) + r"\1[^>]*>", text)
    if m:
        return m.start(), m.end()
    return _tag_span(text, scene_id)


def _apply_replacements(text, replacements):
    for start, end, new in sorted(replacements, key=lambda r: r[0], reverse=True):
        text = text[:start] + new + text[end:]
    return text


# ---------------------------------------------------------------------------
# Cut editing
# ---------------------------------------------------------------------------

def _scene_switch_match(call, scene_id, scene_selector, old_start_ms, opacity):
    if call["method"] not in ("set", "to"):
        return False
    if call["selector"] not in (f"#{scene_id}", scene_selector):
        return False
    if call["opacity"] is None or abs(call["opacity"] - opacity) > 1e-6:
        return False
    return call["time_ms"] is not None and abs(call["time_ms"] - old_start_ms) <= 2


def plan_cut(project, scene_id, new_start_ms):
    """Compute the code edit for moving the cut before `scene_id`. No writes."""
    data = project.load_project()
    if data["engine"] != "hyperframes":
        raise InputError("Scene cut edits are implemented for HyperFrames HTML pieces only.", code="unsupported_engine")
    from .adapters import hyperframes
    index = hyperframes.scan(project.root, data["entry"])
    scenes = sorted(index.get("scenes") or [], key=lambda s: (s.get("start_ms") or 0, s.get("line") or 0))
    if not scenes:
        raise InputError("No timed scenes were indexed. Add data-scene/data-start to scenes before cutting.")
    scene = next((s for s in scenes if s["id"] == scene_id or s.get("selector") == scene_id or scene_id in (f"#{s['id']}",)), None)
    if scene is None:
        raise NotFoundError(f"Scene not found: {scene_id}. Scenes: {', '.join(s['id'] for s in scenes)}", code="scene_not_found")
    pos = scenes.index(scene)
    if pos == 0:
        raise InputError(f"Scene {scene['id']} is the first scene; its start is fixed at 0. Cut a later scene instead.")
    prev = scenes[pos - 1]
    nxt = scenes[pos + 1] if pos + 1 < len(scenes) else None
    old_start = int(scene["start_ms"])
    next_start = int(nxt["start_ms"]) if nxt else int(data["canvas"]["duration_ms"])
    new_start = int(new_start_ms)
    duration_ms = int(data["canvas"]["duration_ms"])
    if new_start < 0 or new_start > duration_ms:
        raise InputError(f"New cut {new_start} ms is outside the composition (0..{duration_ms} ms).")
    earliest = int(prev["start_ms"]) + MIN_SCENE_MS
    latest = next_start - MIN_SCENE_MS
    if new_start < earliest:
        raise InputError(
            f"Cut {new_start} ms would leave scene {prev['id']} shorter than {MIN_SCENE_MS} ms "
            f"(earliest allowed: {earliest} ms)."
        )
    if new_start > latest:
        raise InputError(
            f"Cut {new_start} ms would leave scene {scene['id']} shorter than {MIN_SCENE_MS} ms "
            f"(latest allowed: {latest} ms, next cut {fmt_time(next_start, digits=3)})."
        )
    delta = new_start - old_start
    entry = data["entry"]
    text = (project.root / entry).read_text(encoding="utf-8")
    if delta == 0:
        return {
            "changed": False, "scene": scene["id"], "outgoing": prev["id"], "from_ms": old_start, "to_ms": new_start,
            "delta_ms": 0, "next_cut_ms": next_start, "shifted_animations": [], "switches_updated": 0,
            "warnings": [], "files": {},
        }

    calls = scan_html_calls(text)
    replacements = []
    warnings = []
    shifted = []
    switches_updated = 0
    new_sec = fmt_seconds(new_start)
    delta_expr = f"{delta / 1000:+.3f}"
    incoming_matched = False
    outgoing_matched = False
    scene_prefix = f"#{scene['id']}"
    scene_attr_prefix = f'[data-scene="{scene["id"]}"]'

    for call in calls:
        selector = call["selector"]
        if _scene_switch_match(call, scene["id"], scene.get("selector"), old_start, 1.0):
            if call["pos_span"]:
                replacements.append((call["pos_span"][0], call["pos_span"][1], new_sec))
                switches_updated += 1
                incoming_matched = True
            continue
        if _scene_switch_match(call, prev["id"], prev.get("selector"), old_start, 0.0):
            if call["pos_span"]:
                replacements.append((call["pos_span"][0], call["pos_span"][1], new_sec))
                switches_updated += 1
                outgoing_matched = True
            continue
        # Owned by the moved scene (child selectors): shift animations by delta.
        owned = selector == scene_prefix or selector.startswith(scene_prefix + " ") or selector.startswith(scene_prefix + ".") \
            or selector.startswith(scene_prefix + "[") or selector.startswith(scene_prefix + ":") or selector.startswith(scene_prefix + "-") \
            or selector.startswith(scene_attr_prefix)
        bare = selector in (scene_prefix, f'[data-scene="{scene["id"]}"]')
        if owned and not bare and call["time_ms"] is not None and call["pos_span"] and call["position_text"]:
            pos_text = call["position_text"]
            new_expr = f"({pos_text}) + ({delta_expr})"
            replacements.append((call["pos_span"][0], call["pos_span"][1], new_expr))
            shifted.append({
                "selector": selector, "method": call["method"], "line": call["line"],
                "old_ms": call["time_ms"], "new_ms": call["time_ms"] + delta,
            })

    if not incoming_matched and not outgoing_matched:
        warnings.append(
            f"No GSAP scene-switch calls matched '#{scene['id']}' / '#{prev['id']}' at {old_start} ms. "
            "Only data-start/data-end attributes were updated; verify the cut visually."
        )
    elif not incoming_matched or not outgoing_matched:
        warnings.append(
            f"Only one side of the scene switch matched (#{prev['id']}->{scene['id']}). "
            "One of the two tl.set calls may use a different constant or method."
        )

    # Scene tag attributes (one combined replacement per tag).
    scene_tag = _scene_tag_span(text, scene["id"])
    if scene_tag:
        tag = text[scene_tag[0]:scene_tag[1]]
        updated = _set_attr(tag, "data-start", new_sec)
        if updated is None:
            warnings.append(f"Scene {scene['id']} tag has no data-start attribute to update.")
        else:
            # Keep an explicit scene data-end fixed; if the scene declares
            # data-duration, adjust it so the next cut boundary stays put.
            if re.search(r"\bdata-duration\s*=", updated):
                new_dur_s = fmt_seconds(int(scene["end_ms"]) - new_start)
                updated = _set_attr(updated, "data-duration", new_dur_s) or updated
            replacements.append((scene_tag[0], scene_tag[1], updated))
    prev_tag = _scene_tag_span(text, prev["id"])
    if prev_tag:
        tag = text[prev_tag[0]:prev_tag[1]]
        if re.search(r"\bdata-end\s*=", tag):
            updated = _set_attr(tag, "data-end", new_sec)
            if updated:
                replacements.append((prev_tag[0], prev_tag[1], updated))
        elif re.search(r"\bdata-duration\s*=", tag):
            dur_s = fmt_seconds(new_start - int(prev["start_ms"]))
            updated = _set_attr(tag, "data-duration", dur_s)
            if updated:
                replacements.append((prev_tag[0], prev_tag[1], updated))

    new_text = _apply_replacements(text, replacements)
    return {
        "changed": True, "scene": scene["id"], "outgoing": prev["id"], "from_ms": old_start, "to_ms": new_start,
        "delta_ms": delta, "next_cut_ms": next_start, "prev_start_ms": int(prev["start_ms"]),
        "shifted_animations": shifted, "switches_updated": switches_updated, "warnings": warnings,
        "files": {entry: new_text.encode("utf-8")},
    }


def move_cut(project, scene_id, new_start_ms, *, dry_run=False):
    plan = plan_cut(project, scene_id, new_start_ms)
    if dry_run or not plan["changed"]:
        out = {k: v for k, v in plan.items() if k != "files"}
        out.update({"dry_run": bool(dry_run), "revision": None, "files_changed": sorted(plan["files"])})
        return out
    entry = project.load_project()["entry"]
    files = plan["files"]
    old_start, new_start = plan["from_ms"], plan["to_ms"]
    moved_tr = []

    def state_mutator(state):
        for tr in state.get("transitions") or []:
            if abs(int(tr.get("at_ms", -10**9)) - old_start) <= 40 and (tr.get("scene") in (None, plan["scene"])):
                tr["at_ms"] = new_start
                moved_tr.append(tr["id"])
        return state

    def file_mutator(_project):
        return files

    result = commit(project, f"cut {plan['scene']} {old_start}->{new_start}ms", state_mutator=state_mutator, file_mutator=file_mutator)
    return {
        **{k: v for k, v in plan.items() if k != "files"},
        "dry_run": False, "revision": result.get("revision"), "files": result.get("files", []),
        "moved_transitions": moved_tr, "entry": entry,
    }


# ---------------------------------------------------------------------------
# State-level transitions (rendered by the managed layer runtime)
# ---------------------------------------------------------------------------

TRANSITION_KINDS = ("fade", "dip", "slide")
MIN_TRANSITION_MS = 80
MAX_TRANSITION_MS = 5000


def _transition_index(state):
    return state.setdefault("transitions", [])


def next_transition_id(state):
    used = {str(t.get("id")) for t in state.get("transitions") or []}
    n = 1
    while f"tr-{n}" in used:
        n += 1
    return f"tr-{n}"


def validate_transition_fields(kind, duration_ms):
    if kind not in TRANSITION_KINDS:
        raise InputError(f"Transition kind must be one of: {', '.join(TRANSITION_KINDS)}")
    if not isinstance(duration_ms, int) or isinstance(duration_ms, bool):
        raise InputError("Transition duration_ms must be an integer")
    if duration_ms < MIN_TRANSITION_MS or duration_ms > MAX_TRANSITION_MS:
        raise InputError(f"Transition duration must be between {MIN_TRANSITION_MS} and {MAX_TRANSITION_MS} ms")


def add_transition(state, project_data, index, *, scene, kind="fade", duration_ms=500, from_scene=None):
    scene_id = str(scene).lstrip("#")
    scenes = sorted(index.get("scenes") or [], key=lambda s: (s.get("start_ms") or 0, s.get("line") or 0))
    target = next((s for s in scenes if s["id"] == scene_id), None)
    if target is None:
        raise NotFoundError(f"Scene not found: {scene}. Scenes: {', '.join(s['id'] for s in scenes)}", code="scene_not_found")
    pos = scenes.index(target)
    if pos == 0:
        raise InputError("Scene {0} is the first scene; transitions attach to a cut before a later scene.".format(scene_id))
    prev = scenes[pos - 1]
    validate_transition_fields(kind, int(duration_ms))
    at_ms = int(target["start_ms"])
    next_start = int(scenes[pos + 1]["start_ms"]) if pos + 1 < len(scenes) else int(project_data["canvas"]["duration_ms"])
    max_len = min(next_start - at_ms, at_ms - int(prev["start_ms"]))
    if int(duration_ms) > max_len:
        raise InputError(
            f"Transition {duration_ms} ms is longer than the shorter adjacent scene ({max_len} ms). "
            f"Use at most {max_len} ms."
        )
    for existing in state.get("transitions") or []:
        if abs(int(existing.get("at_ms", -10**9)) - at_ms) <= 40:
            raise ConflictError(
                f"Cut {at_ms} ms already has transition {existing['id']}. Update or remove it first.",
                details={"transition": existing},
            )
    transition = {
        "id": next_transition_id(state),
        "scene": scene_id,
        "from_scene": str(from_scene).lstrip("#") if from_scene else prev["id"],
        "kind": kind,
        "at_ms": at_ms,
        "duration_ms": int(duration_ms),
    }
    state.setdefault("transitions", []).append(transition)
    state["transitions"].sort(key=lambda t: (t["at_ms"], t["id"]))
    return transition


def get_transition(state, transition_id):
    for tr in state.get("transitions") or []:
        if tr["id"] == transition_id:
            return tr
    raise NotFoundError(f"Transition not found: {transition_id}", code="transition_not_found")


def update_transition(state, transition_id, *, kind=None, duration_ms=None, at_ms=None, from_scene=None, scene=None):
    tr = get_transition(state, transition_id)
    new = dict(tr)
    if kind is not None:
        new["kind"] = kind
    if duration_ms is not None:
        new["duration_ms"] = int(duration_ms)
    if at_ms is not None:
        new["at_ms"] = int(at_ms)
    if from_scene is not None:
        new["from_scene"] = str(from_scene).lstrip("#")
    if scene is not None:
        new["scene"] = str(scene).lstrip("#")
    validate_transition_fields(new["kind"], new["duration_ms"])
    if new["at_ms"] < 0:
        raise InputError("Transition at_ms cannot be negative")
    if new["at_ms"] + new["duration_ms"] > int(state.get("_duration_ms", 10**12)) and "_duration_ms" in state:
        raise InputError("Transition ends past the composition duration")
    tr.clear()
    tr.update(new)
    state["transitions"].sort(key=lambda t: (t["at_ms"], t["id"]))
    return tr


def remove_transition(state, transition_id):
    tr = get_transition(state, transition_id)
    state["transitions"] = [t for t in state.get("transitions") or [] if t["id"] != transition_id]
    return tr
