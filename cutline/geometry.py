"""Composition-space geometry for managed captions and overlays.

All coordinates are CSS pixels in the composition canvas (for example
1920x1080), never viewport pixels. The browser inspector maps pointer
positions through the displayed stage rect into this space.
"""

import math

from .errors import InputError, StateError

SLOTS = (
    "top-left", "top-center", "top-right",
    "center",
    "bottom-left", "bottom-center", "bottom-right",
)

# Conservative fallback for unmeasured glyphs and wrapping estimates.
CHAR_WIDTH_FACTOR = 0.57
CAPTION_CHAR_WIDTH_FACTOR = 0.56

# Advance widths for Inter 800 at 1em, measured in Chromium for the managed
# overlay styles. Used to size overlay boxes without launching a browser.
_GLYPH_ADVANCE = {
    " ": 0.22, "!": 0.36, "'": 0.35, "(": 0.38, ")": 0.38, "+": 0.69,
    ",": 0.35, "-": 0.47, ".": 0.35, "/": 0.40, "0": 0.69, "1": 0.44,
    "2": 0.64, "3": 0.66, "4": 0.69, "5": 0.63, "6": 0.66, "7": 0.59,
    "8": 0.66, "9": 0.66, ":": 0.35, ";": 0.36, "?": 0.58, "A": 0.77,
    "B": 0.66, "C": 0.74, "D": 0.72, "E": 0.61, "F": 0.59, "G": 0.75,
    "H": 0.75, "I": 0.29, "J": 0.59, "K": 0.74, "L": 0.57, "M": 0.94,
    "N": 0.77, "O": 0.77, "P": 0.65, "Q": 0.78, "R": 0.66, "S": 0.66,
    "T": 0.68, "U": 0.73, "V": 0.77, "W": 1.06, "X": 0.76, "Y": 0.75,
    "Z": 0.68, "a": 0.59, "b": 0.64, "c": 0.60, "d": 0.64, "e": 0.60,
    "f": 0.41, "g": 0.64, "h": 0.64, "i": 0.28, "j": 0.28, "k": 0.59,
    "l": 0.28, "m": 0.93, "n": 0.64, "o": 0.62, "p": 0.64, "q": 0.64,
    "r": 0.42, "s": 0.57, "t": 0.38, "u": 0.64, "v": 0.62, "w": 0.86,
    "x": 0.59, "y": 0.62, "z": 0.58, "·": 0.35, "%": 1.03, "→": 1.0,
    "&": 0.68, "\u2013": 0.50, "\u2014": 1.0,
}
_GLYPH_DEFAULT = 0.80
_OVERLAY_WIDTH_SAFETY = 1.04


def estimate_text_width(text, font_size):
    """Conservative pixel width for Inter 800 text at `font_size`."""
    total = 0.0
    for ch in str(text):
        total += _GLYPH_ADVANCE.get(ch, _GLYPH_DEFAULT)
    return total * float(font_size) * _OVERLAY_WIDTH_SAFETY


def _wrap_measured(text, max_width_px, font_size):
    """Greedy word wrap using measured glyph advances, never dropping words."""
    text = " ".join(str(text).split())
    if not text:
        return [""]
    lines = []
    current = ""
    for word in text.split(" "):
        candidate = word if not current else f"{current} {word}"
        if estimate_text_width(candidate, font_size) <= max_width_px or not current:
            current = candidate
        else:
            lines.append(current)
            current = word
    if current:
        lines.append(current)
    fixed = []
    for line in lines:
        if estimate_text_width(line, font_size) <= max_width_px:
            fixed.append(line)
            continue
        piece = ""
        for ch in line:
            if piece and estimate_text_width(piece + ch, font_size) > max_width_px:
                fixed.append(piece)
                piece = ch
            else:
                piece += ch
        if piece:
            fixed.append(piece)
    return fixed


def caption_style_defaults(width, height):
    vertical = height > width
    if vertical:
        return {
            "font_size": 48,
            "line_height": 1.22,
            "font_weight": 800,
            "color": "#ffd84d",
            "background": "rgba(12,12,14,0.88)",
            "border": "2px solid rgba(255,216,77,0.28)",
            "radius": 18,
            "padding_x": 30,
            "padding_y": 18,
            "bottom_margin": 292,
            "max_width_ratio": 0.88,
            "max_lines": 2,
            "letter_spacing": "0.005em",
        }
    return {
        "font_size": 46,
        "line_height": 1.24,
        "font_weight": 800,
        "color": "#ffd84d",
        "background": "rgba(12,12,14,0.86)",
        "border": "2px solid rgba(255,216,77,0.28)",
        "radius": 16,
        "padding_x": 30,
        "padding_y": 14,
        "bottom_margin": 62,
        "max_width_ratio": 0.80,
        "max_lines": 2,
        "letter_spacing": "0.005em",
    }


