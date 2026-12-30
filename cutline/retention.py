"""Kallaway-style retention skill: static cadence/structure checks + frame QA.

The skill pack lives in `skills/cutline-retention/` (SKILL.md, tokens.json,
shot-grammar.md, rubric.md). A piece opts in with `cutline retention init`,
which writes `retention_skill` into `.cutline/state.json`. While active,
`check`, `visual check`, and `handoff` include these checks automatically.

Static checks read the composition HTML and GSAP timeline:
  structure_unmarked     a scene has no data-primitive anchor
  dead_air               gap between visual events > micro_event_gap_max_ms
  micro_too_fast         gap between visual events < micro_event_gap_min_ms
  scene_too_short        scene shorter than scene_hold_min_ms
  macro_reset_long       scene longer than macro_reset_max_ms (info)
  structural_ratio_low   fewer than 60% of events target marked primitives
  off_palette            palette match ratio below 0.8 (warning)
  slow_transition        declared transition longer than transition_max_ms (warning)
  skill_mismatch         SKILL.md frontmatter timing differs from tokens.json

Frame checks use stills only (never video):
  dead_air_frames        > 500 ms between changed frames
  empty_background       flat/near-empty frame with <= 2 text boxes
  low_contrast           text contrast below 4.5:1 (3.0:1 for >= 24 px tall)
  safe_margin            text box crosses the token safe margins
  text_overlap           two top-level text boxes overlap
  element_clipped        a text box leaves the composition canvas
"""

import copy
import json
import math
import os
import re
from html.parser import HTMLParser
from pathlib import Path

import numpy as np

from . import visual
from .adapters import hyperframes as hf
from .errors import CutlineError, InputError
from .model import now_iso
from .store import commit, write_json

VALID_PRIMITIVES = (
    "grid-card", "underline-wipe", "callout", "diagram-reveal",
    "annotated-shot", "diff", "kinetic-title", "badge",
)
TIMING_KEYS = (
    "micro_event_gap_max_ms", "micro_event_gap_min_ms", "scene_hold_min_ms",
    "macro_reset_min_ms", "macro_reset_max_ms", "structural_anchor_ratio_min",
)
SEVERITY_ORDER = {"error": 0, "warning": 1, "info": 2}
FRAME_CODES = ("dead_air_frames", "empty_background", "low_contrast", "safe_margin", "text_overlap", "element_clipped")

RETENTION_FIXES = {
    "structure_unmarked": "Add data-primitive=\"<name>\" (see shot-grammar.md) to at least one root element inside the scene.",
    "dead_air": "Add a visible micro event (pop, underline wipe, card reveal, badge, zoom pulse) inside the gap so events land every 150-500 ms.",
    "micro_too_fast": "Space unrelated visual events at least 150 ms apart; merge simultaneous pops or offset one by ~0.1-0.2 s.",
    "scene_too_short": "Hold the scene for at least 1500 ms (merge with a neighbour or move the cut).",
    "macro_reset_long": "Add a sub-layout reset or structural anchor mid-scene so the layout changes every 1.5-4 s.",
    "structural_ratio_low": "Mark the roots that animate as data-primitive elements or retarget GSAP calls at marked primitives so >= 60% of events are structural.",
    "off_palette": "Replace off-palette hex colours with tokens.json palette values (bg #0C0C10, card #F7F7F5, blue #1848F8, violet #B44BFF/#D858F8, cyan #58B8F8, danger #FF5C7A).",
    "slow_transition": "Shorten the declared transition to <= 400 ms (dip <= 300 ms) or use a hard cut.",
    "skill_mismatch": "Sync SKILL.md frontmatter timing values with tokens.json timing values.",
    "dead_air_frames": "Add a real visual change inside the gap (reveal, swap, underline, glow pulse with motion) so consecutive changed frames are <= 500 ms apart.",
    "empty_background": "Add stage texture (dot grid, vignette, glow, panel, cards) or content so the frame is not a flat empty field.",
    "low_contrast": "Raise text contrast (white #F7F7FA or muted #A7A7B4 on dark panels) or use a larger/bolder size.",
    "safe_margin": "Move the text box inside the token safe margins (left/right 72 px, top 54 px, bottom 72 px on 1080p).",
    "text_overlap": visual.VISUAL_FIXES["text_overlap"],
    "element_clipped": visual.VISUAL_FIXES["element_clipped"],
}


# ---------------------------------------------------------------------------
# Skill pack loading
# ---------------------------------------------------------------------------

def parse_frontmatter(text):
    """Parse the small YAML-ish frontmatter block at the top of SKILL.md."""
    text = (text or "").replace("\r\n", "\n")
    if not text.startswith("---"):
        return {}
    lines = text.split("\n")
    end = None
    for i in range(1, len(lines)):
        if lines[i].strip() == "---":
            end = i
            break
    if end is None:
        return {}
    meta = {}
    for line in lines[1:end]:
        line = line.strip()
        if not line or line.startswith("#") or ":" not in line:
            continue
        key, raw = line.split(":", 1)
        key = key.strip()
        raw = raw.strip().strip("\"'")
        if not key:
            continue
        if raw.lower() in ("true", "false"):
            value = raw.lower() == "true"
        else:
            try:
                value = int(raw)
            except ValueError:
                try:
                    value = float(raw)
                except ValueError:
                    value = raw
        meta[key] = value
    return meta


def _skill_candidates(project):
    root = Path(project.root).resolve()
    pkg_root = Path(__file__).resolve().parents[1]
    home = Path.home()
    candidates = []
    env = os.environ.get("CUTLINE_RETENTION_SKILL_DIR")
    if env:
        candidates.append(Path(env).expanduser())
    candidates.extend([
        root / "skills" / "cutline-retention",
        root / ".agents" / "skills" / "cutline-retention",
        home / ".agents" / "skills" / "cutline-retention",
        pkg_root / "skills" / "cutline-retention",
        Path.cwd() / "skills" / "cutline-retention",
    ])
    # De-duplicate while preserving order.
    out = []
    seen = set()
    for cand in candidates:
        key = str(cand)
        if key in seen:
            continue
        seen.add(key)
        out.append(cand)
    return out


