"""Managed layer generator for HyperFrames (marker blocks) and Remotion (JSX file).

Only bytes inside Cutline markers are rewritten in HyperFrames HTML. Anything
outside the markers is preserved byte-for-byte, and undo works from backups.
"""

import hashlib
import html
import json
import re
from pathlib import Path

from .errors import ConflictError, StateError
from .geometry import caption_layout, overlay_size
from .timecode import fmt_time

STYLES_BEGIN = "<!-- cutline:begin styles -->"
STYLES_END = "<!-- cutline:end styles -->"
LAYER_BEGIN = "<!-- cutline:begin layer -->"
LAYER_END = "<!-- cutline:end layer -->"

STYLES_RE = re.compile(re.escape(STYLES_BEGIN) + r".*?" + re.escape(STYLES_END), re.S)
LAYER_RE = re.compile(re.escape(LAYER_BEGIN) + r".*?" + re.escape(LAYER_END), re.S)


def _esc(value):
    return html.escape(str(value), quote=True)


def _json_for_script(value):
    return (
        json.dumps(value, ensure_ascii=False, separators=(",", ":"))
        .replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
    )


def managed_items(project, state):
    """Timing/geometry data for captions and overlays (no rendering)."""
    items = []
    if state["captions"].get("enabled", True):
        for cue in sorted(state["captions"].get("cues", []), key=lambda c: c["start_ms"]):
            layout = caption_layout(project, state, cue)
            items.append({
                "id": cue["id"],
                "kind": "caption",
                "text": cue.get("text", ""),
                "lines": layout["lines"],
                "box": layout["box"],
                "start_ms": cue["start_ms"],
                "end_ms": cue["end_ms"],
                "style_name": None,
                "style": layout["style"],
                "animation": cue.get("animation"),
            })
    for ov in sorted(state.get("overlays", []), key=lambda o: o["start_ms"]):
        _, _, lines, style = overlay_size(project, state, ov.get("text", ""), ov.get("style", "popup"))
        items.append({
            "id": ov["id"],
            "kind": "overlay",
            "text": ov.get("text", ""),
            "lines": lines,
            "box": ov["box"],
            "start_ms": ov["start_ms"],
            "end_ms": ov["end_ms"],
            "style_name": ov.get("style", "popup"),
            "style": style,
            "animation": ov.get("animation"),
        })
    return items


def _inline_style(item, kind):
    b = item["box"]
    s = item["style"]
    parts = [
        f"left:{int(b['x'])}px",
        f"top:{int(b['y'])}px",
        f"width:{int(b['w'])}px",
        f"height:{int(b['h'])}px",
        f"background:{s.get('background', '#111')}",
        f"color:{s.get('color', '#fff')}",
        f"border:{s.get('border', '0')}",
        f"border-radius:{int(s.get('radius', 12))}px",
        f"font-size:{s.get('font_size', 36)}px",
        f"font-weight:{s.get('font_weight', 800)}",
        f"line-height:{s.get('line_height', 1.22)}",
        f"padding:{int(s.get('padding_y', 14))}px {int(s.get('padding_x', 24))}px",
        f"letter-spacing:{s.get('letter_spacing', '0em')}",
    ]
    return ";".join(parts)


def _hf_css():
    return """<style id="cutline-styles">
#cutline-layer{position:absolute;inset:0;z-index:2147483000;pointer-events:none;overflow:hidden;font-family:"Inter","Helvetica Neue",Arial,sans-serif;-webkit-font-smoothing:antialiased;text-rendering:optimizeLegibility}
#cutline-layer .cl-item{position:absolute;box-sizing:border-box;display:flex;align-items:center;justify-content:center;text-align:center;opacity:0;visibility:hidden;pointer-events:none;white-space:nowrap;margin:0}
#cutline-layer .cl-item.cl-on{opacity:1;visibility:visible}
#cutline-layer .cl-lines{display:block;width:100%}
#cutline-layer .cl-caption{box-shadow:0 12px 34px rgba(0,0,0,0.28)}
#cutline-layer .cl-overlay{box-shadow:0 16px 40px rgba(20,20,19,0.24)}
</style>"""