def overlay_style_defaults(width, height):
    vertical = height > width
    max_w = 0.66 if vertical else 0.34
    return {
        "popup": {
            "font_size": 36 if vertical else 38,
            "line_height": 1.2,
            "font_weight": 800,
            "color": "#141413",
            "background": "#faf9f5",
            "border": "3px solid #d97757",
            "radius": 18,
            "padding_x": 26,
            "padding_y": 16,
            "max_width_ratio": max_w,
            "letter_spacing": "0em",
        },
        "callout": {
            "font_size": 32 if vertical else 34,
            "line_height": 1.22,
            "font_weight": 800,
            "color": "#faf9f5",
            "background": "#d97757",
            "border": "2px solid rgba(20,20,19,0.18)",
            "radius": 16,
            "padding_x": 24,
            "padding_y": 14,
            "max_width_ratio": max_w,
            "letter_spacing": "0em",
        },
    }


def safe_area_defaults(width, height):
    if height > width:
        return {"top": 120, "right": 56, "bottom": 260, "left": 56}
    return {"top": 54, "right": 64, "bottom": 54, "left": 64}


def canvas(project):
    c = project.get("canvas") or {}
    try:
        width, height, fps = int(c["width"]), int(c["height"]), int(c["fps"])
        duration = int(c["duration_ms"])
    except (KeyError, TypeError, ValueError) as exc:
        raise StateError(f"Project canvas is incomplete: {exc}") from exc
    if width <= 0 or height <= 0 or fps <= 0 or duration < 0:
        raise StateError("Project canvas values must be positive (duration may be 0)")
    return width, height, fps, duration


def safe_area(project):
    defaults = safe_area_defaults(project["canvas"]["width"], project["canvas"]["height"])
    custom = project.get("safe_area") or {}
    out = dict(defaults)
    for key in ("top", "right", "bottom", "left"):
        if key in custom:
            out[key] = int(custom[key])
    return out


def wrap_text(text, max_width_px, font_size, char_factor=CHAR_WIDTH_FACTOR):
    """Greedy word wrap using an estimated glyph width; never drops words."""
    text = " ".join(str(text).split())
    if not text:
        return [""]
    chars_per_line = max(4, int(math.floor(max_width_px / max(1.0, font_size * char_factor))))
    words = text.split(" ")
    lines = []
    current = ""
    for word in words:
        candidate = word if not current else f"{current} {word}"
        if len(candidate) <= chars_per_line or not current:
            current = candidate
        else:
            lines.append(current)
            current = word
    if current:
        lines.append(current)
    # Break over-long single tokens so boxes do not silently overflow.
    fixed = []
    for line in lines:
        if len(line) > chars_per_line:
            while len(line) > chars_per_line:
                fixed.append(line[:chars_per_line])
                line = line[chars_per_line:]
            if line:
                fixed.append(line)
        else:
            fixed.append(line)
    return fixed


def balanced_wrap(text, max_width_px, font_size, char_factor=CAPTION_CHAR_WIDTH_FACTOR, max_lines=2):
    """Prefer balanced two-line breaks for captions (no orphan last word)."""
    text = " ".join(str(text).split())
    if not text:
        return [""]
    chars_per_line = max(4, int(math.floor(max_width_px / max(1.0, font_size * char_factor))))
    if len(text) <= chars_per_line or max_lines <= 1:
        return wrap_text(text, max_width_px, font_size, char_factor)
    greedy = wrap_text(text, max_width_px, font_size, char_factor)
    if len(greedy) <= 1:
        return greedy
    if len(greedy) == 2:
        words = text.split(" ")
        best = greedy
        best_score = None
        for i in range(1, len(words)):
            left = " ".join(words[:i])
            right = " ".join(words[i:])
            if len(left) > chars_per_line or len(right) > chars_per_line:
                continue
            score = abs(len(left) - len(right))
            if best_score is None or score < best_score:
                best_score = score
                best = [left, right]
        return best
    return greedy


def caption_layout(project, state, cue):
    width, height, _, _ = canvas(project)
    style = state.get("captions", {}).get("style") or caption_style_defaults(width, height)
    safe = safe_area(project)
    font_size = float(style.get("font_size", 46))
    line_height = float(style.get("line_height", 1.24))
    pad_x = float(style.get("padding_x", 30))
    pad_y = float(style.get("padding_y", 14))
    bottom_margin = int(style.get("bottom_margin", 62))
    max_ratio = float(style.get("max_width_ratio", 0.80))
    max_lines = int(style.get("max_lines", 2))
    avail_w = width - safe["left"] - safe["right"]
    box_w = max(200, min(avail_w, int(round(width * max_ratio))))
    inner_w = max(80, box_w - 2 * pad_x)
    lines = balanced_wrap(cue.get("text", ""), inner_w, font_size, max_lines=max_lines)
    box_h = int(round(len(lines) * font_size * line_height + 2 * pad_y))
    x = int(round((width - box_w) / 2))
    y = int(round(height - bottom_margin - box_h))
    return {
        "box": {"x": x, "y": y, "w": box_w, "h": box_h},
        "lines": lines,
        "max_lines": max_lines,
        "font_size": font_size,
        "style": style,
    }


