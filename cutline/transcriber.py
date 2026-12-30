"""Local transcription adapters.

Engines:
  local         faster-whisper (CTranslate2), word timestamps from local model
  superwhisper  Superwhisper CLI for text + local faster-whisper word timing
  hyperframes   `hyperframes transcribe --json` (if installed)
  timing        import legacy Content HQ timing.json
  srt           import an SRT file (word times interpolated inside cues)
  auto          local when importable, otherwise superwhisper
"""

import difflib
import importlib.util
import json
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from .errors import CutlineError, InputError, MissingToolError, StateError
from .model import now_iso
from .timecode import parse_time
from .transcript import SENTENCE_END_RE, join_words, normalize_token, validate_transcript

DEFAULT_WHISPER_MODEL = os.environ.get("CUTLINE_WHISPER_MODEL", "base.en")


def _has_module(name):
    return importlib.util.find_spec(name) is not None


def available_engines():
    engines = []
    if _has_module("faster_whisper"):
        engines.append("local")
    if shutil.which("superwhisper"):
        engines.append("superwhisper")
    return engines


def transcribe_file(audio_path, *, engine="auto", model=None, language="en", timing_path=None, srt_path=None):
    audio_path = Path(audio_path).expanduser().resolve()
    if engine == "timing":
        if timing_path is None:
            raise InputError("--timing PATH is required with --engine timing")
        return import_timing_json(Path(timing_path))
    if engine == "srt":
        if srt_path is None:
            raise InputError("--srt PATH is required with --engine srt")
        return import_srt(Path(srt_path))
    if not audio_path.is_file():
        raise InputError(f"Audio file not found: {audio_path}")
    if engine == "auto":
        engine = "local" if _has_module("faster_whisper") else ("superwhisper" if shutil.which("superwhisper") else "local")
    if engine == "local":
        return transcribe_local(audio_path, model=model, language=language)
    if engine == "superwhisper":
        return transcribe_superwhisper(audio_path, model=model, language=language)
    if engine == "hyperframes":
        return transcribe_hyperframes(audio_path, model=model, language=language)
    raise InputError("--engine must be auto, local, superwhisper, hyperframes, timing, or srt")


def _finalize(data, words):
    words = sorted(words, key=lambda w: (w["start_ms"], w["end_ms"]))
    clean = []
    for i, word in enumerate(words):
        text = " ".join(str(word.get("text", "")).split())
        if not text:
            continue
        start = max(0, int(word["start_ms"]))
        end = max(start, int(word["end_ms"]))
        item = {"id": f"w{len(clean) + 1:04d}", "text": text, "start_ms": start, "end_ms": end}
        if word.get("prob") is not None:
            item["prob"] = round(float(word["prob"]), 3)
        clean.append(item)
    data["words"] = clean
    data["text"] = join_words(w["text"] for w in clean)
    data.setdefault("segments", [])
    data["created_at"] = now_iso()
    return validate_transcript(data)


def _load_whisper(model_name, language):
    try:
        from faster_whisper import WhisperModel
    except ImportError as exc:
        raise MissingToolError(
            "faster-whisper is not available in this Python. "
            "Use cutline/.venv/bin/python or run cutline/bin/cutline."
        ) from exc
    model_name = model_name or DEFAULT_WHISPER_MODEL
    errors = []
    for local_only in (True, False):
        try:
            model = WhisperModel(
                model_name, device="cpu", compute_type="int8",
                local_files_only=local_only,
            )
            return model, model_name
        except Exception as exc:  # model missing or network unavailable
            errors.append(f"{'local' if local_only else 'download'}: {exc}")
    raise CutlineError(
        f"Could not load faster-whisper model {model_name!r} ({'; '.join(errors)[:400]}). "
        "Pre-download it into the Hugging Face cache or pass --model.",
        code="transcription_unavailable", exit_code=3,
    )