def _hf_markup(project, state):
    items = managed_items(project, state)
    if not items:
        return "", []
    rows = []
    timings = []
    for item in items:
        kind_class = "cl-caption" if item["kind"] == "caption" else "cl-overlay cl-style-" + re.sub(r"[^a-zA-Z0-9_-]", "-", str(item["style_name"]))
        lines_html = "<br>".join(_esc(line) for line in item["lines"])
        rows.append(
            f'<div class="cl-item {kind_class}" data-cl-kind="{item["kind"]}" data-cl-id="{_esc(item["id"])}" '
            f'style="{_inline_style(item, item["kind"])}"><div class="cl-lines">{lines_html}</div></div>'
        )
        timings.append({"id": item["id"], "start_ms": item["start_ms"], "end_ms": item["end_ms"], "animation": item.get("animation")})
    markup = (
        '<div id="cutline-layer" aria-hidden="true">\n  '
        + "\n  ".join(rows)
        + "\n</div>"
    )
    return markup, timings


def _hf_runtime(timings, duration_ms, transitions=None):
    data = _json_for_script({
        "duration_ms": int(duration_ms),
        "items": timings,
        "transitions": list(transitions or []),
    })
    return """<script id="cutline-runtime">
(function () {
  var DATA = __DATA__;
  var layer = document.getElementById("cutline-layer");
  if (!layer) return;
  var nodes = Array.prototype.slice.call(layer.querySelectorAll("[data-cl-id]"));
  var indexed = nodes.map(function (el) {
    var id = el.getAttribute("data-cl-id");
    var timing = DATA.items.filter(function (t) { return t.id === id; })[0];
    return { el: el, timing: timing || { start_ms: 0, end_ms: 0 } };
  });
  var dip = null;
  var touched = [];
  var PROPS = ["opacity", "visibility", "transform", "z-index"];
  function ensureDip() {
    if (dip) return dip;
    dip = document.createElement("div");
    dip.id = "cutline-dip";
    dip.style.cssText = "position:fixed;inset:0;z-index:2147482999;pointer-events:none;opacity:0;display:none;background:#0e0e0d";
    document.body.appendChild(dip);
    return dip;
  }
  function sceneEl(id) {
    if (!id) return null;
    return document.getElementById(id) || document.querySelector('[data-scene="' + id + '"]');
  }
  function touch(el) {
    if (!el) return null;
    for (var i = 0; i < touched.length; i++) if (touched[i].el === el) return el;
    var saved = {};
    for (var j = 0; j < PROPS.length; j++) {
      saved[PROPS[j]] = [el.style.getPropertyValue(PROPS[j]), el.style.getPropertyPriority(PROPS[j])];
    }
    touched.push({ el: el, saved: saved });
    return el;
  }
  function clearOverrides() {
    for (var i = 0; i < touched.length; i++) {
      var rec = touched[i];
      for (var j = 0; j < PROPS.length; j++) {
        var prop = PROPS[j];
        var pair = rec.saved[prop];
        if (pair[0]) rec.el.style.setProperty(prop, pair[0], pair[1]);
        else rec.el.style.removeProperty(prop);
      }
    }
    touched = [];
    if (dip) dip.style.display = "none";
  }
  function ease(p) { p = Math.max(0, Math.min(1, p)); return p * p * (3 - 2 * p); }
  function setp(el, prop, value) { el.style.setProperty(prop, value, "important"); }
  function applyTransitions(ms) {
    var active = null;
    for (var i = 0; i < DATA.transitions.length; i++) {
      var tr = DATA.transitions[i];
      if (ms >= tr.at_ms && ms < tr.at_ms + tr.duration_ms) { active = tr; break; }
    }
    if (!active) { if (touched.length) clearOverrides(); return; }
    var p = (ms - active.at_ms) / active.duration_ms;
    var e = ease(p);
    var outEl = touch(sceneEl(active.from_scene));
    var inEl = touch(sceneEl(active.scene));
    var d = ensureDip();
    if (active.kind === "dip") {
      d.style.display = "block";
      d.style.opacity = String(0.999 * (1 - Math.abs(2 * p - 1)));
      if (outEl) {
        if (p < 0.5) {
          setp(outEl, "visibility", "visible");
          setp(outEl, "opacity", String(1 - 2 * p));
          outEl.style.removeProperty("transform");
        } else {
          setp(outEl, "visibility", "hidden");
          setp(outEl, "opacity", "0");
        }
      }
      if (inEl) {
        setp(inEl, "visibility", p >= 0.5 ? "visible" : "hidden");
        setp(inEl, "opacity", p >= 0.5 ? String(Math.min(1, 2 * p - 1)) : "0");
        inEl.style.removeProperty("transform");
      }
    } else if (active.kind === "slide") {
      d.style.display = "none";
      if (outEl) {
        setp(outEl, "visibility", "visible");
        setp(outEl, "opacity", "1");
        setp(outEl, "transform", "translateX(" + (-e * 100).toFixed(3) + "%)");
        setp(outEl, "z-index", "1");
      }
      if (inEl) {
        setp(inEl, "visibility", "visible");
        setp(inEl, "opacity", "1");
        setp(inEl, "transform", "translateX(" + ((1 - e) * 100).toFixed(3) + "%)");
        setp(inEl, "z-index", "2");
      }
    } else {
      d.style.display = "none";
      if (outEl) {
        setp(outEl, "visibility", "visible");
        setp(outEl, "opacity", String(1 - e));
        outEl.style.removeProperty("transform");
      }
      if (inEl) {
        setp(inEl, "visibility", "visible");
        setp(inEl, "opacity", String(e));
        setp(inEl, "transform", "none");
      }
    }
  }
  function applyItem(item, ms) {
    var timing = item.timing;
    var anim = timing.animation || null;
    var on = ms >= timing.start_ms && ms < timing.end_ms;
    item.el.classList.toggle("cl-on", on);
    if (!anim || !on) {
      item.el.style.removeProperty("opacity");
      item.el.style.removeProperty("transform");
      return;
    }
    var preset = anim.preset || "fade";
    var inMs = Math.max(0, anim.in_ms || 0);
    var outMs = Math.max(0, anim.out_ms || 0);
    var op = 1, tx = 0, ty = 0, scale = 1;
    if (inMs > 0) {
      var local = ms - timing.start_ms;
      if (local < inMs) {
        var q = ease(local / inMs);
        op *= q;
        if (preset === "fade-up") ty = (1 - q) * 24;
        else if (preset === "slide-left") tx = (1 - q) * 48;
        else if (preset === "pop") scale = 0.86 + 0.14 * q;
      }
    }
    if (outMs > 0) {
      var remain = timing.end_ms - ms;
      if (remain < outMs) {
        var r = ease(remain / outMs);
        op *= r;
        if (preset === "pop") scale *= 1 - 0.06 * (1 - r);
      }
    }
    item.el.style.opacity = String(Math.max(0, Math.min(1, op)));
    if (tx || ty || scale !== 1) {
      item.el.style.transform = "translate(" + tx.toFixed(2) + "px," + ty.toFixed(2) + "px) scale(" + scale.toFixed(4) + ")";
    } else {
      item.el.style.removeProperty("transform");
    }
  }
  function render(t) {
    var ms = Math.max(0, Number(t || 0) * 1000);
    for (var i = 0; i < indexed.length; i++) applyItem(indexed[i], ms);
    applyTransitions(ms);
  }
  window.__cutline = { version: 1, data: DATA, render: render };
  function fromTimeline() {
    try {
      var tls = window.__timelines || {};
      var main = tls.main || tls[Object.keys(tls)[0]];
      if (main && typeof main.time === "function") render(main.time());
    } catch (err) { /* player may not be ready yet */ }
  }
  render(0);
  if (window.gsap && window.gsap.ticker) window.gsap.ticker.add(fromTimeline);
  setInterval(fromTimeline, 100);
})();
</script>""".replace("__DATA__", data)