def locate_skill_dir(project):
    """Find the cutline-retention skill folder (project-local first)."""
    for candidate in _skill_candidates(project):
        if (candidate / "SKILL.md").is_file() and (candidate / "tokens.json").is_file():
            return candidate
    looked = ", ".join(str(c) for c in _skill_candidates(project))
    raise InputError(
        "cutline-retention skill pack not found (expected SKILL.md + tokens.json). "
        f"Looked in: {looked}"
    )


def _rules_from(meta, tokens):
    timing = dict(tokens.get("timing") or {})
    for key in TIMING_KEYS:
        if key in meta:
            timing[key] = meta[key]
    qa = tokens.get("qa") or {}
    layout = tokens.get("layout") or {}
    motion = tokens.get("motion") or {}
    durations = motion.get("durations_ms") or {}
    return {
        "micro_event_gap_max_ms": int(timing.get("micro_event_gap_max_ms", 500)),
        "micro_event_gap_min_ms": int(timing.get("micro_event_gap_min_ms", 150)),
        "scene_hold_min_ms": int(timing.get("scene_hold_min_ms", 1500)),
        "macro_reset_min_ms": int(timing.get("macro_reset_min_ms", 1500)),
        "macro_reset_max_ms": int(timing.get("macro_reset_max_ms", 4000)),
        "structural_anchor_ratio_min": float(timing.get("structural_anchor_ratio_min", 0.6)),
        "transition_max_ms": int(durations.get("transition_max_ms", 400)),
        "frame_sample_ms": int(qa.get("frame_sample_ms", 250)),
        "max_frames": int(qa.get("max_frames", 240)),
        "luma_diff_min": float(qa.get("static_luma_diff", 0.55)),
        "pixel_delta_ratio_min": float(qa.get("static_pixel_ratio", 0.002)),
        "pixel_delta_threshold": float(qa.get("static_pixel_delta", 6)),
        "empty_coverage_min": 0.72,
        "empty_max_text_boxes": 2,
        "contrast_min": 4.5,
        "contrast_large_min": 3.0,
        "contrast_large_height_px": 24,
        "palette_match_distance": float(qa.get("palette_match_distance", 40)),
        "palette_min_match_ratio": float(qa.get("palette_min_match_ratio", 0.8)),
        "safe_margin": dict(layout.get("safe_margin_px") or {"left": 72, "right": 72, "top": 54, "bottom": 72}),
        "caption_slot": dict((layout.get("slots") or {}).get("caption") or {"x": 192, "y": 900, "w": 1536, "h": 96}),
        "palette": dict(tokens.get("palette") or {}),
    }