def transcribe_local(audio_path, *, model=None, language="en"):
    from .media import decode_audio, probe_audio

    probe = probe_audio(audio_path)
    samples = decode_audio(audio_path, 16000)
    loaded, model_name = _load_whisper(model, language)
    lang = None if model_name.endswith(".en") and language in (None, "", "auto") else (language or None)
    segments_iter, info = loaded.transcribe(
        samples,
        word_timestamps=True,
        vad_filter=True,
        language=lang,
        beam_size=5,
    )
    words = []
    segments = []
    duration_ms = int(round(len(samples) / 16000 * 1000))
    for seg in segments_iter:
        seg_words = []
        for w in seg.words or []:
            start = max(0, min(duration_ms, int(round(w.start * 1000))))
            end = max(start, min(duration_ms, int(round(w.end * 1000))))
            if end <= start:
                end = min(duration_ms, start + 30) if start < duration_ms else start
            item = {"text": w.word.strip(), "start_ms": start, "end_ms": end, "prob": w.probability}
            if item["text"]:
                words.append(item)
                seg_words.append(item)
        if seg_words:
            segments.append({
                "start_ms": seg_words[0]["start_ms"],
                "end_ms": seg_words[-1]["end_ms"],
                "text": join_words(w["text"] for w in seg_words),
            })
    if not words:
        raise CutlineError("No speech was detected in the audio", code="empty_transcript")
    data = {
        "version": 1,
        "engine": "local",
        "model": model_name,
        "language": getattr(info, "language", language) or language,
        "audio": {"file": audio_path.name, "duration_ms": probe["duration_ms"]},
        "segments": segments,
    }
    return _finalize(data, words)


def _superwhisper_text(audio_path):
    exe = shutil.which("superwhisper")
    if not exe:
        raise MissingToolError("superwhisper CLI is not on PATH")
    proc = subprocess.run(
        [exe, "transcribe", str(audio_path)], capture_output=True, text=True, timeout=600
    )
    if proc.returncode != 0:
        raise CutlineError(
            f"superwhisper transcribe failed: {(proc.stderr or proc.stdout).strip()[:300]}",
            code="superwhisper_failed",
        )
    session_id = None
    try:
        payload = json.loads(proc.stdout.strip().splitlines()[-1])
        session_id = payload.get("session_id")
    except Exception:
        pass
    read_cmd = [exe, "read"] + ([str(session_id)] if session_id is not None else [])
    read_proc = subprocess.run(read_cmd, capture_output=True, text=True, timeout=30)
    if read_proc.returncode != 0:
        raise CutlineError(f"superwhisper read failed: {read_proc.stderr.strip()[:300]}", code="superwhisper_failed")
    try:
        record = json.loads(read_proc.stdout)
    except json.JSONDecodeError as exc:
        raise CutlineError(f"superwhisper returned non-JSON output: {exc}", code="superwhisper_failed") from exc
    text = (record.get("text") or record.get("prepared") or "").strip()
    if not text:
        raise CutlineError("superwhisper returned empty text", code="empty_transcript")
    return text, record


def _token_spans(timed_words):
    spans = []
    for wi, word in enumerate(timed_words):
        parts = normalize_token(word["text"]) or [word["text"].lower()]
        for part in parts:
            spans.append((part, int(word["start_ms"]), int(word["end_ms"]), wi))
    return spans


