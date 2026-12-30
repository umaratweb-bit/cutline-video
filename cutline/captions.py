"""Cue building, wrapping, and SRT/VTT export."""

import math
import re

from .errors import InputError, StateError
from .geometry import (
    CAPTION_CHAR_WIDTH_FACTOR, balanced_wrap, caption_layout, canvas,
    caption_style_defaults,
)
from .timecode import srt_timestamp, vtt_timestamp
from .transcript import CLAUSE_END_RE, SENTENCE_END_RE, join_words

_CLAUSE_STARTERS = {
    "and", "but", "so", "or", "yet", "then", "because", "when", "while",
    "if", "that", "which", "who", "where", "after", "before", "until",
    "unless", "though", "although", "as",
}
_UNSAFE_CUE_END = {
    "a", "an", "the", "and", "or", "but", "of", "to", "in", "on", "at",
    "by", "for", "with", "from", "as", "is", "are", "was", "were", "be",
    "been", "being", "that", "which", "this", "these", "those", "my",
    "your", "our", "their", "its", "not", "no", "if", "than", "then",
    "when", "while", "because", "very", "more", "most", "has", "have",
    "had", "do", "does", "did", "can", "could", "will", "would", "shall",
    "should", "may", "might", "must", "into", "over", "under", "between",
    "through", "during", "without", "within", "about", "against", "among",
    "across", "behind", "beyond", "near", "off", "out", "up", "down",
    "like", "per", "via",
}
_UNSAFE_CUE_START = {
    "of", "to", "for", "with", "from", "in", "on", "at", "by", "as",
    "is", "are", "was", "were", "be", "been", "being", "has", "have",
    "had", "do", "does", "did", "can", "could", "will", "would", "shall",
    "should", "may", "might", "must", "into", "over", "under", "between",
    "through", "during", "without", "within", "about", "against", "among",
    "across", "behind", "beyond", "near", "off", "out", "up", "down",
}


def _inner_width(project, style):
    width, height, _, _ = canvas(project)
    from .geometry import safe_area
    safe = safe_area(project)
    avail = width - safe["left"] - safe["right"]
    box_w = max(200, min(avail, int(round(width * float(style.get("max_width_ratio", 0.80))))))
    return max(80, box_w - 2 * float(style.get("padding_x", 30)))