def _replace_block(html_text, begin, end, new_block, anchor_pattern, label):
    begins = html_text.count(begin)
    ends = html_text.count(end)
    if begins == 0 and ends == 0:
        if not new_block:
            return html_text
        m = None
        for m in re.finditer(anchor_pattern, html_text, re.I):
            pass
        if not m:
            raise ConflictError(
                f"Cannot inject managed {label}: no {anchor_pattern!r} anchor found in entry HTML. "
                "Add a normal closing tag or remove the managed layer manually."
            )
        return html_text[:m.start()] + new_block + "\n" + html_text[m.start():]
    if begins != 1 or ends != 1:
        raise StateError(
            f"Managed {label} markers are unbalanced (begin={begins}, end={ends}). "
            "Restore them before applying; no file was changed.",
            code="marker_corrupt",
        )
    pattern = STYLES_RE if label == "styles" else LAYER_RE
    if not new_block:
        # Remove the block plus the newline we added directly after it.
        return pattern.sub("", html_text, count=1)
    return pattern.sub(lambda _m: new_block, html_text, count=1)


def apply_hyperframes(project, state, root, overrides=None):
    root = Path(root)
    entry = project["entry"]
    path = root / entry
    if overrides and entry in overrides:
        original = overrides[entry].decode("utf-8")
    elif path.is_file():
        original = path.read_text(encoding="utf-8")
    else:
        raise ConflictError(f"Entry file not found while applying managed layer: {entry}")
    markup, timings = _hf_markup(project, state)
    transitions = state.get("transitions") or []
    has_runtime_extras = bool(transitions) or any(t.get("animation") for t in timings)
    if timings or transitions:
        styles_block = STYLES_BEGIN + "\n" + _hf_css() + "\n" + STYLES_END
        layer_block = LAYER_BEGIN + "\n" + (markup + "\n" if markup else "") + _hf_runtime(timings, project["canvas"]["duration_ms"], transitions) + "\n" + LAYER_END
    else:
        styles_block = ""
        layer_block = ""
    updated = _replace_block(original, STYLES_BEGIN, STYLES_END, styles_block, r"</head\s*>", "styles")
    updated = _replace_block(updated, LAYER_BEGIN, LAYER_END, layer_block, r"</body\s*>", "layer")
    # Return the full desired managed file even when bytes are unchanged so
    # state.managed always records the hashes of the layer on disk.
    return {entry: updated.encode("utf-8")}