def align_text_to_words(text, timed_words, fallback_duration_ms=0):
    """Fuse authoritative script text onto a word-level timing grid.

    Keeps the timing grid from `timed_words` and replaces its spellings with
    the words from `text`. Handles one-to-many corrections (for example ASR
    hears "side car" where the script says "sidecar") by spanning the merged
    group, and many-to-one splits by dividing the spoken span proportionally.
    Unmatched script words are interpolated between their timed neighbors.
    """
    tokens = [t for t in str(text).split() if t.strip()]
    if not tokens:
        return []
    sw_norm = []
    for ti, token in enumerate(tokens):
        parts = normalize_token(token) or [token.lower()]
        for part in parts:
            sw_norm.append((part, ti))
    timed = _token_spans(timed_words)
    matcher = difflib.SequenceMatcher(
        a=[t[0] for t in timed], b=[t[0] for t in sw_norm], autojunk=False
    )
    times = [None] * len(sw_norm)

    def spread(start, end, indices, weights):
        total = float(sum(weights)) or float(len(indices))
        cursor = float(start)
        span = max(0, end - start)
        for idx, weight in zip(indices, weights):
            if idx == indices[-1]:
                nxt = float(end)
            else:
                nxt = cursor + span * (weight / total)
            times[idx] = (int(round(cursor)), max(int(round(cursor)), int(round(nxt))))
            cursor = nxt

    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            for k in range(i2 - i1):
                _tok, st, en, _wi = timed[i1 + k]
                times[j1 + k] = (st, en)
        elif tag == "replace":
            if i1 == i2 or j1 == j2:
                continue
            start = timed[i1][1]
            end = timed[i2 - 1][2]
            weights = [max(1, len(sw_norm[j][0])) for j in range(j1, j2)]
            spread(start, end, list(range(j1, j2)), weights)
    # Interpolate unassigned tokens between their nearest timed neighbors.
    total_tokens = len(sw_norm)
    j = 0
    while j < total_tokens:
        if times[j] is not None:
            j += 1
            continue
        run_start = j
        while j < total_tokens and times[j] is None:
            j += 1
        run_end = j
        prev_end = 0
        for p in range(run_start - 1, -1, -1):
            if times[p] is not None:
                prev_end = times[p][1]
                break
        next_start = None
        for q in range(run_end, total_tokens):
            if times[q] is not None:
                next_start = times[q][0]
                break
        if next_start is None or next_start <= prev_end:
            next_start = prev_end + 180 * (run_end - run_start)
        spread(prev_end, next_start, list(range(run_start, run_end)),
               [1] * (run_end - run_start))
    # Collapse normalized pieces back into original whitespace tokens,
    # spanning the full time of all pieces in a token.
    out = []
    for ti, token in enumerate(tokens):
        pieces = [k for k, (_norm, owner) in enumerate(sw_norm) if owner == ti]
        if not pieces:
            # Punctuation-only token: park it just after the previous word.
            prev_end = out[-1]["end_ms"] if out else 0
            st, en = prev_end, prev_end + 60
        else:
            st = min(times[k][0] for k in pieces)
            en = max(times[k][1] for k in pieces)
            en = max(st, en)
        out.append({"text": token, "start_ms": st, "end_ms": en})
    # Ensure monotonic, non-overlapping order.
    out.sort(key=lambda w: (w["start_ms"], w["end_ms"]))
    for i in range(1, len(out)):
        if out[i]["start_ms"] < out[i - 1]["start_ms"]:
            out[i]["start_ms"] = out[i - 1]["start_ms"]
        out[i]["end_ms"] = max(out[i]["end_ms"], out[i]["start_ms"])
    return out


def transcribe_superwhisper(audio_path, *, model=None, language="en"):
    text, record = _superwhisper_text(audio_path)
    try:
        timed = transcribe_local(audio_path, model=model, language=language)
    except Exception as exc:
        raise CutlineError(
            "Superwhisper CLI returns text only, with no word timings. Local word timing "
            f"was unavailable ({exc}). Install faster-whisper or use --engine local.",
            code="word_timing_unavailable", exit_code=3,
        ) from exc
    words = align_text_to_words(text, timed["words"], timed.get("audio", {}).get("duration_ms", 0))
    data = {
        "version": 1,
        "engine": "superwhisper",
        "model": record.get("voiceModelID") or record.get("languageModelID") or "superwhisper",
        "language": record.get("language") or language,
        "audio": timed.get("audio"),
        "segments": [],
        "timing_source": {"engine": "local", "model": timed.get("model")},
    }
    return _finalize(data, words)


