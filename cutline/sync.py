"""Audio/caption/overlay/cut sync verification."""

from pathlib import Path

from .beats import nearest_beat
from .geometry import canvas, caption_layout
from .overlays import check_overlay_sync
from .timecode import fmt_time
from .transcript import compare_script, nearest_words, sentences_from_words


def _check(code, ok, severity, message, **extra):
    item = {
        "code": code,
        "ok": bool(ok),
        "severity": severity,
        "message": message,
    }
    item.update(extra)
    return item


def check_audio_duration(project, transcript):
    _, _, _, duration_ms = canvas(project)
    audio_info = (transcript or {}).get("audio") or {}
    measured = audio_info.get("duration_ms")
    if not measured and project.get("audio"):
        try:
            from .media import probe_audio
            probe = probe_audio(Path(project["_root"]) / project["audio"]) if project.get("_root") else None
            if probe:
                measured = probe["duration_ms"]
        except Exception:
            measured = None
    if not measured:
        return _check(
            "audio_duration", True, "warning",
            "No audio duration recorded; skipped audio/timeline drift check.",
            project_ms=duration_ms, audio_ms=None, delta_ms=None,
        )
    delta = int(measured) - int(duration_ms)
    abs_delta = abs(delta)
    if abs_delta <= 150:
        return _check(
            "audio_duration", True, "error",
            f"Audio and composition duration agree within {abs_delta} ms.",
            project_ms=duration_ms, audio_ms=int(measured), delta_ms=delta,
        )
    severity = "warning" if abs_delta <= 800 else "error"
    return _check(
        "audio_duration", False, severity,
        f"Audio is {measured / 1000:.2f}s but composition is {duration_ms / 1000:.2f}s "
        f"({delta:+d} ms drift). Fix the root data-duration or audio trim.",
        project_ms=duration_ms, audio_ms=int(measured), delta_ms=delta,
    )


def check_script(project, transcript):
    script_rel = project.get("script")
    if not script_rel:
        return None
    root = Path(project["_root"]) if project.get("_root") else None
    path = (root / script_rel) if root else Path(script_rel)
    if not path.is_file():
        return _check(
            "script_mismatch", False, "error",
            f"Project script file is missing: {script_rel}",
            mismatches=[], similarity=0.0,
        )
    script_text = path.read_text(encoding="utf-8")
    diff = compare_script(script_text, transcript.get("words") or [])
    if not diff["mismatches"]:
        return _check(
            "script_mismatch", True, "error",
            f"Spoken words match the script ({diff['script_tokens']} tokens, similarity 1.0).",
            **diff,
        )
    severity = "error" if diff["similarity"] < 0.90 else "warning"
    first = diff["mismatches"][0]
    if first["kind"] == "replace":
        detail = f"expected '{first['expected']}', heard '{first['spoken']}'"
    elif first["kind"] == "missing_from_audio":
        detail = f"missing from audio: '{first['expected']}'"
    else:
        detail = f"extra in audio: '{first['spoken']}'"
    where = f" at {first['start_ms'] / 1000:.1f}s" if first.get("start_ms") is not None else ""
    return _check(
        "script_mismatch", False, severity,
        f"Script vs audio differs at {len(diff['mismatches'])} spot(s) "
        f"(similarity {diff['similarity']:.2f}); first: {detail}{where}.",
        **diff,
    )


def check_scene_cuts(index, transcript):
    checks = []
    words = (transcript or {}).get("words") or []
    if not words:
        return checks
    boundaries = {}
    for scene in (index or {}).get("scenes") or []:
        for edge in (scene.get("start_ms"), scene.get("end_ms")):
            if edge is None or edge <= 0:
                continue
            boundaries.setdefault(int(edge), []).append(scene.get("id"))
    for boundary in sorted(boundaries):
        hit = None
        for word in words:
            w_start, w_end = word["start_ms"], word["end_ms"]
            if w_start + 60 < boundary < w_end - 60:
                hit = word
                break
        if hit:
            checks.append(_check(
                "cut_inside_word", False, "warning",
                f"Cut at {boundary / 1000:.1f}s lands inside word '{hit['text']}' "
                f"({hit['start_ms'] / 1000:.2f}-{hit['end_ms'] / 1000:.2f}s, scene {boundaries[boundary][0]}). "
                f"Move the cut to {hit['start_ms'] / 1000:.1f}s or {hit['end_ms'] / 1000:.1f}s.",
                time_ms=boundary,
                word=hit,
                scene=boundaries[boundary][0],
                refs=[{"selector": f"#{boundaries[boundary][0]}"}],
            ))
    return checks