def _remotion_jsx(project, state):
    items = managed_items(project, state)
    js_items = []
    for item in items:
        b = item["box"]
        s = item["style"]
        js_items.append({
            "id": item["id"],
            "kind": item["kind"],
            "lines": item["lines"],
            "start_ms": item["start_ms"],
            "end_ms": item["end_ms"],
            "style": {
                "position": "absolute",
                "boxSizing": "border-box",
                "display": "flex",
                "alignItems": "center",
                "justifyContent": "center",
                "textAlign": "center",
                "left": int(b["x"]),
                "top": int(b["y"]),
                "width": int(b["w"]),
                "height": int(b["h"]),
                "background": s.get("background", "#111"),
                "color": s.get("color", "#fff"),
                "border": s.get("border", "0"),
                "borderRadius": int(s.get("radius", 12)),
                "fontSize": s.get("font_size", 36),
                "fontWeight": s.get("font_weight", 800),
                "lineHeight": s.get("line_height", 1.22),
                "padding": f"{int(s.get('padding_y', 14))}px {int(s.get('padding_x', 24))}px",
                "letterSpacing": str(s.get("letter_spacing", "0em")),
                "whiteSpace": "nowrap",
                "boxShadow": "0 14px 36px rgba(0,0,0,0.26)",
            },
        })
    data_json = json.dumps({"duration_ms": project["canvas"]["duration_ms"], "items": js_items}, ensure_ascii=False, indent=2)
    return f"""// Generated by Cutline. Regenerate with `cutline apply`; manual edits are overwritten.
// Integrate inside a composition: import {{ ManagedLayer }} from "./cutline/ManagedLayer";
// then render <ManagedLayer /> as the last child inside <AbsoluteFill>.
import React from "react";
import {{ AbsoluteFill, useCurrentFrame, useVideoConfig }} from "remotion";

const DATA = {data_json};

export const ManagedLayer = () => {{
  const frame = useCurrentFrame();
  const {{ fps }} = useVideoConfig();
  const ms = (frame * 1000) / fps;
  const visible = DATA.items.filter((item) => ms >= item.start_ms && ms < item.end_ms);
  return React.createElement(
    AbsoluteFill,
    {{ style: {{ pointerEvents: "none", zIndex: 2147483000, fontFamily: '"Inter", "Helvetica Neue", Arial, sans-serif' }} }},
    visible.map((item) =>
      React.createElement(
        "div",
        {{ key: item.id, style: item.style, "data-cutline-id": item.id }},
        item.lines.map((line, i) =>
          React.createElement(React.Fragment, {{ key: i }}, line, i < item.lines.length - 1 ? React.createElement("br") : null)
        )
      )
    )
  );
}};

export default ManagedLayer;
"""


def apply_remotion(project, state, root):
    root = Path(root)
    jsx = _remotion_jsx(project, state)
    files = {
        "src/cutline/ManagedLayer.jsx": jsx.encode("utf-8"),
    }
    return files


def apply_state(project, state, root, overrides=None):
    """Return {relative_path: bytes} for the managed layer; updates state.managed.

    `overrides` maps relative paths to replacement source bytes that have not
    been written to disk yet (used by store.commit for cut/scene rewrites).
    """
    if project["engine"] == "hyperframes":
        files = apply_hyperframes(project, state, root, overrides=overrides)
    elif project["engine"] == "remotion":
        files = apply_remotion(project, state, root)
        if overrides:
            for rel, data in overrides.items():
                if rel not in files:
                    files[rel] = data
    else:
        raise StateError(f"Unsupported engine {project.get('engine')!r}")
    hashes = {rel: hashlib.sha256(data).hexdigest() for rel, data in files.items()}
    state["managed"] = {"files": hashes}
    return files


def render_apply(project, state, root):
    """Explicit apply helper used by CLI `apply` (returns changed files dict)."""
    return apply_state(project, state, root)