def overlay_style_for(state, project, style_name):
    width, height, _, _ = canvas(project)
    styles = state.get("overlay_styles") or overlay_style_defaults(width, height)
    if style_name not in styles:
        # Allow custom style names by falling back to popup's geometry but keep
        # the requested name on disk for forward compatibility.
        if style_name not in ("popup", "callout"):
            raise InputError(f"Unknown overlay style {style_name!r}. Use popup or callout.")
        raise InputError(f"Overlay style {style_name!r} is not defined")
    return dict(styles[style_name])


def overlay_size(project, state, text, style_name="popup"):
    width, height, _, _ = canvas(project)
    style = overlay_style_for(state, project, style_name)
    font_size = float(style["font_size"])
    max_w = max(160, int(round(width * float(style["max_width_ratio"]))))
    pad_x = float(style["padding_x"])
    pad_y = float(style["padding_y"])
    inner_max = max(60, max_w - 2 * pad_x)
    lines = _wrap_measured(text, inner_max, font_size)
    longest = max((estimate_text_width(line, font_size) for line in lines), default=0.0)
    inner_w = min(inner_max, max(font_size * 2.2, longest + 2))
    box_w = int(math.ceil(inner_w + 2 * pad_x))
    box_h = int(round(len(lines) * font_size * float(style["line_height"]) + 2 * pad_y))
    return box_w, box_h, lines, style


def slot_box(project, slot, w, h):
    if slot not in SLOTS:
        raise InputError(f"Unknown slot {slot!r}. Use one of: {', '.join(SLOTS)}")
    width, height, _, _ = canvas(project)
    if w > width or h > height:
        raise InputError(f"Overlay box {w}x{h} is larger than the {width}x{height} canvas")
    safe = safe_area(project)
    left, right = safe["left"], width - safe["right"]
    top, bottom = safe["top"], height - safe["bottom"]
    cx = (left + right) / 2
    cy = (top + bottom) / 2
    if slot == "top-left":
        x, y = left, top
    elif slot == "top-center":
        x, y = cx - w / 2, top
    elif slot == "top-right":
        x, y = right - w, top
    elif slot == "center":
        x, y = cx - w / 2, cy - h / 2
    elif slot == "bottom-left":
        x, y = left, bottom - h
    elif slot == "bottom-center":
        x, y = cx - w / 2, bottom - h
    else:
        x, y = right - w, bottom - h
    return {"x": int(round(x)), "y": int(round(y)), "w": int(w), "h": int(h)}


def parse_box(text):
    """Parse 'x,y,w,h' into an integer box and validate basic positivity."""
    if isinstance(text, dict):
        parts = [text.get(k) for k in ("x", "y", "w", "h")]
    else:
        parts = [p.strip() for p in str(text).split(",")]
    if len(parts) != 4:
        raise InputError("Box must be x,y,w,h (for example 1400,80,420,120)")
    try:
        x, y, w, h = (int(round(float(p))) for p in parts)
    except (TypeError, ValueError) as exc:
        raise InputError("Box coordinates must be numbers") from exc
    if w <= 0 or h <= 0:
        raise InputError("Box width and height must be positive")
    return {"x": x, "y": y, "w": w, "h": h}


def box_intersection(a, b, tolerance=0):
    x1 = max(a["x"], b["x"])
    y1 = max(a["y"], b["y"])
    x2 = min(a["x"] + a["w"], b["x"] + b["w"])
    y2 = min(a["y"] + a["h"], b["y"] + b["h"])
    if x2 - x1 <= tolerance or y2 - y1 <= tolerance:
        return None
    return {"x": int(round(x1)), "y": int(round(y1)), "w": int(round(x2 - x1)), "h": int(round(y2 - y1))}


def box_inside(box, bounds, margin=0):
    return (
        box["x"] >= bounds["x"] + margin
        and box["y"] >= bounds["y"] + margin
        and box["x"] + box["w"] <= bounds["x"] + bounds["w"] - margin
        and box["y"] + box["h"] <= bounds["y"] + bounds["h"] - margin
    )


def canvas_bounds(project):
    width, height, _, _ = canvas(project)
    return {"x": 0, "y": 0, "w": width, "h": height}


def safe_bounds(project):
    width, height, _, _ = canvas(project)
    safe = safe_area(project)
    return {
        "x": safe["left"],
        "y": safe["top"],
        "w": width - safe["left"] - safe["right"],
        "h": height - safe["top"] - safe["bottom"],
    }


def point_in_box(x, y, box):
    return box["x"] <= x <= box["x"] + box["w"] and box["y"] <= y <= box["y"] + box["h"]
