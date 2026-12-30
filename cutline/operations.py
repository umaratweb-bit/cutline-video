"""High-level editing operations shared by the CLI and the inspector server."""

import copy
import hashlib
import json
import shutil
from pathlib import Path

from . import annotations as annotations_mod
from . import beats as beats_mod
from . import captions as captions_mod
from . import check as check_mod
from . import gaming as gaming_mod
from . import overlays as overlays_mod
from . import retention as retention_mod
from . import sync as sync_mod
from . import timeline as timeline_mod
from . import visual as visual_mod
from .engine_tools import _hf_env, find_hyperframes, snapshot
from .errors import ConflictError, CutlineError, InputError, NotFoundError, StateError
from .inspect import find as find_inspect, inspect_at
from .managed import apply_state
from .model import now_iso, validate_annotations
from .store import atomic_write_bytes, commit, read_revisions, undo, write_json
from .timecode import parse_time, seconds_str
from .transcriber import align_text_to_words, transcribe_file
from .transcript import (
    empty_transcript, join_words, load_transcript, resolve_phrase, save_transcript,
    sentences_from_words,
)


def _project_ctx(project):
    data = project.load_project()
    data = dict(data)
    data["_root"] = str(project.root)
    return data


def transcript_path(project):
    return project.meta / "transcript.json"


def cmd_transcribe(project, *, audio=None, engine="auto", model=None, language="en", timing=None, srt=None):
    data = project.load_project()
    if engine in ("timing", "srt"):
        result = transcribe_file(Path(timing or srt or "."), engine=engine, timing_path=timing, srt_path=srt)
        saved = save_transcript(project, result)
        return {"transcript": saved, "audio": None, "path": str(transcript_path(project))}
    audio_path = None
    if audio:
        candidate = Path(audio).expanduser()
        if candidate.is_absolute():
            audio_path = candidate.resolve()
        else:
            in_project = project.root / candidate
            audio_path = in_project.resolve() if in_project.is_file() else candidate.resolve()
    elif data.get("audio"):
        audio_path = project.root / data["audio"]
    if audio_path is None or not audio_path.is_file():
        raise InputError(
            "No audio file to transcribe. Pass AUDIO or adopt the project with --audio."
        )
    result = transcribe_file(audio_path, engine=engine, model=model, language=language)
    try:
        rel = audio_path.relative_to(project.root).as_posix()
    except ValueError:
        rel = str(audio_path)
    info = result.get("audio") or {}
    result["audio"] = {"file": rel, "duration_ms": info.get("duration_ms")}
    saved = save_transcript(project, result)
    return {"transcript": saved, "audio": str(audio_path), "path": str(transcript_path(project))}


def cmd_transcript_align(project, *, script=None):
    """Fuse the authoritative script text onto the existing word timing grid."""
    data = project.load_project()
    ref = script or data.get("script")
    if not ref:
        raise InputError(
            "No script configured. Pass --script PATH or adopt the project with --script."
        )
    candidate = Path(ref).expanduser()
    if not candidate.is_absolute():
        in_project = (project.root / candidate).resolve()
        in_cwd = (Path.cwd() / candidate).resolve()
        candidate = in_project if in_project.is_file() else in_cwd
    if not candidate.is_file():
        raise InputError(f"Script file not found: {ref}")
    transcript = load_transcript(project)
    if not transcript.get("words"):
        raise StateError("No transcript words. Run `cutline transcribe` before aligning to the script.")
    try:
        script_text = candidate.read_text(encoding="utf-8")
    except OSError as exc:
        raise StateError(f"Cannot read script {candidate}: {exc}") from exc
    if not script_text.strip():
        raise InputError(f"Script file is empty: {ref}")
    before = len(transcript["words"])
    aligned = align_text_to_words(script_text, transcript["words"])
    if not aligned:
        raise StateError("Script has no words to align")
    try:
        script_rel = candidate.relative_to(project.root).as_posix()
    except ValueError:
        script_rel = str(candidate)
    transcript["words"] = aligned
    transcript["text"] = join_words(w["text"] for w in aligned)
    transcript["alignment"] = {
        "source": "script",
        "script": script_rel,
        "at": now_iso(),
        "words_before": before,
        "words_after": len(aligned),
    }
    saved = save_transcript(project, transcript)
    return {
        "transcript": saved,
        "script": script_rel,
        "words_before": before,
        "words_after": len(aligned),
        "path": str(transcript_path(project)),
    }


def cmd_captions_build(project, *, max_chars=None, max_ms=3600, min_ms=900, max_lines=None, enabled=True):
    data = project.load_project()
    transcript = load_transcript(project)
    if not transcript.get("words"):
        raise StateError("No transcript words. Run `cutline transcribe` before `cutline captions build`.")

    def mutate(state):
        cues = captions_mod.build_cues(
            data, state, transcript,
            max_chars=max_chars, max_ms=max_ms, min_ms=min_ms, max_lines=max_lines,
        )
        state["captions"]["enabled"] = bool(enabled)
        state["captions"]["cues"] = cues
        if max_chars is not None:
            state["captions"]["max_chars"] = int(max_chars)
        return state

    result = commit(project, "captions build", state_mutator=mutate)
    return {"cues": result["state"]["captions"]["cues"], "state": result["state"], "revision": result.get("revision")}