def check_captions(project, state, transcript):
    checks = []
    cues = sorted(state["captions"].get("cues", []), key=lambda c: c["start_ms"])
    if not cues and state["captions"].get("enabled", True):
        if transcript.get("words"):
            checks.append(_check(
                "captions_missing", False, "warning",
                "Transcript words exist but captions are not built. Run `cutline captions build`.",
            ))
    for cue in cues:
        dur = cue["end_ms"] - cue["start_ms"]
        if dur < 600:
            checks.append(_check(
                "caption_too_short", False, "warning",
                f"Caption {cue['id']} shows for only {dur} ms: '{cue.get('text', '')}'. "
                "Extend its end_ms or merge it with the next cue.",
                time_ms=cue["start_ms"], end_ms=cue["end_ms"], caption_id=cue["id"],
            ))
    for prev, cur in zip(cues, cues[1:]):
        if cur["start_ms"] < prev["end_ms"]:
            checks.append(_check(
                "caption_overlap", False, "error",
                f"Captions {prev['id']} and {cur['id']} overlap by "
                f"{prev['end_ms'] - cur['start_ms']} ms around {fmt_time(cur['start_ms'])}. "
                "Trim one cue so only one caption is on screen.",
                time_ms=cur["start_ms"], end_ms=prev["end_ms"],
                caption_id=cur["id"], other_id=prev["id"],
            ))
    return checks


def _cut_points(index, state):
    cuts = {}
    for scene in (index or {}).get("scenes") or []:
        start = scene.get("start_ms")
        if start and int(start) > 0:
            cuts.setdefault(int(start), scene.get("id"))
    for tr in state.get("transitions") or []:
        at = int(tr.get("at_ms", 0))
        if at <= 0:
            continue
        if any(abs(at - existing) <= 40 for existing in cuts):
            continue
        cuts[at] = tr.get("scene")
    return cuts


def check_audio_start(project_data, index, transcript):
    audio = (index or {}).get("audio") or {}
    data_start = audio.get("data_start_ms")
    if data_start is not None and int(data_start) != 0:
        return _check(
            "audio_offset", False, "error",
            f"Voiceover audio starts at {int(data_start)} ms (data-start), but the transcript, captions, overlays "
            "and beats all assume audio starts at 0 ms. Set audio data-start to 0 or shift every timed item.",
            audio_start_ms=int(data_start), time_ms=int(data_start),
        )
    return None


def check_cut_sentence(project_data, state, transcript, index):
    """Cuts that sit in a gap between words inside a sentence (awkward midpoint cuts)."""
    checks = []
    words = (transcript or {}).get("words") or []
    sentences = sentences_from_words(words)
    if not sentences:
        return checks
    word_edges = sorted({int(w["start_ms"]) for w in words} | {int(w["end_ms"]) for w in words})
    for cut, scene_id in sorted(_cut_points(index, state).items()):
        if any(w["start_ms"] + 60 < cut < w["end_ms"] - 60 for w in words):
            continue  # reported as cut_inside_word
        sentence = next((s for s in sentences if s["start_ms"] + 80 < cut < s["end_ms"] - 80), None)
        if sentence is None:
            continue
        nearest = min((abs(cut - edge) for edge in word_edges), default=0)
        checks.append(_check(
            "cut_off_sentence", False, "warning",
            f"Cut at {cut / 1000:.3f}s ({cut} ms, scene {scene_id}) lands mid-sentence, {nearest} ms from the nearest "
            f"word boundary: \"{sentence['text'][:80]}\" ({sentence['start_ms']}-{sentence['end_ms']} ms). "
            "Move the cut to the sentence start, sentence end, or a pause.",
            time_ms=cut, scene=scene_id, sentence=sentence, nearest_word_edge_ms=nearest,
        ))
    return checks