def transcribe_hyperframes(audio_path, *, model=None, language="en"):
    exe = shutil.which("hyperframes")
    if not exe:
        local = Path(__file__).resolve().parents[3] / "pipeline" / "engines" / "experiments" / "hyperframes" / "node_modules" / ".bin" / "hyperframes"
        if local.exists():
            exe = str(local)
    if not exe:
        raise MissingToolError("hyperframes CLI is not installed")
    with tempfile.TemporaryDirectory(prefix="cutline-hf-transcribe-") as td:
        cmd = [exe, "transcribe", str(audio_path), "--engine", "whisper", "--json", "--out", td]
        if model:
            cmd += ["--model", model]
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
        if proc.returncode != 0:
            raise CutlineError(f"hyperframes transcribe failed: {(proc.stderr or proc.stdout).strip()[:300]}", code="hyperframes_transcribe_failed")
        transcript_path = Path(td) / "transcript.json"
        if not transcript_path.exists():
            raise CutlineError("hyperframes transcribe did not write transcript.json", code="hyperframes_transcribe_failed")
        raw = json.loads(transcript_path.read_text(encoding="utf-8"))
    words = []
    for w in raw.get("words") or raw.get("transcript", {}).get("words") or []:
        words.append({
            "text": w.get("text") or w.get("word") or "",
            "start_ms": int(round(float(w.get("start", 0)) * 1000)),
            "end_ms": int(round(float(w.get("end", 0)) * 1000)),
            "prob": w.get("probability") or w.get("prob"),
        })
    data = {"version": 1, "engine": "hyperframes", "model": model or "auto", "language": language, "audio": None, "segments": []}
    return _finalize(data, words)


def _spread_words(text, start_ms, end_ms):
    tokens = [t for t in str(text).split() if t.strip()]
    if not tokens:
        return []
    weights = [max(1, len(re.sub(r"[^A-Za-z0-9]", "", t))) for t in tokens]
    total = sum(weights)
    span = max(1, end_ms - start_ms)
    out = []
    cursor = start_ms
    for i, (token, weight) in enumerate(zip(tokens, weights)):
        if i == len(tokens) - 1:
            end = end_ms
        else:
            end = cursor + int(round(span * weight / total))
        out.append({"text": token, "start_ms": int(cursor), "end_ms": max(int(cursor) + 1, int(end))})
        cursor = end
    return out


def import_timing_json(path):
    path = Path(path)
    if not path.is_file():
        raise InputError(f"timing.json not found: {path}")
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise StateError(f"Invalid timing.json: {exc}") from exc
    paragraphs = raw.get("paragraphs") or []
    sentences = []
    for para in paragraphs:
        for sent in para.get("sentences") or [para]:
            sentences.append(sent)
    if not sentences and raw.get("sentences"):
        sentences = raw["sentences"]
    words = []
    for sent in sentences:
        start = int(round(float(sent.get("start", 0)) * 1000))
        end = int(round(float(sent.get("end", 0)) * 1000))
        words.extend(_spread_words(sent.get("text", ""), start, max(start + 1, end)))
    if not words:
        raise StateError(f"No sentences found in {path}")
    data = {
        "version": 1, "engine": "timing", "model": "legacy-timing.json", "language": "en",
        "audio": {"file": raw.get("audio"), "duration_ms": int(round(float(raw.get("audio_duration", 0)) * 1000)) or None},
        "segments": [], "timing_source": {"note": "word times interpolated inside sentence times"},
    }
    return _finalize(data, words)


def parse_srt_time(text):
    m = re.match(r"(\d+):(\d+):(\d+)[,.](\d+)", text.strip())
    if not m:
        raise InputError(f"Invalid SRT timestamp: {text!r}")
    h, mi, s, ms = m.groups()
    return int(h) * 3600000 + int(mi) * 60000 + int(s) * 1000 + int(ms.ljust(3, "0")[:3])


def import_srt(path):
    path = Path(path)
    if not path.is_file():
        raise InputError(f"SRT file not found: {path}")
    text = path.read_text(encoding="utf-8", errors="replace").replace("\r\n", "\n")
    words = []
    for block in re.split(r"\n\s*\n", text.strip()):
        lines = [line.strip() for line in block.split("\n") if line.strip()]
        if len(lines) < 2:
            continue
        timing_line = next((ln for ln in lines if "-->" in ln), None)
        if not timing_line:
            continue
        left, right = [p.strip() for p in timing_line.split("-->", 1)]
        start = parse_srt_time(left)
        end = parse_srt_time(right.split()[0])
        content = " ".join(ln for ln in lines[lines.index(timing_line) + 1:])
        words.extend(_spread_words(content, start, max(start + 1, end)))
    if not words:
        raise StateError(f"No cues found in {path}")
    data = {
        "version": 1, "engine": "srt", "model": "legacy-srt", "language": "en",
        "audio": None, "segments": [], "timing_source": {"note": "word times interpolated inside SRT cue times"},
    }
    return _finalize(data, words)