def _find_cue(state, cue_id):
    for cue in state["captions"]["cues"]:
        if cue["id"] == cue_id:
            return cue
    raise NotFoundError(f"Caption not found: {cue_id}", code="caption_not_found")


def cmd_caption_update(project, cue_id, *, text=None, start_ms=None, end_ms=None):
    def mutate(state):
        cue = _find_cue(state, cue_id)
        if text is not None:
            new_text = " ".join(str(text).split())
            if not new_text:
                raise InputError("Caption text cannot be empty")
            cue["text"] = new_text
            cue["edited"] = True
        if start_ms is not None:
            cue["start_ms"] = int(start_ms)
        if end_ms is not None:
            cue["end_ms"] = int(end_ms)
        if cue["end_ms"] <= cue["start_ms"]:
            raise InputError(f"Caption end ({cue['end_ms']} ms) must be after start ({cue['start_ms']} ms)")
        cue["edited"] = True
        return state

    result = commit(project, f"caption update {cue_id}", state_mutator=mutate)
    return {"cue": _find_cue(result["state"], cue_id), "state": result["state"], "revision": result.get("revision")}


def cmd_caption_remove(project, cue_id):
    def mutate(state):
        _find_cue(state, cue_id)
        state["captions"]["cues"] = [c for c in state["captions"]["cues"] if c["id"] != cue_id]
        return state

    result = commit(project, f"caption remove {cue_id}", state_mutator=mutate)
    return {"removed": cue_id, "state": result["state"], "revision": result.get("revision")}


def _transcript(project):
    return load_transcript(project)


def cmd_overlay_add(project, **kwargs):
    transcript = _transcript(project)

    def mutate(state):
        overlays_mod.add_overlay(state, project.load_project(), transcript, **kwargs)
        return state

    result = commit(project, "overlay add", state_mutator=mutate)
    added = result["state"]["overlays"][-1]
    added = next((o for o in result["state"]["overlays"] if o["id"] == kwargs.get("overlay_id")), added)
    return {"overlay": added, "state": result["state"], "revision": result.get("revision")}


def cmd_overlay_update(project, overlay_id, **kwargs):
    transcript = _transcript(project)

    def mutate(state):
        overlays_mod.update_overlay(state, project.load_project(), transcript, overlay_id, **kwargs)
        return state

    result = commit(project, f"overlay update {overlay_id}", state_mutator=mutate)
    overlay = next(o for o in result["state"]["overlays"] if o["id"] == overlay_id)
    return {"overlay": overlay, "state": result["state"], "revision": result.get("revision")}


def cmd_overlay_remove(project, overlay_id):
    def mutate(state):
        overlays_mod.remove_overlay(state, overlay_id)
        return state

    result = commit(project, f"overlay remove {overlay_id}", state_mutator=mutate)
    return {"removed": overlay_id, "state": result["state"], "revision": result.get("revision")}


def cmd_overlay_find_space(project, *, text, style, start_ms=None, end_ms=None, from_word=None,
                           occurrence=1, offset_ms=0, hold_ms=2500):
    state = project.load_state()
    data = project.load_project()
    transcript = _transcript(project)
    if from_word:
        from .transcript import resolve_phrase
        hit = resolve_phrase(transcript.get("words") or [], from_word, occurrence=occurrence)
        start_ms = hit["start_ms"] + offset_ms
        end_ms = start_ms + hold_ms
    if start_ms is None or end_ms is None:
        raise InputError("find-space needs --from-word (with optional --hold) or --start and --end")
    if end_ms <= start_ms:
        raise InputError("End must be greater than start")
    candidates = overlays_mod.find_space(data, state, text, style, start_ms, end_ms)
    return {"start_ms": start_ms, "end_ms": end_ms, "text": text, "style": style, "candidates": candidates}


def cmd_apply(project):
    state = project.load_state()
    data = project.load_project()
    generated = apply_state(data, copy.deepcopy(state), project.root)
    desired_hashes = {rel: hashlib.sha256(content).hexdigest() for rel, content in generated.items()}
    changed = []
    for rel, content in generated.items():
        path = project.root / rel
        if not path.is_file() or path.read_bytes() != content:
            changed.append(rel)
    if not changed and state.get("managed", {}).get("files") == desired_hashes:
        return {
            "files": [],
            "managed": state.get("managed", {}),
            "revision": None,
            "unchanged": True,
        }

    def mutate(current):
        return current

    result = commit(project, "apply managed layer", state_mutator=mutate, apply=True)
    return {"files": result.get("files", []), "managed": result["state"].get("managed", {}), "revision": result.get("revision")}