def build_cues(project, state, transcript, *, max_chars=None, max_ms=3600, min_ms=900, max_lines=None):
    """Chunk transcript words into non-overlapping, readable caption cues."""
    words = [w for w in (transcript.get("words") or []) if w.get("text", "").strip()]
    if not words:
        raise StateError("Transcript has no words. Run `cutline transcribe` first.")
    _, _, _, duration_ms = canvas(project)
    if duration_ms <= 0:
        raise StateError("Composition duration is 0; cannot build captions")
    style = state["captions"].get("style") or caption_style_defaults(project["canvas"]["width"], project["canvas"]["height"])
    max_chars = int(max_chars if max_chars is not None else state["captions"].get("max_chars", 46))
    max_lines = int(max_lines if max_lines is not None else style.get("max_lines", 2))
    min_ms = int(min_ms)
    max_ms = int(max_ms)
    if max_chars < 8:
        raise InputError("--max-chars must be at least 8")
    if max_lines not in (1, 2, 3):
        raise InputError("--max-lines must be 1, 2, or 3")
    if max_ms < 500:
        raise InputError("--max-ms must be at least 500")
    if min_ms < 0 or min_ms > max_ms:
        raise InputError("--min-ms must be between 0 and --max-ms")
    font_size = float(style.get("font_size", 46))
    inner_w = _inner_width(project, style)

    # Normalize words to valid bounds inside the composition.
    clean = []
    for w in words:
        start = max(0, min(duration_ms, int(w["start_ms"])))
        end = max(start, min(duration_ms, int(w["end_ms"])))
        if start >= duration_ms:
            continue
        if end <= start:
            end = min(duration_ms, start + 30)
        clean.append({"id": w.get("id"), "text": w["text"].strip(), "start_ms": start, "end_ms": end})
    if not clean:
        raise StateError("Transcript words fall outside the composition duration")

    def group_text(group):
        return join_words(w["text"] for w in group)

    def fits(group):
        if not group:
            return False
        # A single word is always allowed as its own cue even if it exceeds
        # the limits (matching the old greedy behavior).
        if len(group) == 1:
            return True
        text = group_text(group)
        if len(text) > max_chars:
            return False
        if group[-1]["end_ms"] - group[0]["start_ms"] > max_ms:
            return False
        lines = balanced_wrap(text, inner_w, font_size, CAPTION_CHAR_WIDTH_FACTOR, max_lines=max_lines)
        return len(lines) <= max_lines

    def split_sentence(sentence):
        if fits(sentence):
            return [sentence]
        m = len(sentence)
        total_chars = len(group_text(sentence))
        span = max(0, sentence[-1]["end_ms"] - sentence[0]["start_ms"])
        k_chars = max(1, math.ceil(total_chars / max(1, max_chars)))
        k_time = max(1, math.ceil(span / max(1, max_ms)))
        ideal = total_chars / max(k_chars, k_time)
        dp = [None] * (m + 1)
        prev = [-1] * (m + 1)
        dp[0] = 0.0
        for j in range(1, m + 1):
            for i in range(j):
                if dp[i] is None:
                    continue
                chunk = sentence[i:j]
                if not fits(chunk):
                    continue
                text = group_text(chunk)
                length = len(text)
                # Strongly prefer fewer cues, then balanced lengths and clean
                # breaks at punctuation, before conjunctions, and never after
                # an article/preposition.
                cost = 100000.0 + 0.3 * (length - ideal) ** 2
                if j < m:
                    prev_word = sentence[j - 1]["text"].strip()
                    next_word = sentence[j]["text"].strip()
                    pw = re.sub(r"[^\w']+$", "", prev_word).lower()
                    nw = re.sub(r"^[^\w']+", "", next_word).lower()
                    if CLAUSE_END_RE.search(prev_word) or prev_word.endswith(("\u2014", "-")):
                        cost -= 420
                    if nw in _CLAUSE_STARTERS:
                        cost -= 45
                    if pw in _UNSAFE_CUE_END:
                        cost += 260
                    if nw in _UNSAFE_CUE_START:
                        cost += 100
                    if length < 24:
                        cost += 180
                value = dp[i] + cost
                if dp[j] is None or value < dp[j]:
                    dp[j] = value
                    prev[j] = i
        if dp[m] is None:
            return [sentence]  # unreachable: one-word chunks always fit
        chunks = []
        j = m
        while j > 0:
            i = prev[j]
            chunks.append(sentence[i:j])
            j = i
        chunks.reverse()
        return chunks

    groups = []
    i = 0
    n = len(clean)
    while i < n:
        end = i
        while end < n and not SENTENCE_END_RE.search(clean[end]["text"]):
            end += 1
        if end >= n:
            end = n - 1
        groups.extend(split_sentence(clean[i:end + 1]))
        i = end + 1

    cues = []
    for k, group in enumerate(groups):
        raw_start = group[0]["start_ms"]
        raw_end = max(group[-1]["end_ms"], raw_start + 1)
        next_start = groups[k + 1][0]["start_ms"] if k + 1 < len(groups) else duration_ms
        target_end = max(raw_end, raw_start + min_ms)
        end = min(target_end, next_start, duration_ms, raw_start + max_ms)
        if end <= raw_start:
            end = min(duration_ms, raw_start + 1)
        cues.append({
            "id": f"c{k + 1}",
            "start_ms": raw_start,
            "end_ms": end,
            "text": group_text(group),
            "words": group,
        })
    return cues


def _wrap_for_export(project, state, cue):
    layout = caption_layout(project, state, cue)
    return "\n".join(layout["lines"])


def export_srt(project, state):
    cues = sorted(state["captions"].get("cues", []), key=lambda c: c["start_ms"])
    blocks = []
    for i, cue in enumerate(cues, 1):
        blocks.append("\n".join([
            str(i),
            f"{srt_timestamp(cue['start_ms'])} --> {srt_timestamp(cue['end_ms'])}",
            _wrap_for_export(project, state, cue),
        ]))
    return "\n\n".join(blocks) + "\n" if blocks else ""


def export_vtt(project, state):
    cues = sorted(state["captions"].get("cues", []), key=lambda c: c["start_ms"])
    blocks = ["WEBVTT\n"]
    for i, cue in enumerate(cues, 1):
        blocks.append("\n".join([
            str(i),
            f"{vtt_timestamp(cue['start_ms'])} --> {vtt_timestamp(cue['end_ms'])}",
            _wrap_for_export(project, state, cue),
        ]))
    return "\n\n".join(blocks) + "\n" if len(blocks) > 1 else "WEBVTT\n"