def load_bundle(project):
    """Load the skill pack for a project. Raises InputError when missing."""
    skill_dir = locate_skill_dir(project)
    skill_path = skill_dir / "SKILL.md"
    tokens_path = skill_dir / "tokens.json"
    try:
        skill_text = skill_path.read_text(encoding="utf-8")
    except OSError as exc:
        raise InputError(f"Cannot read {skill_path}: {exc}") from exc
    try:
        tokens = json.loads(tokens_path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise InputError(f"Cannot read {tokens_path}: {exc}") from exc
    except json.JSONDecodeError as exc:
        raise InputError(f"tokens.json is not valid JSON: {exc}") from exc
    if not isinstance(tokens, dict):
        raise InputError("tokens.json must contain an object")
    meta = parse_frontmatter(skill_text)
    rules = _rules_from(meta, tokens)
    return {
        "skill_dir": str(skill_dir),
        "skill_text": skill_text,
        "tokens": tokens,
        "rules": rules,
        "meta": meta,
    }


# ---------------------------------------------------------------------------
# State / activation
# ---------------------------------------------------------------------------

def is_active(project):
    """True when .cutline/state.json has a truthy retention_skill field."""
    try:
        state = project.load_state()
    except CutlineError:
        return False
    value = state.get("retention_skill")
    if isinstance(value, dict):
        return bool(value) and value.get("enabled", True) is not False
    return bool(value)


def init_skill(project, enabled=True):
    """Enable (default) or disable the retention skill on a piece."""
    if not enabled:
        def clear(state):
            state.pop("retention_skill", None)
            return state

        result = commit(project, "retention disable", state_mutator=clear)
        return {
            "active": False,
            "skill_dir": None,
            "rules": None,
            "revision": result.get("revision"),
            "state": result["state"],
        }
    bundle = load_bundle(project)
    info = {
        "name": bundle["meta"].get("name", "cutline-retention"),
        "version": bundle["meta"].get("version"),
        "skill_dir": bundle["skill_dir"],
        "tokens_version": bundle["tokens"].get("version"),
        "enabled": True,
        "enabled_at": now_iso(),
    }

    def enable(state):
        state["retention_skill"] = info
        return state

    result = commit(project, "retention init", state_mutator=enable)
    return {
        "active": True,
        "skill_dir": bundle["skill_dir"],
        "rules": bundle["rules"],
        "skill": bundle["meta"],
        "revision": result.get("revision"),
        "state": result["state"],
    }


# ---------------------------------------------------------------------------
# HTML markup scanning (primitives + scene spans + selector resolution)
# ---------------------------------------------------------------------------

VOID_TAGS = {
    "area", "base", "br", "col", "embed", "hr", "img", "input", "link",
    "meta", "param", "source", "track", "wbr",
}


def _normalize_primitive(value):
    if value is None or value is True:
        return ""
    return re.sub(r"[\s_]+", "-", str(value).strip().lower())


class _MarkupParser(HTMLParser):
    """Collect elements with line spans, ancestors, and data-primitive marks."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.elements = []
        self.scenes = []
        self.primitives = []
        self._stack = []

    def _record(self, tag, attrs, self_closing=False):
        line, _col = self.getpos()
        ad = {}
        for key, value in attrs:
            ad[key] = value if value is not None else True
        el = {
            "tag": tag.lower(),
            "attrs": ad,
            "line": line,
            "end_line": line,
            "id": ad.get("id") if isinstance(ad.get("id"), str) else None,
            "classes": str(ad.get("class", "")).split() if ad.get("class") not in (None, True) else [],
            "primitive_own": _normalize_primitive(ad.get("data-primitive")) if "data-primitive" in ad else "",
            "ancestor_primitives": [],
            "ancestor_ids": [],
            "ancestor_classes": [],
        }
        for ancestor in self._stack:
            if ancestor.get("primitive_own"):
                el["ancestor_primitives"].append(ancestor["primitive_own"])
            if ancestor.get("id"):
                el["ancestor_ids"].append(ancestor["id"])
            el["ancestor_classes"].extend(ancestor.get("classes") or [])
        self.elements.append(el)
        if el["primitive_own"]:
            self.primitives.append(el)
        classes = el["classes"]
        if ("data-scene" in ad or "scene" in classes) and ad.get("data-start") not in (None, True, ""):
            scene_id = ad.get("data-scene") or ad.get("id") or f"scene-{len(self.scenes) + 1}"
            el["scene_id"] = str(scene_id)
            self.scenes.append(el)
        if not self_closing and el["tag"] not in VOID_TAGS:
            self._stack.append(el)

    def handle_starttag(self, tag, attrs):
        self._record(tag, attrs, self_closing=False)

    def handle_startendtag(self, tag, attrs):
        self._record(tag, attrs, self_closing=True)

    def handle_endtag(self, tag):
        tag = tag.lower()
        line, _col = self.getpos()
        for i in range(len(self._stack) - 1, -1, -1):
            if self._stack[i]["tag"] == tag:
                for el in self._stack[i:]:
                    if el.get("end_line") is None or el["end_line"] == el["line"]:
                        el["end_line"] = line
                del self._stack[i:]
                break

    def finish(self):
        last_line = max((e["line"] for e in self.elements), default=1) + 1
        for el in self._stack:
            if el.get("end_line") is None or el["end_line"] == el["line"]:
                el["end_line"] = last_line
        self._stack = []

    def _has_primitive(self, el):
        for value in [el.get("primitive_own")] + list(el.get("ancestor_primitives") or []):
            if value in VALID_PRIMITIVES:
                return value
        return None

    def _match_simple(self, el, simple):
        simple = simple.strip()
        if not simple or simple == "*":
            return True
        # Drop pseudo-classes such as :nth-of-type(1) and :hover.
        simple = re.sub(r"::?[A-Za-z-]+(?:\([^)]*\))?", "", simple)
        # Attribute selectors [data-primitive="..."].
        for attr, value in re.findall(r"\[([A-Za-z0-9_-]+)(?:=[\"']?([^\"'\]]*)[\"']?)?\]", simple):
            actual = el["attrs"].get(attr)
            if attr not in el["attrs"]:
                return False
            if value and str(actual) != value:
                return False
        simple = re.sub(r"\[[^\]]*\]", "", simple)
        for ident in re.findall(r"#([A-Za-z0-9_-]+)", simple):
            if el.get("id") != ident:
                return False
        for cls in re.findall(r"\.([A-Za-z0-9_-]+)", simple):
            if cls not in (el.get("classes") or []):
                return False
        tag_match = re.match(r"^([A-Za-z][A-Za-z0-9-]*)", simple)
        if tag_match and tag_match.group(1).lower() != el["tag"]:
            return False
        return True

    def resolve_selector(self, selector):
        """Return the primitive key for a GSAP selector, or None."""
        if not selector:
            return None
        raw = str(selector).strip()
        # Handle comma-separated selector lists: structural if any part maps.
        for part in [p.strip() for p in raw.split(",") if p.strip()]:
            parts = [p for p in re.split(r"\s*>\s*|\s+", part) if p]
            if not parts:
                continue
            target_simple = parts[-1]
            constraints = parts[:-1]
            for el in self.elements:
                if not self._match_simple(el, target_simple):
                    continue
                ok = True
                for constraint in constraints:
                    ids = re.findall(r"#([A-Za-z0-9_-]+)", constraint)
                    classes = re.findall(r"\.([A-Za-z0-9_-]+)", constraint)
                    if ids and not any(i in (el.get("ancestor_ids") or []) or i == el.get("id") for i in ids):
                        ok = False
                        break
                    if classes and not any(c in (el.get("ancestor_classes") or []) or c in (el.get("classes") or []) for c in classes):
                        ok = False
                        break
                if not ok:
                    continue
                primitive = self._has_primitive(el)
                if primitive:
                    return primitive
        return None


def _scan_markup(html_text):
    parser = _MarkupParser()
    try:
        parser.feed(html_text or "")
        parser.close()
    except Exception:
        pass
    parser.finish()
    return parser


# ---------------------------------------------------------------------------
# GSAP timeline parsing (same helpers as the HyperFrames adapter, plus delay)
# ---------------------------------------------------------------------------

def _gsap_calls(scripts, root_duration_s):
    events = []
    for script in scripts:
        code = script.get("code") or ""
        start_line = script.get("start_line", 1)
        env = {"TOTAL": root_duration_s} if root_duration_s else {}
        for m in hf.NUMERIC_CONST_RE.finditer(code):
            env[m.group(1)] = float(m.group(2))
        # Also support comma-separated declarations: const S2 = 3, S3 = 6, S4 = 9;
        for decl in re.finditer(r"\b(?:const|let|var)\s+([^;\n]+)", code):
            for part in decl.group(1).split(","):
                pm = re.match(r"\s*([A-Za-z_$][\w$]*)\s*=\s*(-?\d+(?:\.\d+)?)\s*$", part)
                if pm:
                    env.setdefault(pm.group(1), float(pm.group(2)))
        if root_duration_s:
            env["TOTAL"] = root_duration_s
        tl_vars = set(m.group(1) for m in hf.TIMELINE_DECL_RE.finditer(code))
        tl_vars.add("tl")
        tl_vars.add("gsap")
        for m in hf.CALL_RE.finditer(code):
            var, method = m.group(1), m.group(2)
            if var not in tl_vars:
                continue
            open_index = m.end() - 1
            args, _close_index = hf._timeline_pos(code, open_index, env, start_line, script)
            if args is None or not args:
                continue
            raw_target = args[0].strip()
            selector = None
            if len(raw_target) >= 2 and raw_target[0] == raw_target[-1] and raw_target[0] in ("'", '"', "`"):
                selector = raw_target[1:-1]
            if not selector:
                continue
            vars_arg = args[2] if method == "fromTo" and len(args) > 2 else (args[1] if len(args) > 1 else "")
            position_arg = args[3] if method == "fromTo" and len(args) > 3 else (args[2] if len(args) > 2 else None)
            pos_s = hf._eval_numeric(position_arg, env) if position_arg is not None else None
            dur_match = re.search(r"\bduration\s*:\s*([^,}]+)", vars_arg or "")
            dur_s = hf._eval_numeric(dur_match.group(1), env) if dur_match else None
            delay_match = re.search(r"\bdelay\s*:\s*([^,}]+)", vars_arg or "")
            delay_s = hf._eval_numeric(delay_match.group(1), env) if delay_match else None
            start_ms = None
            if pos_s is not None or delay_s is not None:
                start_ms = int(round(((pos_s or 0.0) + (delay_s or 0.0)) * 1000))
            line = start_line + code[:m.start()].count("\n")
            events.append({
                "selector": selector,
                "method": method,
                "raw_position": position_arg,
                "raw_duration": dur_match.group(1).strip() if dur_match else None,
                "line": line,
                "code": f".{method}({selector!r})",
                "start_ms": start_ms,
                "duration_ms": int(round(dur_s * 1000)) if dur_s is not None else None,
                "delay_ms": int(round(delay_s * 1000)) if delay_s is not None else None,
            })
    return events


# ---------------------------------------------------------------------------
# Issue helpers
# ---------------------------------------------------------------------------

def _issue(code, severity, message, *, source="retention", time_ms=None, end_ms=None,
           items=None, box=None, refs=None, metrics=None, suffix=""):
    base = f"{code}:{suffix}" if suffix else code
    issue = {
        "id": base,
        "code": code,
        "severity": severity,
        "source": source,
        "message": message,
        "fix": RETENTION_FIXES.get(code, "Review this check with `cutline retention check`."),
    }
    if time_ms is not None:
        issue["time_ms"] = int(time_ms)
    if end_ms is not None:
        issue["end_ms"] = int(end_ms)
    if items:
        issue["items"] = list(items)
    if box is not None:
        issue["box"] = box
    if refs:
        issue["refs"] = refs
    if metrics:
        issue["metrics"] = metrics
    return issue


def _parse_hex(value):
    value = value.lstrip("#")
    if len(value) == 3:
        value = "".join(ch * 2 for ch in value)
    if len(value) == 8:
        value = value[:6]
    if len(value) != 6:
        return None
    try:
        return tuple(int(value[i:i + 2], 16) for i in (0, 2, 4))
    except ValueError:
        return None


_HEX_RE = re.compile(r"(?<![A-Za-z0-9_-])#([0-9a-fA-F]{8}|[0-9a-fA-F]{6}|[0-9a-fA-F]{3})(?![A-Za-z0-9_-])")


def _rgb_distance(a, b):
    return math.sqrt(sum((int(x) - int(y)) ** 2 for x, y in zip(a, b)))


# ---------------------------------------------------------------------------
# Static checks
# ---------------------------------------------------------------------------

def _static_details(project, bundle, data=None, state=None, index=None):
    data = data or project.load_project()
    state = state or project.load_state()
    index = index if index is not None else project.load_index(refresh=True)
    rules = bundle["rules"]
    tokens = bundle["tokens"]
    entry = data["entry"]
    entry_path = project.root / entry
    html_text = entry_path.read_text(encoding="utf-8", errors="replace") if entry_path.is_file() else ""
    markup = _scan_markup(html_text)
    issues = []

    duration_ms = data["canvas"]["duration_ms"]
    scenes = index.get("scenes") or []

    # ---- Parse GSAP events and mark structural ones ---------------------
    meta = hf.parse_html_text(html_text, entry) if html_text else {"scripts": []}
    raw_events = _gsap_calls(meta.get("scripts") or [], duration_ms / 1000.0)
    events = []
    for ev in raw_events:
        primitive = markup.resolve_selector(ev.get("selector"))
        item = dict(ev)
        item["primitive"] = primitive
        item["structural"] = primitive in VALID_PRIMITIVES
        item["file"] = entry
        events.append(item)
    events.sort(key=lambda e: (e.get("start_ms") is None, e.get("start_ms") or 0, e.get("line") or 0))

    # ---- Every scene must contain a marked primitive --------------------
    scene_spans = {}
    for sp in markup.scenes:
        scene_spans.setdefault(sp.get("scene_id"), sp)
    for i, scene in enumerate(scenes):
        sid = scene.get("id")
        span = scene_spans.get(sid) or (markup.scenes[i] if i < len(markup.scenes) else None)
        marked = False
        if span is not None:
            start_line, end_line = span["line"], span.get("end_line") or span["line"]
            for prim in markup.primitives:
                if prim["primitive_own"] in VALID_PRIMITIVES and start_line <= prim["line"] <= end_line:
                    marked = True
                    break
        if not marked:
            issues.append(_issue(
                "structure_unmarked", "error",
                f"Scene {sid} ({scene.get('label') or sid}) has no data-primitive structural anchor in its markup span.",
                time_ms=scene.get("start_ms"), items=[sid],
                refs=[{"file": entry, "line": scene.get("line"), "selector": scene.get("selector"), "label": f"scene {sid}"}],
                suffix=str(sid),
            ))

    # ---- Event cadence ---------------------------------------------------
    timed = [e for e in events if e.get("start_ms") is not None and 0 <= e["start_ms"] <= duration_ms]
    times = sorted(set(e["start_ms"] for e in timed))
    max_gap = int(rules["micro_event_gap_max_ms"])
    min_gap = int(rules["micro_event_gap_min_ms"])

    def gap_issue(code, severity, t0, t1, gap):
        issues.append(_issue(
            code, severity,
            f"Gap of {gap} ms between visual events at {t0} ms and {t1} ms "
            f"(limit {max_gap if code == 'dead_air' else min_gap} ms).",
            time_ms=t0, end_ms=t1, metrics={"gap_ms": gap},
            suffix=f"{t0}-{t1}",
        ))

    if not times:
        issues.append(_issue(
            "dead_air", "error",
            "No timed GSAP visual events were found in the composition.",
            time_ms=0, end_ms=duration_ms, metrics={"gap_ms": duration_ms},
            suffix=f"0-{duration_ms}",
        ))
    else:
        if times[0] > max_gap:
            gap_issue("dead_air", "error", 0, times[0], times[0])
        for t0, t1 in zip(times, times[1:]):
            gap = t1 - t0
            if gap > max_gap:
                gap_issue("dead_air", "error", t0, t1, gap)
            elif gap < min_gap:
                gap_issue("micro_too_fast", "warning", t0, t1, gap)
        if duration_ms - times[-1] > max_gap:
            gap_issue("dead_air", "error", times[-1], duration_ms, duration_ms - times[-1])

    # ---- Scene holds / macro resets -------------------------------------
    hold_min = int(rules["scene_hold_min_ms"])
    reset_max = int(rules["macro_reset_max_ms"])
    for scene in scenes:
        sid = scene.get("id")
        start, end = scene.get("start_ms"), scene.get("end_ms")
        if start is None or end is None:
            continue
        dur = int(end) - int(start)
        if dur < hold_min:
            issues.append(_issue(
                "scene_too_short", "error",
                f"Scene {sid} holds for {dur} ms, below the {hold_min} ms minimum.",
                time_ms=start, end_ms=end, items=[sid], metrics={"duration_ms": dur},
                suffix=str(sid),
            ))
        if dur > reset_max:
            issues.append(_issue(
                "macro_reset_long", "info",
                f"Scene {sid} runs {dur} ms without a macro reset (target {rules['macro_reset_min_ms']}-{reset_max} ms); add a structural anchor mid-scene.",
                time_ms=start, end_ms=end, items=[sid], metrics={"duration_ms": dur},
                suffix=str(sid),
            ))

    # ---- Structural ratio ------------------------------------------------
    total_events = len(events)
    structural_events = sum(1 for e in events if e["structural"])
    ratio = (structural_events / total_events) if total_events else 0.0
    ratio_min = float(rules["structural_anchor_ratio_min"])
    if total_events == 0 or ratio < ratio_min:
        issues.append(_issue(
            "structural_ratio_low", "error",
            f"Structural anchor ratio is {ratio:.2f} ({structural_events}/{total_events} events target data-primitive elements); "
            f"minimum is {ratio_min:.2f}.",
            metrics={"structural": structural_events, "total": total_events, "ratio": round(ratio, 3), "min": ratio_min},
        ))

    # ---- Palette ---------------------------------------------------------
    palette_hexes = []
    for value in (rules.get("palette") or {}).values():
        rgb = _parse_hex(str(value))
        if rgb:
            palette_hexes.append((value, rgb))
    max_distance = float(rules["palette_match_distance"])
    hex_values = _HEX_RE.findall(html_text or "")
    matched = 0
    unmatched = {}
    for raw_hex in hex_values:
        rgb = _parse_hex(raw_hex)
        if rgb is None:
            continue
        ok = any(_rgb_distance(rgb, pref) <= max_distance for _name, pref in palette_hexes)
        if ok:
            matched += 1
        else:
            key = "#" + raw_hex.upper() if len(raw_hex) != 3 else "#" + "".join(c * 2 for c in raw_hex.upper())
            unmatched[key] = unmatched.get(key, 0) + 1
    hex_total = matched + sum(unmatched.values())
    palette_ratio = (matched / hex_total) if hex_total else 1.0
    if hex_total and palette_ratio < float(rules["palette_min_match_ratio"]):
        top = sorted(unmatched.items(), key=lambda kv: (-kv[1], kv[0]))[:8]
        issues.append(_issue(
            "off_palette", "warning",
            f"Only {palette_ratio * 100:.0f}% of {hex_total} hex colours in {entry} match the token palette "
            f"(need {rules['palette_min_match_ratio'] * 100:.0f}% within distance {int(max_distance)}). "
            f"Off-palette: {', '.join(k for k, _ in top)}.",
            items=[k for k, _ in top], metrics={"ratio": round(palette_ratio, 3), "total": hex_total, "matched": matched,
                                                "unmatched": {k: v for k, v in top}},
        ))

    # ---- Slow transitions ------------------------------------------------
    transition_max = int(rules["transition_max_ms"])
    for tr in state.get("transitions") or []:
        dur = int(tr.get("duration_ms") or 0)
        if dur > transition_max:
            issues.append(_issue(
                "slow_transition", "warning",
                f"Transition {tr.get('id')} ({tr.get('kind')}) lasts {dur} ms; the maximum is {transition_max} ms.",
                time_ms=tr.get("at_ms"), items=[tr.get("id")], metrics={"duration_ms": dur, "max_ms": transition_max},
                suffix=str(tr.get("id")),
            ))

    # ---- Skill frontmatter vs tokens ------------------------------------
    mismatches = []
    tokens_timing = tokens.get("timing") or {}
    for key in TIMING_KEYS:
        if key not in bundle["meta"] or key not in tokens_timing:
            continue
        skill_val = bundle["meta"][key]
        token_val = tokens_timing[key]
        try:
            differs = abs(float(skill_val) - float(token_val)) > 1e-9
        except (TypeError, ValueError):
            differs = skill_val != token_val
        if differs:
            mismatches.append({"key": key, "skill": skill_val, "tokens": token_val})
    if mismatches:
        issues.append(_issue(
            "skill_mismatch", "warning",
            "SKILL.md frontmatter timing differs from tokens.json: " +
            ", ".join(f"{m['key']} skill={m['skill']} tokens={m['tokens']}" for m in mismatches) + ".",
            metrics={"mismatches": mismatches},
        ))

    metrics = {
        "scenes": len(scenes),
        "total_events": total_events,
        "structural_events": structural_events,
        "structural_ratio": round(ratio, 3),
        "event_times": len(times),
        "palette_ratio": round(palette_ratio, 3),
        "palette_hex_total": hex_total,
        "primitives": len([p for p in markup.primitives if p["primitive_own"] in VALID_PRIMITIVES]),
        "marked_scenes": len(scenes) - sum(1 for i in issues if i["code"] == "structure_unmarked"),
    }
    return issues, events, metrics


def static_checks(project, bundle=None):
    """Run static retention checks and return the list of issues."""
    bundle = bundle or load_bundle(project)
    issues, _events, _metrics = _static_details(project, bundle)
    return issues


# ---------------------------------------------------------------------------
# Frame checks
# ---------------------------------------------------------------------------

def _dominant_color_coverage(rgb):
    arr = np.asarray(rgb, dtype=np.float32)
    if arr.ndim != 3 or arr.shape[2] < 3:
        return 1.0
    q = np.clip((arr[:, :, :3] // 8).astype(np.int32), 0, 31)
    packed = q[:, :, 0] * 1024 + q[:, :, 1] * 32 + q[:, :, 2]
    counts = np.bincount(packed.ravel(), minlength=32768)
    return float(counts.max()) / float(packed.size)


def _relative_luminance(rgb):
    arr = np.asarray(rgb, dtype=np.float32) / 255.0
    lin = np.where(arr <= 0.03928, arr / 12.92, ((arr + 0.055) / 1.055) ** 2.4)
    return lin @ np.array([0.2126, 0.7152, 0.0722], dtype=np.float32)


def _box_contrast(rgb, box, width, height):
    """Estimate text/background contrast inside a normalized box."""
    sh, sw = rgb.shape[0], rgb.shape[1]
    try:
        x1, y1, x2, y2 = (float(v) for v in box)
    except (TypeError, ValueError):
        return None
    xi1 = max(0, min(sw - 1, int(math.floor(x1 * sw))))
    xi2 = max(xi1 + 1, min(sw, int(math.ceil(x2 * sw))))
    yi1 = max(0, min(sh - 1, int(math.floor(y1 * sh))))
    yi2 = max(yi1 + 1, min(sh, int(math.ceil(y2 * sh))))
    crop = rgb[yi1:yi2, xi1:xi2, :3]
    if crop.size == 0:
        return None
    luma = _relative_luminance(crop).ravel()
    lo = float(np.percentile(luma, 2))
    hi = float(np.percentile(luma, 98))
    if hi - lo < 0.01:
        return 1.0
    return (hi + 0.05) / (lo + 0.05)


def _sample_times(duration_ms, rules, at_ms=None):
    stride = max(1, int(rules["frame_sample_ms"]))
    if at_ms is not None:
        at_ms = max(0, min(int(at_ms), max(0, duration_ms - 1)))
        start = max(0, at_ms - 500)
        end = min(max(0, duration_ms - 1), at_ms + 500)
        times = list(range(start, end + 1, stride))
        if at_ms not in times:
            times.append(at_ms)
        if end not in times:
            times.append(end)
        return sorted(set(t for t in times if 0 <= t < duration_ms))
    times = list(range(0, duration_ms, stride))
    max_frames = max(2, int(rules.get("max_frames", 240)))
    if len(times) > max_frames:
        step = int(math.ceil(len(times) / max_frames))
        times = times[::step]
    return times


def _frame_checks(project, data, state, bundle, *, at_ms=None, timeout=300):
    rules = bundle["rules"]
    canvas = data["canvas"]
    width, height = canvas["width"], canvas["height"]
    duration_ms = canvas["duration_ms"]
    times = _sample_times(duration_ms, rules, at_ms=at_ms)
    if not times:
        return [], {"frames_checked": 0, "changed_frames": 0}, 0, []
    stills = visual.capture_stills(project, times, elements=True, timeout=timeout, sample_long_side=640)
    issues = []
    max_gap = int(rules["micro_event_gap_max_ms"])
    luma_min = float(rules["luma_diff_min"])
    pixel_ratio_min = float(rules["pixel_delta_ratio_min"])
    pixel_delta = float(rules["pixel_delta_threshold"])
    coverage_min = float(rules["empty_coverage_min"])
    empty_max_text = int(rules["empty_max_text_boxes"])
    margins = rules["safe_margin"]

    records = []
    prev_rgb = None
    prev_luma = None
    for fr in stills:
        rgb = fr["rgb"]
        stats = visual.frame_stats(rgb)
        if prev_rgb is None:
            luma_diff = 0.0
            pixel_ratio = 0.0
            changed = True
        else:
            luma_diff = visual.frame_diff_luma(prev_luma, stats["luma"])
            delta = np.max(np.abs(rgb - prev_rgb), axis=2)
            pixel_ratio = float(np.mean(delta > pixel_delta))
            changed = (luma_diff >= luma_min) or (pixel_ratio >= pixel_ratio_min)
        records.append({
            "time_ms": fr["time_ms"], "rgb": rgb, "stats": stats, "elements": fr.get("elements"),
            "luma_diff": round(luma_diff, 3), "pixel_ratio": round(pixel_ratio, 5), "changed": bool(changed),
        })
        prev_rgb = rgb
        prev_luma = stats["luma"]

    # ---- Dead air between changed frames --------------------------------
    changed_times = [r["time_ms"] for r in records if r["changed"]]
    if records:
        last = records[0]["time_ms"]
        max_observed_gap = 0
        for rec in records[1:]:
            if rec["changed"]:
                gap = rec["time_ms"] - last
                max_observed_gap = max(max_observed_gap, gap)
                if gap > max_gap:
                    issues.append(_issue(
                        "dead_air_frames", "error",
                        f"No visible frame change for {gap} ms between {last} ms and {rec['time_ms']} ms "
                        f"(limit {max_gap} ms at {rules['frame_sample_ms']} ms sampling).",
                        source="retention_frames", time_ms=last, end_ms=rec["time_ms"],
                        metrics={"gap_ms": gap, "limit_ms": max_gap}, suffix=f"{last}-{rec['time_ms']}",
                    ))
                last = rec["time_ms"]
        trailing = records[-1]["time_ms"] - last
        max_observed_gap = max(max_observed_gap, trailing)
        if trailing > max_gap:
            issues.append(_issue(
                "dead_air_frames", "error",
                f"No visible frame change for {trailing} ms from {last} ms to the end of the sampled window ({records[-1]['time_ms']} ms).",
                source="retention_frames", time_ms=last, end_ms=records[-1]["time_ms"],
                metrics={"gap_ms": trailing, "limit_ms": max_gap}, suffix=f"{last}-{records[-1]['time_ms']}",
            ))
    else:
        max_observed_gap = 0

    # ---- Empty background runs ------------------------------------------
    transitions = state.get("transitions") or []

    def _in_transition(t):
        for tr in transitions:
            at = int(tr.get("at_ms") or 0)
            if at <= t < at + int(tr.get("duration_ms") or 0):
                return True
        return False

    def _text_boxes(rec):
        els = rec.get("elements") or []
        count = 0
        for el in els:
            if el.get("kind") != "text":
                continue
            box = el.get("box")
            if isinstance(box, (list, tuple)) and len(box) == 4:
                count += 1
        return count

    empty_flags = []
    for rec in records:
        coverage = _dominant_color_coverage(rec["rgb"])
        boxes = _text_boxes(rec)
        rec["coverage"] = round(coverage, 3)
        rec["text_boxes"] = boxes
        rec["in_transition"] = _in_transition(rec["time_ms"])
        empty_flags.append(
            (not rec["in_transition"]) and (not rec["stats"]["has_content"])
            and coverage >= coverage_min and boxes <= empty_max_text
        )
    i = 0
    while i < len(records):
        if not empty_flags[i]:
            i += 1
            continue
        j = i
        while j + 1 < len(records) and empty_flags[j + 1]:
            j += 1
        run = records[i:j + 1]
        t0, t1 = run[0]["time_ms"], run[-1]["time_ms"]
        worst_cov = max(r["coverage"] for r in run)
        boxes = max(r["text_boxes"] for r in run)
        tone = run[0]["stats"]["tone"]
        issues.append(_issue(
            "empty_background", "error",
            f"Empty/flat {tone} frame run from {t0} ms to {t1} ms ({len(run)} sampled frame(s)): "
            f"no content, dominant colour covers {worst_cov * 100:.0f}%, {boxes} text box(es).",
            source="retention_frames", time_ms=t0, end_ms=t1,
            metrics={"frames": len(run), "coverage": worst_cov, "text_boxes": boxes, "tone": tone},
            suffix=f"{t0}-{t1}",
        ))
        i = j + 1

    # ---- Per-element checks: safe margin, contrast, layout --------------
    contrast_seen = {}
    margin_agg = {}
    layout_agg = {}
    scenes = project.load_index().get("scenes") or []
    for rec in records:
        elements = rec.get("elements")
        if not elements or rec.get("in_transition"):
            continue
        t = rec["time_ms"]
        scene = next((s for s in scenes if (s.get("start_ms") or 0) <= t < (s.get("end_ms") or 0)), None)
        scene_id = scene.get("id") if scene else None
        refs = visual._scene_refs(data, project.load_index(), [scene_id] if scene_id else [])
        layout_issues = visual.analyze_layout(elements, canvas, t, scene_id=scene_id, refs=refs)
        for li in layout_issues:
            code = li.get("code")
            items = tuple(li.get("items") or [])
            key = (code, items)
            agg = layout_agg.get(key)
            if agg is None:
                entry = dict(li)
                entry["source"] = "retention_frames"
                entry["id"] = f"{code}:{'|'.join(items)}"
                entry["metrics"] = {"frames": 1}
                layout_agg[key] = entry
            else:
                agg["metrics"]["frames"] += 1
        for el in elements:
            if el.get("kind") != "text":
                continue
            box = el.get("box")
            if not isinstance(box, (list, tuple)) or len(box) != 4:
                continue
            try:
                x1, y1, x2, y2 = (float(v) for v in box)
            except (TypeError, ValueError):
                continue
            if x2 <= x1 or y2 <= y1:
                continue
            selector = str(el.get("selector") or "")
            label = str(el.get("label") or "").strip()
            px_box = {"x": round(x1 * width, 1), "y": round(y1 * height, 1),
                      "w": round((x2 - x1) * width, 1), "h": round((y2 - y1) * height, 1)}
            box_h = (y2 - y1) * height
            # Safe margin (tokens layout.safe_margin_px).
            left_px, top_px = x1 * width, y1 * height
            right_px, bottom_px = (1.0 - x2) * width, (1.0 - y2) * height
            overflow = {
                "left": max(0.0, float(margins.get("left", 72)) - left_px),
                "right": max(0.0, float(margins.get("right", 72)) - right_px),
                "top": max(0.0, float(margins.get("top", 54)) - top_px),
                "bottom": max(0.0, float(margins.get("bottom", 72)) - bottom_px),
            }
            worst_edge = max(overflow, key=overflow.get)
            if overflow[worst_edge] > 1.5:
                agg = margin_agg.get(selector)
                if agg is None:
                    margin_agg[selector] = {
                        "first_ms": t, "frames": 1, "edge": worst_edge, "overflow_px": round(overflow[worst_edge], 1),
                        "box": {k: int(round(v)) for k, v in px_box.items()}, "label": label,
                    }
                else:
                    agg["frames"] += 1
                    if overflow[worst_edge] > agg["overflow_px"]:
                        agg["overflow_px"] = round(overflow[worst_edge], 1)
                        agg["edge"] = worst_edge
                        agg["first_ms"] = t
                        agg["box"] = {k: int(round(v)) for k, v in px_box.items()}
            # Contrast.
            ratio = _box_contrast(rec["rgb"], box, width, height)
            if ratio is None:
                continue
            threshold = float(rules["contrast_min"]) if box_h < float(rules["contrast_large_height_px"]) else float(rules["contrast_large_min"])
            seen = contrast_seen.get(selector)
            if seen is None:
                seen = {"frames": 0, "low": [], "label": label}
                contrast_seen[selector] = seen
            seen["frames"] += 1
            if label:
                seen["label"] = label
            if ratio < threshold - 0.05:
                seen["low"].append((t, ratio, threshold, round(box_h, 1)))

    # A single low-contrast sample on an element that is opaque and readable
    # on its other sampled frames is an entry/exit animation frame, not a
    # static contrast defect.
    contrast_agg = {}
    for selector, seen in contrast_seen.items():
        low = seen["low"]
        if not low:
            continue
        if len(low) == 1 and seen["frames"] > 1:
            continue
        worst_t, worst_ratio, worst_threshold, worst_height = min(low, key=lambda item: item[1])
        contrast_agg[selector] = {
            "min_ratio": worst_ratio, "threshold": worst_threshold, "height_px": worst_height,
            "frames": len(low), "worst_ms": worst_t, "label": seen["label"],
        }

    for selector, agg in margin_agg.items():
        issues.append(_issue(
            "safe_margin", "error",
            f"Text {selector} '{agg['label'][:40]}' crosses the {agg['edge']} safe margin by "
            f"{agg['overflow_px']} px at {agg['first_ms']} ms ({agg['frames']} sampled frame(s)).",
            source="retention_frames", time_ms=agg["first_ms"], items=[selector], box=agg["box"],
            metrics={"frames": agg["frames"], "edge": agg["edge"], "overflow_px": agg["overflow_px"]},
            suffix=selector,
        ))
    for selector, agg in contrast_agg.items():
        issues.append(_issue(
            "low_contrast", "error",
            f"Text {selector} '{agg['label'][:40]}' contrast is {agg['min_ratio']:.2f}:1 at {agg['worst_ms']} ms "
            f"(needs {agg['threshold']:.1f}:1 for {agg['height_px']:.0f} px text; {agg['frames']} sampled frame(s)).",
            source="retention_frames", time_ms=agg["worst_ms"], items=[selector],
            metrics={"min_ratio": round(agg["min_ratio"], 2), "threshold": agg["threshold"],
                     "height_px": agg["height_px"], "frames": agg["frames"]},
            suffix=selector,
        ))
    issues.extend(layout_agg.values())

    metrics = {
        "frames_checked": len(records),
        "changed_frames": len(changed_times),
        "max_changed_gap_ms": max_observed_gap,
        "empty_background_frames": sum(1 for f in empty_flags if f),
        "low_contrast_selectors": len(contrast_agg),
        "safe_margin_selectors": len(margin_agg),
    }
    return issues, metrics, len(records), times


# ---------------------------------------------------------------------------
# Full report + merging
# ---------------------------------------------------------------------------

def _normalize_issues(issues):
    out = []
    seen = set()
    for issue in issues:
        iid = issue.get("id")
        if iid in seen:
            continue
        seen.add(iid)
        out.append(issue)
    out.sort(key=lambda i: (
        i.get("time_ms") is None, i.get("time_ms") or 0,
        SEVERITY_ORDER.get(i.get("severity"), 9), i.get("code") or "", i.get("id") or "",
    ))
    return out


def _summarize(issues):
    summary = {
        "error": sum(1 for i in issues if i.get("severity") == "error"),
        "warning": sum(1 for i in issues if i.get("severity") == "warning"),
        "info": sum(1 for i in issues if i.get("severity") == "info"),
    }
    summary["total"] = len(issues)
    return summary


def run_retention(project, *, at_ms=None, save=True, timeout=300):
    """Run static retention checks plus still-frame QA and return a report."""
    bundle = load_bundle(project)
    data = project.load_project()
    state = project.load_state()
    static_issues, events, static_metrics = _static_details(project, bundle, data=data, state=state)
    frame_issues, frame_metrics, frames_checked, sample_times = _frame_checks(
        project, data, state, bundle, at_ms=at_ms, timeout=timeout,
    )
    issues = _normalize_issues(static_issues + frame_issues)
    summary = _summarize(issues)
    report = {
        "ok": summary["error"] == 0,
        "generated_at": now_iso(),
        "revision": state.get("revision"),
        "mode": "window" if at_ms is not None else "full",
        "at_ms": int(at_ms) if at_ms is not None else None,
        "skill_dir": bundle["skill_dir"],
        "skill": bundle["meta"],
        "rules": bundle["rules"],
        "frames_checked": frames_checked,
        "sample_times_ms": sample_times,
        "events": events,
        "metrics": {**static_metrics, **frame_metrics},
        "summary": summary,
        "issues": issues,
    }
    if save:
        write_json(project.meta / "retention.json", report)
    return report


def merge_issues(base_report, extra_issues, meta=None):
    """Merge extra issues into a report, dedupe by id, sort by time, recompute ok."""
    base = copy.deepcopy(base_report or {})
    issues = list(base.get("issues") or [])
    seen = {i.get("id") for i in issues if isinstance(i, dict)}
    for issue in extra_issues or []:
        if not isinstance(issue, dict):
            continue
        iid = issue.get("id")
        if iid in seen:
            continue
        seen.add(iid)
        issues.append(issue)
    issues = _normalize_issues(issues)
    summary = _summarize(issues)
    base["issues"] = issues
    base["summary"] = summary
    strict = bool(base.get("strict"))
    base["ok"] = summary["error"] == 0 and (not strict or summary["warning"] == 0)
    if meta:
        for key, value in meta.items():
            base[key] = value
    return base