def cmd_check(project, *, engine_check=False, strict=False, save=True, visual=False, visual_at=None,
              visual_elements=True, force_retention=False):
    data = _project_ctx(project)
    state = project.load_state()
    transcript = load_transcript(project)
    index = project.load_index(refresh=True)
    visual_report = None
    if visual:
        visual_report = visual_mod.run_visual(project, at_ms=visual_at, layout=visual_elements, save=True)
    beats_data = beats_mod.load_beats(project)
    gaming_active = gaming_mod.is_active(project)
    report = check_mod.build_issues(
        data, state, transcript, index,
        root=project.root, engine_check=engine_check, strict=strict,
        beats_data=beats_data, visual_report=visual_report,
        skip_sync=gaming_active,
    )
    if gaming_active:
        gissues = gaming_mod.check_issues(project)
        gsummary = {
            "error": sum(1 for i in gissues if i.get("severity") == "error"),
            "warning": sum(1 for i in gissues if i.get("severity") == "warning"),
            "info": sum(1 for i in gissues if i.get("severity") == "info"),
            "total": len(gissues),
        }
        report = retention_mod.merge_issues(report, gissues, meta={
            "gaming": {
                "active": True,
                "ok": gsummary["error"] == 0,
                "summary": gsummary,
                "plan": str(project.meta / "gaming.json"),
            },
        })
    if retention_mod.is_active(project) or force_retention:
        bundle = retention_mod.load_bundle(project)
        retention_issues = retention_mod.static_checks(project, bundle)
        ret_summary = {
            "error": sum(1 for i in retention_issues if i.get("severity") == "error"),
            "warning": sum(1 for i in retention_issues if i.get("severity") == "warning"),
            "info": sum(1 for i in retention_issues if i.get("severity") == "info"),
            "total": len(retention_issues),
        }
        report = retention_mod.merge_issues(report, retention_issues, meta={
            "retention": {
                "active": retention_mod.is_active(project),
                "mode": "static",
                "ok": ret_summary["error"] == 0,
                "skill_dir": bundle["skill_dir"],
                "summary": ret_summary,
            },
        })
    if save:
        write_json(project.meta / "issues.json", report)
    return report


def cmd_visual_check(project, *, at_ms=None, layout=True, save=True, timeout=300, force_retention=False):
    report = visual_mod.run_visual(project, at_ms=at_ms, layout=layout, save=save, timeout=timeout)
    if retention_mod.is_active(project) or force_retention:
        ret = retention_mod.run_retention(project, at_ms=at_ms, save=True, timeout=timeout)
        frame_issues = [i for i in ret["issues"] if i.get("source") == "retention_frames"]
        report = retention_mod.merge_issues(report, frame_issues, meta={
            "retention": {
                "active": retention_mod.is_active(project),
                "mode": ret.get("mode"),
                "at_ms": ret.get("at_ms"),
                "ok": ret.get("ok"),
                "skill_dir": ret.get("skill_dir"),
                "frames_checked": ret.get("frames_checked"),
                "summary": ret.get("summary"),
            },
        })
    return report


def cmd_retention_init(project, enabled=True):
    return retention_mod.init_skill(project, enabled=enabled)


def cmd_retention_check(project, *, at_ms=None, timeout=300):
    return retention_mod.run_retention(project, at_ms=at_ms, save=True, timeout=timeout)


def cmd_retention_status(project):
    active = retention_mod.is_active(project)
    out = {"active": active, "skill_dir": None, "rules": None}
    try:
        bundle = retention_mod.load_bundle(project)
    except CutlineError as exc:
        out["error"] = exc.message
        return out
    out["skill_dir"] = bundle["skill_dir"]
    out["rules"] = bundle["rules"]
    out["skill"] = bundle["meta"]
    if active:
        report_path = project.meta / "retention.json"
        if report_path.is_file():
            try:
                rep = json.loads(report_path.read_text(encoding="utf-8"))
                out["report"] = {
                    "ok": rep.get("ok"), "summary": rep.get("summary"),
                    "generated_at": rep.get("generated_at"), "frames_checked": rep.get("frames_checked"),
                    "mode": rep.get("mode"), "at_ms": rep.get("at_ms"),
                }
            except (OSError, json.JSONDecodeError):
                pass
    return out


