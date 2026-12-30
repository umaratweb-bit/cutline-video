"""Transcript loading, token normalization, phrase search, script diff."""

import json
import re
from pathlib import Path

from .errors import InputError, NotFoundError, StateError
from .model import now_iso
from .store import atomic_write_bytes, project_lock

TOKEN_RE = re.compile(r"[a-z0-9]+(?:'[a-z0-9]+)?")
SENTENCE_END_RE = re.compile(r"[.!?][\"')\]]*$")
CLAUSE_END_RE = re.compile(r"[,;:][\"')\]]*$")


def normalize_token(text):
    text = str(text).lower().replace("\u2019", "'").replace("\u2018", "'")
    return TOKEN_RE.findall(text)


def normalize_tokens(text):
    out = []
    for piece in str(text).split():
        out.extend(normalize_token(piece))
    return out


def join_words(words):
    """Join word strings without inserting spaces before punctuation."""
    out = ""
    no_space_before = set(".,!?;:%)\"]}")
    no_space_after = set("(\"[{")
    for raw in words:
        token = str(raw).strip()
        if not token:
            continue
        if not out:
            out = token
        elif token[0] in no_space_before or out[-1] in no_space_after:
            out += token
        else:
            out += " " + token
    return out


def empty_transcript():
    return {
        "version": 1,
        "engine": None,
        "model": None,
        "language": None,
        "audio": None,
        "created_at": None,
        "text": "",
        "words": [],
        "segments": [],
    }


def load_transcript(project_dir_or_path):
    if hasattr(project_dir_or_path, "meta") and hasattr(project_dir_or_path, "root"):
        path = Path(project_dir_or_path.meta) / "transcript.json"
    else:
        path = Path(project_dir_or_path)
        if path.is_dir():
            path = path / ".cutline" / "transcript.json"
    if not path.is_file():
        return empty_transcript()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise StateError(f"Cannot read transcript {path}: {exc}") from exc
    if not isinstance(data, dict) or not isinstance(data.get("words"), list):
        raise StateError(f"Transcript {path} is malformed (missing words list)")
    return validate_transcript(data)


def validate_transcript(data):
    if not isinstance(data, dict) or not isinstance(data.get("words"), list):
        raise StateError("transcript.json must contain a words list")
    prev_start = -1
    for i, word in enumerate(data["words"]):
        if not isinstance(word, dict):
            raise StateError(f"Transcript word #{i} is not an object")
        text = word.get("text")
        if not isinstance(text, str) or not text.strip():
            raise StateError(f"Transcript word #{i} has empty text")
        start, end = word.get("start_ms"), word.get("end_ms")
        if not isinstance(start, int) or not isinstance(end, int):
            raise StateError(f"Transcript word #{i} needs integer start_ms/end_ms")
        if start < 0 or end < start:
            raise StateError(f"Transcript word #{i} has invalid timing {start}-{end} ms")
        if start < prev_start:
            data["words"][i]["start_ms"] = prev_start
            start = prev_start
        prev_start = start
        if "id" not in word:
            word["id"] = f"w{i + 1:04d}"
    data.setdefault("version", 1)
    data.setdefault("text", join_words(w["text"] for w in data["words"]))
    data.setdefault("segments", [])
    return data