def check_cut_beats(project_data, state, transcript, index, beats_data):
    checks = []
    beats = (beats_data or {}).get("beats") or []
    if not beats:
        return checks
    pauses = (beats_data or {}).get("pauses") or []
    for cut, scene_id in sorted(_cut_points(index, state).items()):
        if any(p["start_ms"] + 40 <= cut <= p["end_ms"] - 40 for p in pauses):
            continue
        hit = nearest_beat(beats, cut)
        if hit is None:
            continue
        delta = hit["delta_ms"]
        if abs(delta) > 150:
            checks.append(_check(
                "cut_off_beat", False, "warning",
                f"Cut at {cut} ms (scene {scene_id}) is {delta:+d} ms from the nearest vocal beat "
                f"{hit['id']} at {hit['time_ms']} ms and is not inside a pause. "
                "Snap it with `cutline align " + str(scene_id) + " --to-nearest-beat`.",
                time_ms=cut, scene=scene_id, nearest_beat_ms=hit["time_ms"], beat_id=hit["id"], delta_ms=delta,
            ))
    return checks


def check_caption_sync(project_data, state, transcript):
    checks = []
    words = (transcript or {}).get("words") or []
    if not words:
        return checks
    for cue in state["captions"].get("cues", []):
        overlapping = [w for w in words if w["end_ms"] > cue["start_ms"] and w["start_ms"] < cue["end_ms"]]
        if not overlapping:
            checks.append(_check(
                "caption_off_speech", False, "warning",
                f"Caption {cue['id']} is on screen {cue['start_ms']}-{cue['end_ms']} ms but covers no spoken word.",
                time_ms=cue["start_ms"], end_ms=cue["end_ms"], caption_id=cue["id"],
            ))
            continue
        first, last = overlapping[0], overlapping[-1]
        start_delta = int(first["start_ms"]) - int(cue["start_ms"])
        end_delta = int(last["end_ms"]) - int(cue["end_ms"])
        if abs(start_delta) > 350:
            checks.append(_check(
                "caption_drift", False, "warning",
                f"Caption {cue['id']} starts {start_delta:+d} ms from its first spoken word \"{first['text']}\" "
                f"(word {first['start_ms']} ms, caption {cue['start_ms']} ms).",
                time_ms=cue["start_ms"], end_ms=cue["end_ms"], caption_id=cue["id"],
                delta_ms=start_delta, word=first,
            ))
        elif abs(end_delta) > 800:
            checks.append(_check(
                "caption_drift", False, "warning",
                f"Caption {cue['id']} ends {end_delta:+d} ms from its last spoken word \"{last['text']}\" "
                f"(word ends {last['end_ms']} ms, caption ends {cue['end_ms']} ms).",
                time_ms=cue["end_ms"], end_ms=cue["end_ms"], caption_id=cue["id"],
                delta_ms=-end_delta, word=last,
            ))
    return checks


def run_sync(project_data, state, transcript, index, beats_data=None):
    """Run all sync checks. project_data is a plain dict; _root optional."""
    checks = [check_audio_duration(project_data, transcript)]
    offset = check_audio_start(project_data, index, transcript)
    if offset is not None:
        checks.append(offset)
    script = check_script(project_data, transcript)
    if script is not None:
        checks.append(script)
    for result in check_overlay_sync(project_data, state, transcript):
        checks.append(_check(
            result["code"], result["ok"], "error",
            result["message"],
            target_overlay=result.get("target"),
            expected_ms=result.get("expected_ms"),
            actual_ms=result.get("actual_ms"),
            delta_ms=result.get("delta_ms"),
            anchor_id=result.get("id"),
        ))
    checks.extend(check_scene_cuts(index, transcript))
    checks.extend(check_cut_sentence(project_data, state, transcript, index))
    checks.extend(check_cut_beats(project_data, state, transcript, index, beats_data))
    checks.extend(check_captions(project_data, state, transcript))
    checks.extend(check_caption_sync(project_data, state, transcript))
    return checks


def summarize(checks):
    errors = [c for c in checks if not c["ok"] and c["severity"] == "error"]
    warnings = [c for c in checks if not c["ok"] and c["severity"] == "warning"]
    return {
        "ok": not errors,
        "strict_ok": not errors and not warnings,
        "errors": len(errors),
        "warnings": len(warnings),
        "passed": len([c for c in checks if c["ok"]]),
        "total": len(checks),
    }