def cmd_inspect(project, time_ms, point=None):
    data = project.load_project()
    try:
        beats_data = beats_mod.load_beats(project)
    except CutlineError:
        beats_data = None
    visual_data = None
    vpath = project.meta / "visual.json"
    if vpath.is_file():
        try:
            visual_data = json.loads(vpath.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            visual_data = None
    return inspect_at(
        data, project.load_state(), load_transcript(project), project.load_index(), time_ms,
        point=point, beats=beats_data, visual=visual_data,
    )


def cmd_find(project, query, transcript=None, index=None):
    return find_inspect(project.load_project(), transcript or load_transcript(project), index or project.load_index(), query)


def cmd_sync_check(project):
    data = _project_ctx(project)
    if gaming_mod.is_active(project):
        checks = gaming_mod.sync_checks(project)
        return {"checks": checks, "summary": sync_mod.summarize(checks), "gaming": True}
    checks = sync_mod.run_sync(data, project.load_state(), load_transcript(project), project.load_index(refresh=True))
    return {"checks": checks, "summary": sync_mod.summarize(checks)}


def cmd_frame(project, time_ms, out_path, zoom=None):
    data = project.load_project()
    return snapshot(data, project.root, time_ms, out_path, zoom=zoom)


def cmd_handoff(project, *, visual=True, visual_at=None, engine_check=False):
    data = project.load_project()
    report = cmd_check(project, engine_check=engine_check, strict=False, save=False, visual=visual, visual_at=visual_at)
    retention_active = retention_mod.is_active(project)
    retention_summary = {"active": retention_active}
    if retention_active and visual:
        ret = retention_mod.run_retention(project, at_ms=visual_at, save=True)
        report = retention_mod.merge_issues(report, ret["issues"], meta={
            "retention": {
                "active": True, "ok": ret.get("ok"), "mode": ret.get("mode"), "at_ms": ret.get("at_ms"),
                "skill_dir": ret.get("skill_dir"), "frames_checked": ret.get("frames_checked"),
                "summary": ret.get("summary"),
            },
        })
        retention_summary = report["retention"]
    elif retention_active:
        retention_summary = report.get("retention") or {"active": True}
    errors = report["summary"]["error"]
    warnings = report["summary"]["warning"]
    retention_ok = True if not retention_active else bool(retention_summary.get("ok", True))
    ready = errors == 0 and warnings == 0 and retention_ok
    root = project.root
    width, height, fps, duration_ms = (
        data["canvas"]["width"], data["canvas"]["height"], data["canvas"]["fps"], data["canvas"]["duration_ms"],
    )
    if data["engine"] == "hyperframes":
        hf = find_hyperframes(root) or "hyperframes"
        output = str(root.parent / f"{root.name}.mp4")
        argv = [hf, "render", "--output", output]
        chrome = _hf_env().get("CHROME_PATH") or "/usr/bin/chromium"
        shell = f'cd "{root}" && CHROME_PATH="{chrome}" "{hf}" render --output "{output}"'
        note = "Run this later, outside Cutline, after human approval. Cutline never renders video."
    else:
        output = str(root.parent / f"{root.name}.mp4")
        comp = None
        try:
            comp = project.load_index().get("composition_id")
        except Exception:
            pass
        comp = comp or "main"
        shell = f'cd "{root}" && npx remotion render "{data["entry"]}" "{comp}" "{output}"'
        argv = ["npx", "remotion", "render", data["entry"], comp, output]
        note = "Integrate src/cutline/ManagedLayer.jsx into the composition before rendering. Cutline never renders video."
    existing_videos = [
        str(p.relative_to(root)) for p in root.rglob("*")
        if p.is_file() and p.suffix.lower() in (".mp4", ".mov", ".webm", ".mkv")
        and ".cutline" not in p.parts and "node_modules" not in p.parts
    ]
    result = {
        "ready": ready,
        "gates": {
            "errors": errors, "warnings": warnings,
            "strict_ok": report["summary"]["error"] == 0 and warnings == 0,
            "retention_ok": retention_ok,
        },
        "issues": report["issues"],
        "engine": data["engine"],
        "canvas": {"width": width, "height": height, "fps": fps, "duration_ms": duration_ms},
        "output": output,
        "argv": argv,
        "shell": shell,
        "note": note,
        "existing_videos": existing_videos,
        "engine_check": report.get("engine_check"),
    }
    if report.get("visual") is not None:
        result["visual"] = report["visual"]
    if retention_active or report.get("retention") is not None:
        result["retention"] = retention_summary
    if report.get("gaming") is not None:
        result["gaming"] = report["gaming"]
    return result


def cmd_apply_and_check(project, *, engine_check=False, strict=False):
    apply_result = cmd_apply(project)
    report = cmd_check(project, engine_check=engine_check, strict=strict)
    return {"apply": apply_result, "check": report}


# ---------------------------------------------------------------------------
# Beats / sentences (perception)
# ---------------------------------------------------------------------------

def cmd_beats_extract(project, *, audio=None):
    data = beats_mod.extract_beats(project, audio)
    return {
        "beats": data["beats"],
        "speech_segments": data["speech_segments"],
        "pauses": data["pauses"],
        "tempo_bpm": data.get("tempo_bpm"),
        "duration_ms": data["duration_ms"],
        "audio": data.get("audio"),
        "count": len(data["beats"]),
        "speech_segments_count": len(data["speech_segments"]),
        "pauses_count": len(data["pauses"]),
        "path": str(project.meta / "beats.json"),
    }


def cmd_beats_list(project, *, from_ms=None, to_ms=None):
    data = beats_mod.load_beats(project)
    beats = data.get("beats") or []
    if from_ms is not None:
        beats = [b for b in beats if b["time_ms"] >= from_ms]
    if to_ms is not None:
        beats = [b for b in beats if b["time_ms"] < to_ms]
    segments = data.get("speech_segments") or []
    pauses = data.get("pauses") or []
    return {
        "beats": beats, "count": len(beats), "total_beats": len(data.get("beats") or []),
        "speech_segments": [s for s in segments if (from_ms is None or s["end_ms"] >= from_ms) and (to_ms is None or s["start_ms"] < to_ms)],
        "pauses": [p for p in pauses if (from_ms is None or p["end_ms"] >= from_ms) and (to_ms is None or p["start_ms"] < to_ms)],
        "tempo_bpm": data.get("tempo_bpm"), "duration_ms": data.get("duration_ms"),
        "audio": data.get("audio"),
    }


# ---------------------------------------------------------------------------
# Timeline edits: cut, transition, animate, shift, align
# ---------------------------------------------------------------------------

def cmd_cut(project, scene_id, new_start_ms, *, dry_run=False):
    result = timeline_mod.move_cut(project, scene_id, int(new_start_ms), dry_run=dry_run)
    if not dry_run and result.get("revision"):
        result["state"] = project.load_state()
    return result


def _validate_transition_layout(state, duration_ms, *, ignore_id=None):
    transitions = [t for t in state.get("transitions") or [] if t["id"] != ignore_id]
    new_tr = None
    for tr in state.get("transitions") or []:
        if tr["id"] == ignore_id:
            new_tr = tr
    if new_tr is not None:
        transitions.append(new_tr)
    for tr in transitions:
        if tr["at_ms"] + tr["duration_ms"] > duration_ms:
            raise InputError(
                f"Transition {tr['id']} ends at {tr['at_ms'] + tr['duration_ms']} ms, past the composition duration {duration_ms} ms"
            )
    ordered = sorted(transitions, key=lambda t: (t["at_ms"], t["id"]))
    for prev, cur in zip(ordered, ordered[1:]):
        if cur["at_ms"] < prev["at_ms"] + prev["duration_ms"]:
            raise ConflictError(
                f"Transition {cur['id']} ({cur['at_ms']}-{cur['at_ms'] + cur['duration_ms']} ms) would overlap "
                f"transition {prev['id']} ({prev['at_ms']}-{prev['at_ms'] + prev['duration_ms']} ms). "
                "Shorten one transition or keep them at separate cuts.",
                details={"conflict_with": prev["id"]},
            )


def cmd_transition_add(project, scene, *, kind="fade", duration_ms=500, from_scene=None):
    data = project.load_project()
    index = project.load_index(refresh=True)
    holder = {}

    def mutate(state):
        added = timeline_mod.add_transition(state, data, index, scene=scene, kind=kind, duration_ms=int(duration_ms), from_scene=from_scene)
        _validate_transition_layout(state, data["canvas"]["duration_ms"])
        holder["transition"] = added
        return state

    result = commit(project, f"transition add {scene} {kind} {int(duration_ms)}ms", state_mutator=mutate)
    tr = holder.get("transition")
    return {"transition": tr, "transitions": result["state"].get("transitions", []), "revision": result.get("revision")}


def cmd_transition_list(project, *, at_ms=None):
    state = project.load_state()
    transitions = state.get("transitions") or []
    if at_ms is not None:
        transitions = [t for t in transitions if t["at_ms"] <= at_ms < t["at_ms"] + t["duration_ms"]]
    return {"transitions": transitions, "count": len(transitions)}


def cmd_transition_update(project, transition_id, *, kind=None, duration_ms=None, at_ms=None, from_scene=None, scene=None):
    data = project.load_project()
    if kind is None and duration_ms is None and at_ms is None and from_scene is None and scene is None:
        raise InputError("transition update needs at least one of --kind, --duration, --at, --from-scene, --scene")

    def mutate(state):
        timeline_mod.update_transition(
            state, transition_id, kind=kind,
            duration_ms=int(duration_ms) if duration_ms is not None else None,
            at_ms=int(at_ms) if at_ms is not None else None,
            from_scene=from_scene, scene=scene,
        )
        _validate_transition_layout(state, data["canvas"]["duration_ms"], ignore_id=transition_id)
        return state

    result = commit(project, f"transition update {transition_id}", state_mutator=mutate)
    return {"transition": timeline_mod.get_transition(result["state"], transition_id), "transitions": result["state"].get("transitions", []), "revision": result.get("revision")}


def cmd_transition_remove(project, transition_id):
    def mutate(state):
        timeline_mod.remove_transition(state, transition_id)
        return state

    result = commit(project, f"transition remove {transition_id}", state_mutator=mutate)
    return {"removed": transition_id, "transitions": result["state"].get("transitions", []), "revision": result.get("revision")}


def _split_target(target):
    raw = str(target)
    if ":" in raw:
        kind, ident = raw.split(":", 1)
        return kind.strip().lower(), ident.strip()
    return None, raw


def _resolve_anim_target(state, target):
    kind, ident = _split_target(target)
    if kind in (None, "overlay") and any(o["id"] == ident for o in state.get("overlays", [])):
        return "overlay", ident
    if kind in (None, "caption") and any(c["id"] == ident for c in state["captions"].get("cues", [])):
        return "caption", ident
    raise NotFoundError(f"Animation target not found: {target}. Use overlay:<id> or caption:<id>.", code="target_not_found")


def cmd_animate(project, target, *, preset="fade-up", in_ms=300, out_ms=200, clear=False):
    def mutate(state):
        kind, ident = _resolve_anim_target(state, target)
        items = state["overlays"] if kind == "overlay" else state["captions"]["cues"]
        item = next(i for i in items if i["id"] == ident)
        if clear:
            item.pop("animation", None)
            return state
        if preset == "none":
            item.pop("animation", None)
            return state
        from .model import ANIMATION_PRESETS
        if preset not in ANIMATION_PRESETS:
            raise InputError(f"Animation preset must be one of: {', '.join(ANIMATION_PRESETS)}")
        in_val, out_val = int(in_ms), int(out_ms)
        if in_val < 0 or out_val < 0:
            raise InputError("in_ms and out_ms must be non-negative")
        dur = item["end_ms"] - item["start_ms"]
        if in_val + out_val > dur:
            raise InputError(f"in_ms + out_ms ({in_val + out_val} ms) exceeds item duration ({dur} ms). Lower one of them.")
        item["animation"] = {"preset": preset, "in_ms": in_val, "out_ms": out_val}
        return state

    result = commit(project, f"animate {target} {preset if not clear else 'clear'}", state_mutator=mutate)
    kind, ident = _resolve_anim_target(result["state"], target)
    items = result["state"]["overlays"] if kind == "overlay" else result["state"]["captions"]["cues"]
    item = next(i for i in items if i["id"] == ident)
    return {"kind": kind, "id": ident, "animation": item.get("animation"), "item": item, "revision": result.get("revision")}


def cmd_shift(project, target, delta_ms, *, dry_run=False):
    data = project.load_project()
    duration_ms = data["canvas"]["duration_ms"]
    delta_ms = int(delta_ms)
    kind, ident = _split_target(target)
    if kind is None:
        state = project.load_state()
        index = project.load_index(refresh=True)
        if any(t["id"] == ident for t in state.get("transitions") or []):
            kind = "transition"
        elif any(o["id"] == ident for o in state.get("overlays", [])):
            kind = "overlay"
        elif any(c["id"] == ident for c in state["captions"].get("cues", [])):
            kind = "caption"
        elif any(s["id"] == ident for s in index.get("scenes") or []):
            kind = "scene"
        else:
            raise NotFoundError(f"Target not found: {target}. Use overlay:<id>, caption:<id>, scene:<id>, transition:<id>, or a plain id.", code="target_not_found")
    if kind == "scene":
        index = project.load_index(refresh=True)
        scene = next((s for s in index.get("scenes") or [] if s["id"] == ident), None)
        if scene is None:
            raise NotFoundError(f"Scene not found: {ident}", code="scene_not_found")
        if int(scene["start_ms"]) == 0:
            raise InputError(f"Scene {ident} starts at 0; it cannot shift.")
        result = cmd_cut(project, ident, int(scene["start_ms"]) + delta_ms, dry_run=dry_run)
        return {"changed": result.get("changed", True), "target_kind": "scene", "target_id": ident, "delta_ms": delta_ms, "dry_run": bool(dry_run), **result}

    holder = {}

    def mutate(state):
        if kind == "transition":
            tr = timeline_mod.get_transition(state, ident)
            before = tr["at_ms"]
            candidate = {**tr, "at_ms": before + delta_ms}
            if candidate["at_ms"] < 0:
                raise InputError(f"Transition {ident} cannot move to {candidate['at_ms']} ms (before 0)")
            tr["at_ms"] = candidate["at_ms"]
            _validate_transition_layout(state, duration_ms, ignore_id=ident)
            holder.update({"from_ms": before, "to_ms": tr["at_ms"], "item": tr, "transition": tr})
        elif kind == "overlay":
            ov = overlays_mod._get_overlay(state, ident)
            start, end = ov["start_ms"] + delta_ms, ov["end_ms"] + delta_ms
            if start < 0 or end > duration_ms:
                raise InputError(f"Overlay {ident} shifted by {delta_ms:+d} ms would run {start}-{end} ms, outside 0-{duration_ms} ms")
            before = ov["start_ms"]
            ov["start_ms"], ov["end_ms"] = start, end
            drive = ov.get("drive") or {}
            if drive.get("mode") == "word":
                drive["offset_ms"] = int(drive.get("offset_ms", 0)) + delta_ms
            overlays_mod._upsert_anchor(state, ov)
            holder.update({"from_ms": before, "to_ms": start, "item": ov})
        elif kind == "caption":
            cue = _find_cue(state, ident)
            start, end = cue["start_ms"] + delta_ms, cue["end_ms"] + delta_ms
            if start < 0 or end > duration_ms:
                raise InputError(f"Caption {ident} shifted by {delta_ms:+d} ms would run {start}-{end} ms, outside 0-{duration_ms} ms")
            for other in state["captions"]["cues"]:
                if other["id"] != ident and start < other["end_ms"] and end > other["start_ms"]:
                    raise ConflictError(
                        f"Caption {ident} shifted by {delta_ms:+d} ms would overlap caption {other['id']} "
                        f"({other['start_ms']}-{other['end_ms']} ms).",
                        details={"collision": other["id"]},
                    )
            before = cue["start_ms"]
            cue["start_ms"], cue["end_ms"] = start, end
            holder.update({"from_ms": before, "to_ms": start, "item": cue})
        else:
            raise InputError(f"Unknown shift target kind: {kind}")
        return state

    if dry_run:
        state = copy.deepcopy(project.load_state())
        mutate(state)
        return {"changed": delta_ms != 0, "dry_run": True, "target_kind": kind, "target_id": ident, "delta_ms": delta_ms, "revision": None, **holder}
    result = commit(project, f"shift {kind} {ident} {delta_ms:+d}ms", state_mutator=mutate)
    return {"changed": True, "dry_run": False, "target_kind": kind, "target_id": ident, "delta_ms": delta_ms, "revision": result.get("revision"), **holder}


def _target_current_ms(kind, ident, state, index):
    if kind == "scene":
        scene = next((s for s in index.get("scenes") or [] if s["id"] == ident), None)
        if scene is None:
            raise NotFoundError(f"Scene not found: {ident}. Scenes: {', '.join(s['id'] for s in index.get('scenes') or [])}", code="scene_not_found")
        return int(scene["start_ms"])
    if kind == "transition":
        return int(timeline_mod.get_transition(state, ident)["at_ms"])
    if kind == "overlay":
        return int(overlays_mod._get_overlay(state, ident)["start_ms"])
    if kind == "caption":
        return int(_find_cue(state, ident)["start_ms"])
    raise InputError(f"Unknown target kind: {kind}")


def _detect_target_kind(project, target):
    kind, ident = _split_target(target)
    if kind:
        if kind not in ("overlay", "caption", "scene", "transition"):
            raise InputError("--target-kind must be overlay, caption, scene, or transition")
        return kind, ident
    state = project.load_state()
    for k, items in (
        ("transition", state.get("transitions") or []),
        ("overlay", state.get("overlays") or []),
        ("caption", state["captions"].get("cues") or []),
    ):
        if any(i["id"] == ident for i in items):
            return k, ident
    index = project.load_index(refresh=True)
    if any(s["id"] == ident for s in index.get("scenes") or []):
        return "scene", ident
    raise NotFoundError(
        f"Target not found: {target}. Use overlay:<id>, caption:<id>, scene:<id>, transition:<id>, or a plain id.",
        code="target_not_found",
    )


def cmd_align(
    project, target, *, to_word=None, occurrence=1, to_beat=None, to_sentence=None,
    to_nearest_beat=False, to_nearest_word=False, which="start", offset_ms=0, force=False, dry_run=False,
):
    selectors = sum(bool(x) for x in (to_word, to_beat is not None, to_sentence is not None, to_nearest_beat, to_nearest_word))
    if selectors != 1:
        raise InputError("align needs exactly one of --to-word, --to-beat, --to-sentence, --to-nearest-beat, --to-nearest-word")
    if which not in ("start", "end"):
        raise InputError("--which must be start or end")
    data = project.load_project()
    duration_ms = data["canvas"]["duration_ms"]
    kind, ident = _detect_target_kind(project, target)
    state = project.load_state()
    index = project.load_index(refresh=True)
    transcript = load_transcript(project)
    words = transcript.get("words") or []
    if kind in ("scene", "transition") and which != "start":
        raise InputError("--which end applies to overlays and captions only")
    if kind in ("overlay", "caption") and which == "end" and bool(to_word):
        pass  # end of overlay lands on the end of the word
    current_ms = _target_current_ms(kind, ident, state, index)
    resolved = None
    hit = None
    target_ms = None
    if to_word:
        if not words:
            raise StateError("No transcript words. Run `cutline transcribe` first.")
        hit = resolve_phrase(words, to_word, occurrence=int(occurrence or 1))
        target_ms = hit["end_ms"] if which == "end" else hit["start_ms"]
        resolved = {"source": "word", "phrase": to_word, "occurrence": int(occurrence or 1),
                    "matched_text": hit["matched_text"], "word_start_ms": hit["start_ms"], "word_end_ms": hit["end_ms"],
                    "time_ms": target_ms, "first_word_id": hit.get("first_word_id")}
    elif to_beat is not None:
        beats_data = beats_mod.load_beats(project)
        beat = beats_mod.resolve_beat(beats_data, to_beat)
        target_ms = beat["time_ms"]
        resolved = {"source": "beat", "beat_id": beat["id"], "time_ms": target_ms}
    elif to_sentence is not None:
        sentences = sentences_from_words(words)
        if not sentences:
            raise StateError("No transcript words. Run `cutline transcribe` first.")
        try:
            n = int(to_sentence)
        except ValueError as exc:
            raise InputError("--to-sentence must be a 1-based sentence number") from exc
        if n < 1 or n > len(sentences):
            raise InputError(f"Sentence {n} does not exist (transcript has {len(sentences)} sentences)")
        sentence = sentences[n - 1]
        target_ms = sentence["end_ms"] if which == "end" else sentence["start_ms"]
        resolved = {"source": "sentence", "sentence_index": n, "text": sentence["text"],
                    "start_ms": sentence["start_ms"], "end_ms": sentence["end_ms"], "time_ms": target_ms}
    elif to_nearest_beat:
        beats_data = beats_mod.load_beats(project)
        if not beats_data.get("beats"):
            raise InputError("No beats found. Run `cutline beats extract` first.")
        beat = beats_mod.nearest_beat(beats_data["beats"], current_ms)
        target_ms = beat["time_ms"]
        resolved = {"source": "nearest_beat", "beat_id": beat["id"], "time_ms": target_ms,
                    "from_ms": current_ms, "delta_ms": target_ms - current_ms}
    elif to_nearest_word:
        if not words:
            raise StateError("No transcript words. Run `cutline transcribe` first.")
        nearest = min(words, key=lambda w: abs(int(w["start_ms"]) - current_ms))
        target_ms = int(nearest["start_ms"])
        resolved = {"source": "nearest_word", "text": nearest["text"], "time_ms": target_ms,
                    "from_ms": current_ms, "delta_ms": target_ms - current_ms}
    target_ms = int(target_ms) + int(offset_ms or 0)
    resolved["time_ms"] = target_ms

    base = {
        "target_kind": kind, "target_id": ident, "which": which, "resolved": resolved,
        "offset_ms": int(offset_ms or 0), "dry_run": bool(dry_run),
    }

    if kind == "scene":
        if target_ms == current_ms:
            return {**base, "changed": False, "from_ms": current_ms, "to_ms": target_ms, "delta_ms": 0, "revision": None}
        cut = cmd_cut(project, ident, target_ms, dry_run=dry_run)
        return {**base, **cut, "from_ms": current_ms, "to_ms": target_ms, "delta_ms": target_ms - current_ms}

    if kind == "transition":
        tr = timeline_mod.get_transition(state, ident)
        if target_ms == tr["at_ms"]:
            return {**base, "changed": False, "from_ms": tr["at_ms"], "to_ms": target_ms, "delta_ms": 0, "transition": tr, "revision": None}
        def mutate(state_after):
            timeline_mod.update_transition(state_after, ident, at_ms=target_ms)
            _validate_transition_layout(state_after, duration_ms, ignore_id=ident)
            return state_after
        from_ms = tr["at_ms"]
        if dry_run:
            candidate_state = copy.deepcopy(state)
            mutate(candidate_state)
            return {**base, "changed": True, "from_ms": from_ms, "to_ms": target_ms, "delta_ms": target_ms - from_ms,
                    "transition": timeline_mod.get_transition(candidate_state, ident), "revision": None}
        result = commit(project, f"align transition {ident} -> {target_ms}ms", state_mutator=mutate)
        return {**base, "changed": True, "from_ms": from_ms, "to_ms": target_ms, "delta_ms": target_ms - from_ms,
                "transition": timeline_mod.get_transition(result["state"], ident), "revision": result.get("revision")}

    # overlay / caption
    if kind == "overlay":
        item = overlays_mod._get_overlay(state, ident)
        dur = item["end_ms"] - item["start_ms"]
    else:
        item = _find_cue(state, ident)
        dur = item["end_ms"] - item["start_ms"]
    if which == "start":
        new_start, new_end = target_ms, target_ms + dur
    else:
        new_start, new_end = target_ms - dur, target_ms
    from_ms = item["start_ms"] if which == "start" else item["end_ms"]
    changed = (new_start != item["start_ms"]) or (new_end != item["end_ms"])
    if not changed:
        return {**base, "changed": False, "from_ms": from_ms, "to_ms": target_ms, "delta_ms": 0,
                "item": item, "revision": None}
    if new_start < 0 or new_end > duration_ms:
        raise InputError(
            f"Aligned {kind} {ident} would run {new_start}-{new_end} ms, outside the composition (0-{duration_ms} ms). "
            f"Shorten its duration or align the other edge."
        )

    def mutate(state_after):
        if kind == "overlay":
            ov = overlays_mod._get_overlay(state_after, ident)
            old_start, old_end = ov["start_ms"], ov["end_ms"]
            candidate_hits = overlays_mod.collisions_for(data, state_after, ov["box"], new_start, new_end, ignore_ids={ident})
            if candidate_hits and not force:
                first = candidate_hits[0]
                raise ConflictError(
                    f"Aligning {ident} would collide with {first['label']} ({first['message']}). "
                    "Pass --force or choose another anchor.",
                    details={"collisions": candidate_hits},
                )
            ov["start_ms"], ov["end_ms"] = new_start, new_end
            drive = ov.get("drive") or {}
            if to_word and which == "start":
                off = new_start - hit["start_ms"]
                drive = {
                    "mode": "word", "phrase": to_word, "occurrence": int(occurrence or 1), "offset_ms": off,
                    "word_start_ms": hit["start_ms"], "word_end_ms": hit["end_ms"], "matched_text": hit["matched_text"],
                    "first_word_id": hit.get("first_word_id"), "last_word_id": hit.get("last_word_id"),
                }
                ov["drive"] = drive
            elif drive.get("mode") == "word":
                drive["offset_ms"] = new_start - int(drive.get("word_start_ms", new_start))
            # Keep the sync anchor consistent with the new timing (word-driven overlays only).
            overlays_mod._upsert_anchor(state_after, ov)
        else:
            cue = _find_cue(state_after, ident)
            for other in state_after["captions"]["cues"]:
                if other["id"] != ident and new_start < other["end_ms"] and new_end > other["start_ms"]:
                    raise ConflictError(
                        f"Aligning {ident} would overlap caption {other['id']} ({other['start_ms']}-{other['end_ms']} ms).",
                        details={"collision": other["id"]},
                    )
            cue["start_ms"], cue["end_ms"] = new_start, new_end
            cue["edited"] = True
        return state_after

    if dry_run:
        candidate_state = copy.deepcopy(state)
        mutate(candidate_state)
        item_after = (next(o for o in candidate_state["overlays"] if o["id"] == ident) if kind == "overlay"
                      else _find_cue(candidate_state, ident))
        return {**base, "changed": True, "from_ms": from_ms, "to_ms": target_ms, "delta_ms": target_ms - from_ms,
                "item": item_after, "revision": None}
    result = commit(project, f"align {kind} {ident} {which} -> {target_ms}ms", state_mutator=mutate)
    state_after = result["state"]
    item_after = (next(o for o in state_after["overlays"] if o["id"] == ident) if kind == "overlay"
                  else _find_cue(state_after, ident))
    return {**base, "changed": True, "from_ms": from_ms, "to_ms": target_ms, "delta_ms": target_ms - from_ms,
            "item": item_after, "revision": result.get("revision")}