def save_transcript(project, data):
    validate_transcript(data)
    data["text"] = join_words(w["text"] for w in data["words"])
    payload = (json.dumps(data, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
    with project_lock(project):
        atomic_write_bytes(project.meta / "transcript.json", payload)
    return data


def token_index(words):
    """Flatten transcript words into normalized tokens with word indexes."""
    tokens = []
    for wi, word in enumerate(words):
        for tok in normalize_token(word.get("text", "")):
            tokens.append((tok, wi))
    return tokens


def find_phrase_occurrences(words, phrase, occurrence=None):
    """Find normalized token phrase matches. occurrence is 1-based or None=all."""
    pattern = normalize_tokens(phrase)
    if not pattern:
        raise InputError(f"Phrase is empty after normalization: {phrase!r}")
    tokens = token_index(words)
    hits = []
    n = len(pattern)
    for i in range(0, len(tokens) - n + 1):
        if all(tokens[i + j][0] == pattern[j] for j in range(n)):
            first_wi = tokens[i][1]
            last_wi = tokens[i + n - 1][1]
            first = words[first_wi]
            last = words[last_wi]
            hits.append({
                "phrase": phrase,
                "normalized": " ".join(pattern),
                "start_ms": first["start_ms"],
                "end_ms": last["end_ms"],
                "first_word_id": first.get("id"),
                "last_word_id": last.get("id"),
                "first_word_index": first_wi,
                "last_word_index": last_wi,
                "matched_text": join_words(w.get("text", "") for w in words[first_wi:last_wi + 1]),
            })
    if occurrence is not None:
        if not isinstance(occurrence, int) or occurrence < 1:
            raise InputError("occurrence must be a positive integer (1 = first match)")
        if occurrence > len(hits):
            raise NotFoundError(
                f"Phrase {phrase!r} has {len(hits)} match(es); occurrence {occurrence} does not exist",
                code="phrase_not_found",
                details={"phrase": phrase, "matches": len(hits)},
            )
        return [hits[occurrence - 1]]
    return hits


def resolve_phrase(words, phrase, occurrence=1):
    if not words:
        raise NotFoundError("No transcript words yet. Run `cutline transcribe` first.", code="no_transcript")
    hits = find_phrase_occurrences(words, phrase, occurrence=occurrence)
    hit = hits[0]
    return {
        "phrase": phrase,
        "occurrence": occurrence,
        "start_ms": hit["start_ms"],
        "end_ms": hit["end_ms"],
        "first_word_id": hit["first_word_id"],
        "last_word_id": hit["last_word_id"],
        "first_word_index": hit["first_word_index"],
        "last_word_index": hit["last_word_index"],
        "matched_text": hit["matched_text"],
    }


def sentences_from_words(words):
    """Group timed words into sentences using terminal punctuation."""
    sentences = []
    current = []
    for word in words or []:
        current.append(word)
        if SENTENCE_END_RE.search(str(word.get("text", "")).strip()):
            sentences.append(current)
            current = []
    if current:
        sentences.append(current)
    out = []
    for i, group in enumerate(sentences, 1):
        out.append({
            "index": i,
            "text": join_words(w.get("text", "") for w in group),
            "start_ms": int(group[0]["start_ms"]),
            "end_ms": int(group[-1]["end_ms"]),
            "first_word_id": group[0].get("id"),
            "last_word_id": group[-1].get("id"),
            "word_count": len(group),
        })
    return out


def sentence_at(words, at_ms):
    """Sentence active at `at_ms`, else the nearest sentence (before/after)."""
    sentences = sentences_from_words(words)
    if not sentences:
        return None
    active = next((s for s in sentences if s["start_ms"] <= at_ms < s["end_ms"]), None)
    if active:
        return {**active, "active": True}
    before = [s for s in sentences if s["end_ms"] <= at_ms]
    if before:
        return {**before[-1], "active": False}
    return {**sentences[0], "active": False}


def active_words(words, at_ms):
    return [
        w for w in words
        if w["start_ms"] <= at_ms < max(w["end_ms"], w["start_ms"] + 1)
    ]


def nearest_words(words, at_ms):
    prev_word = None
    next_word = None
    for word in words:
        if word["end_ms"] <= at_ms:
            prev_word = word
        elif next_word is None and word["start_ms"] > at_ms:
            next_word = word
            break
    return prev_word, next_word


def word_at_or_after(words, at_ms):
    for word in words:
        if word["end_ms"] > at_ms:
            return word
    return None


def compare_script(script_text, words):
    """Diff script tokens against spoken transcript tokens with timestamps."""
    import difflib

    expected = normalize_tokens(script_text)
    spoken_tokens = []
    spoken_meta = []
    for wi, word in enumerate(words):
        for tok in normalize_token(word.get("text", "")):
            spoken_tokens.append(tok)
            spoken_meta.append((wi, word))
    matcher = difflib.SequenceMatcher(a=expected, b=spoken_tokens, autojunk=False)
    mismatches = []
    matched = 0
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            matched += i2 - i1
            continue
        if tag == "replace":
            for k in range(max(i2 - i1, j2 - j1)):
                exp = expected[i1 + k] if i1 + k < i2 else None
                spk = spoken_tokens[j1 + k] if j1 + k < j2 else None
                if j1 + k < j2:
                    meta = spoken_meta[j1 + k][1]
                elif j1 < len(spoken_meta):
                    meta = spoken_meta[j1][1]
                else:
                    meta = None
                mismatches.append({
                    "kind": "replace",
                    "expected": exp,
                    "spoken": spk,
                    "start_ms": meta.get("start_ms") if meta else None,
                    "end_ms": meta.get("end_ms") if meta else None,
                })
        elif tag == "delete":
            mismatches.append({
                "kind": "missing_from_audio",
                "expected": " ".join(expected[i1:i2]),
                "spoken": None,
                "start_ms": None,
                "end_ms": None,
            })
        elif tag == "insert":
            meta = spoken_meta[j1][1] if j1 < len(spoken_meta) else None
            mismatches.append({
                "kind": "extra_in_audio",
                "expected": None,
                "spoken": " ".join(spoken_tokens[j1:j2]),
                "start_ms": meta.get("start_ms") if meta else None,
                "end_ms": spoken_meta[j2 - 1][1].get("end_ms") if j2 - 1 < len(spoken_meta) else None,
            })
    ratio = (2.0 * matched / (len(expected) + len(spoken_tokens))) if (expected or spoken_tokens) else 1.0
    return {
        "script_tokens": len(expected),
        "spoken_tokens": len(spoken_tokens),
        "similarity": round(ratio, 4),
        "mismatches": mismatches,
    }
