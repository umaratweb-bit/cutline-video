#!/usr/bin/env python3
"""Cutline command-line interface.

Agents should use --json for a stable envelope:
  {ok, command, data, warnings, error}
Exit codes: 0 ok, 1 check failed, 2 input/state error, 3 missing tool.
"""

import argparse
import json
import sys
from pathlib import Path

from . import __version__, annotations as ann_mod, gaming as gaming_mod, operations, retention as retention_mod
from .diagnostics import run_doctor
from .errors import CutlineError, InputError
from .geometry import parse_box
from .model import validate_project
from .project import Project, create_project
from .store import atomic_write_bytes, commit, history, read_revisions, undo
from .timecode import fmt_time, ms_to_frame, parse_time, seconds_str
from .transcript import join_words, load_transcript


def _split_globals(argv):
    """Allow --json and -p/--project before or after the subcommand."""
    json_mode = False
    project = None
    rest = []
    i = 0
    while i < len(argv):
        arg = argv[i]
        if arg == "--json":
            json_mode = True
        elif arg in ("-p", "--project"):
            if i + 1 >= len(argv):
                raise InputError(f"{arg} requires a directory")
            project = argv[i + 1]
            i += 1
        elif arg.startswith("--project="):
            project = arg.split("=", 1)[1]
        else:
            rest.append(arg)
        i += 1
    return json_mode, project, rest


def _seconds_ms(raw, field, *, allow_negative=False, positive=False):
    if raw is None:
        return None
    try:
        value = float(raw)
    except (TypeError, ValueError) as exc:
        raise InputError(f"{field} must be a number of seconds, got {raw!r}") from exc
    if not allow_negative and value < 0:
        raise InputError(f"{field} cannot be negative")
    if positive and value <= 0:
        raise InputError(f"{field} must be greater than zero")
    return int(round(value * 1000))


def _parse_point(raw):
    if raw is None:
        return None
    parts = [p.strip() for p in str(raw).split(",")]
    if len(parts) != 2:
        raise InputError("--point must be x,y in composition pixels (for example 800,420)")
    try:
        return (float(parts[0]), float(parts[1]))
    except ValueError as exc:
        raise InputError("--point coordinates must be numbers") from exc


def build_parser():
    p = argparse.ArgumentParser(
        prog="cutline",
        description="Cutline: agent-first video editing core with a browser inspector. "
                    "Run `bin/cutline` from the cutline folder (or add it to PATH).",
    )
    p.add_argument("--version", action="version", version=f"cutline {__version__}")
    sub = p.add_subparsers(dest="command", metavar="COMMAND")
    sub.required = True

    # doctor
    sp = sub.add_parser("doctor", help="Check local tools, models, and current project")
    sp.set_defaults(func=cmd_doctor, need_project=False)

    # adopt / init
    for name, help_text in (("adopt", "Adopt an existing HyperFrames/Remotion piece folder"),
                            ("init", "Create .cutline sidecar for an existing composition")):
        sp = sub.add_parser(name, help=help_text)
        sp.add_argument("dir", help="Piece folder containing the composition")
        sp.add_argument("--engine", choices=["auto", "hyperframes", "remotion"], default="auto")
        sp.add_argument("--entry", help="Entry file relative to the piece folder")
        sp.add_argument("--width", type=int)
        sp.add_argument("--height", type=int)
        sp.add_argument("--fps", type=int)
        sp.add_argument("--duration", type=float, help="Duration in seconds (overrides detected)")
        sp.add_argument("--audio", help="Audio path inside the piece folder")
        sp.add_argument("--name", help="Project name (defaults to folder name)")
        sp.add_argument("--script", help="Narration script file inside the piece folder")
        sp.set_defaults(func=cmd_adopt, need_project=False)

    # transcribe
    sp = sub.add_parser("transcribe", help="Transcribe voiceover to words with word-level timestamps")
    sp.add_argument("audio", nargs="?", help="Audio file (defaults to project audio)")
    sp.add_argument("--engine", choices=["auto", "local", "superwhisper", "hyperframes", "timing", "srt"], default="auto")
    sp.add_argument("--model", help="faster-whisper model (default env CUTLINE_WHISPER_MODEL or base.en)")
    sp.add_argument("--language", default="en")
    sp.add_argument("--timing", help="Legacy timing.json path for --engine timing")
    sp.add_argument("--srt", help="Legacy SRT path for --engine srt")
    sp.set_defaults(func=cmd_transcribe, need_project=True)

    # transcript
    sp = sub.add_parser("transcript", help="Show the current word-timed transcript")
    tsub = sp.add_subparsers(dest="transcript_cmd", metavar="ACTION")
    tsub.required = True
    ts = tsub.add_parser("show", help="Show transcript, optionally restricted to a time range")
    ts.add_argument("--from", dest="from_time", help="Start time (seconds or MM:SS.s)")
    ts.add_argument("--to", dest="to_time", help="End time")
    ts.add_argument("--limit", type=int, default=0, help="Limit words (0 = all)")
    ts.set_defaults(func=cmd_transcript_show, need_project=True)
    ta = tsub.add_parser("align", help="Fuse the script's spelling onto the timed word grid")
    ta.add_argument("--script", help="Script path (defaults to the project's adopted script)")
    ta.set_defaults(func=cmd_transcript_align, need_project=True)
    sp.set_defaults(need_project=True)

    # captions
    sp = sub.add_parser("captions", help="Build, edit, or export captions")
    csub = sp.add_subparsers(dest="captions_cmd", metavar="ACTION")
    csub.required = True
    cb = csub.add_parser("build", help="Rebuild cues from transcript words")
    cb.add_argument("--max-chars", type=int, default=None)
    cb.add_argument("--max-ms", type=int, default=3600)
    cb.add_argument("--min-ms", type=int, default=900)
    cb.add_argument("--max-lines", type=int, default=None)
    cb.add_argument("--disabled", action="store_true", help="Build cues but disable caption rendering")
    cb.set_defaults(func=cmd_captions_build, need_project=True)
    cl = csub.add_parser("list", help="List caption cues")
    cl.add_argument("--at", help="Only show cues active at this time")
    cl.set_defaults(func=cmd_captions_list, need_project=True)
    cu = csub.add_parser("update", help="Edit one caption cue")
    cu.add_argument("id")
    cu.add_argument("--text")
    cu.add_argument("--start", help="Seconds or MM:SS.s")
    cu.add_argument("--end", help="Seconds or MM:SS.s")
    cu.set_defaults(func=cmd_captions_update, need_project=True)
    cr = csub.add_parser("remove", help="Delete one caption cue")
    cr.add_argument("id")
    cr.set_defaults(func=cmd_captions_remove, need_project=True)
    ce = csub.add_parser("export", help="Export SRT or VTT")
    ce.add_argument("--format", choices=["srt", "vtt"], default="srt")
    ce.add_argument("-o", "--output", help="Write to a file instead of stdout")
    ce.set_defaults(func=cmd_captions_export, need_project=True)
    sp.set_defaults(need_project=True)

    # overlay
    sp = sub.add_parser("overlay", help="Place and manage word-anchored pop-ups without collisions")
    osub = sp.add_subparsers(dest="overlay_cmd", metavar="ACTION")
    osub.required = True
    oa = osub.add_parser("add", help="Add a text overlay")
    oa.add_argument("--text", required=True)
    oa.add_argument("--style", default="popup")
    oa.add_argument("--slot", help="top-left|top-center|top-right|center|bottom-left|bottom-center|bottom-right")
    oa.add_argument("--box", help="Explicit x,y,w,h in composition pixels")
    oa.add_argument("--from-word", help="Anchor start to this spoken phrase")
    oa.add_argument("--occurrence", type=int, default=1)
    oa.add_argument("--offset", help="Seconds to add to the word start (may be negative)")
    oa.add_argument("--start", help="Absolute start in seconds or MM:SS.s")
    oa.add_argument("--end", help="Absolute end in seconds or MM:SS.s")
    oa.add_argument("--hold", help="Seconds to stay visible after start (default 2.5 with --from-word)")
    oa.add_argument("--id")
    oa.add_argument("--force", action="store_true", help="Allow a collision (check will still report it)")
    oa.set_defaults(func=cmd_overlay_add, need_project=True)
    ol = osub.add_parser("list", help="List overlays with timings and boxes")
    ol.add_argument("--at", help="Only show overlays active at this time")
    ol.set_defaults(func=cmd_overlay_list, need_project=True)
    ou = osub.add_parser("update", help="Move, retime, re-anchor, or retext an overlay")
    ou.add_argument("id")
    ou.add_argument("--text")
    ou.add_argument("--style")
    ou.add_argument("--slot")
    ou.add_argument("--box")
    ou.add_argument("--from-word")
    ou.add_argument("--occurrence", type=int)
    ou.add_argument("--offset", help="Seconds added to the word start (may be negative)")
    ou.add_argument("--start", help="Absolute start in seconds or MM:SS.s")
    ou.add_argument("--end", help="Absolute end in seconds or MM:SS.s")
    ou.add_argument("--hold", help="Seconds from start to end")
    ou.add_argument("--force", action="store_true")
    ou.set_defaults(func=cmd_overlay_update, need_project=True)
    orm = osub.add_parser("remove", help="Remove an overlay")
    orm.add_argument("id")
    orm.set_defaults(func=cmd_overlay_remove, need_project=True)
    of = osub.add_parser("find-space", help="Check every safe slot for collisions in a time window")
    of.add_argument("--text", required=True)
    of.add_argument("--style", default="popup")
    of.add_argument("--from-word")
    of.add_argument("--occurrence", type=int, default=1)
    of.add_argument("--offset", help="Seconds added to the word start (may be negative)")
    of.add_argument("--hold", help="Seconds visible (default 2.5 with --from-word)")
    of.add_argument("--start")
    of.add_argument("--end")
    of.set_defaults(func=cmd_overlay_find_space, need_project=True)
    sp.set_defaults(need_project=True)

    # at / find
    sp = sub.add_parser("at", help="What is active at a moment? Words, captions, overlays, scenes, code refs")
    sp.add_argument("time")
    sp.add_argument("--point", help="x,y in composition pixels to test against managed boxes")
    sp.set_defaults(func=cmd_at, need_project=True)

    sp = sub.add_parser("find", help="Find when a phrase is spoken and where a selector/label lives in code")
    sp.add_argument("query", nargs="+")
    sp.set_defaults(func=cmd_find, need_project=True)

    # sync
    sp = sub.add_parser("sync", help="Alignment checks: audio, script, word anchors, scene cuts")
    ssub = sp.add_subparsers(dest="sync_cmd", metavar="ACTION")
    ssub.required = True
    sc = ssub.add_parser("check", help="Run sync checks")
    sc.add_argument("--strict", action="store_true", help="Treat warnings as failure")
    sc.set_defaults(func=cmd_sync_check, need_project=True)
    sa = ssub.add_parser("at", help="Show sync-relevant state at a time")
    sa.add_argument("time")
    sa.set_defaults(func=cmd_sync_at, need_project=True)
    sp.set_defaults(need_project=True)

    # check
    sp = sub.add_parser("check", help="Collision, safe-area, readability, sync, and marker checks")
    sp.add_argument("--engine-check", action="store_true", help="Also run HyperFrames check --json at overlay windows")
    sp.add_argument("--visual", action="store_true", help="Also capture stills around cuts/transitions and run pixel + layout checks")
    sp.add_argument("--visual-at", help="With --visual: only inspect the frame window around this time")
    sp.add_argument("--no-elements", action="store_true", help="With --visual: skip text overlap/clipping checks")
    sp.add_argument("--retention", action="store_true", help="Force static retention checks even if the skill is not active")
    sp.add_argument("--strict", action="store_true", help="Warnings fail the check")
    sp.set_defaults(func=cmd_check, need_project=True)

    # beats
    sp = sub.add_parser("beats", help="Extract local beat/onset/speech-pause map from the voiceover")
    bsub = sp.add_subparsers(dest="beats_cmd", metavar="ACTION")
    bsub.required = True
    be = bsub.add_parser("extract", help="Analyze audio with ffmpeg + numpy (offline, no model download)")
    be.add_argument("audio", nargs="?", help="Audio file (defaults to project audio)")
    be.set_defaults(func=cmd_beats_extract, need_project=True)
    bl = bsub.add_parser("list", help="List beats, speech segments, and pauses")
    bl.add_argument("--from", dest="from_time", help="Start time (seconds or MM:SS.s)")
    bl.add_argument("--to", dest="to_time", help="End time")
    bl.set_defaults(func=cmd_beats_list, need_project=True)
    sp.set_defaults(need_project=True)

    # visual
    sp = sub.add_parser("visual", help="Still-frame visual inspection: flash frames, abrupt/broken transitions, text overlap, clipping")
    vsub = sp.add_subparsers(dest="visual_cmd", metavar="ACTION")
    vsub.required = True
    vc = vsub.add_parser("check", help="Inspect cuts, transitions, and stable frames using stills only (never renders video)")
    vc.add_argument("--at", help="Only inspect the frame window around this time (seconds or MM:SS.s)")
    vc.add_argument("--no-elements", action="store_true", help="Skip text overlap and clipping checks")
    vc.add_argument("--timeout", type=int, default=300, help="Capture timeout in seconds (default 300)")
    vc.add_argument("--retention", action="store_true", help="Force retention frame checks even if the skill is not active")
    vc.add_argument("--strict", action="store_true", help="Treat warnings as failure")
    vc.set_defaults(func=cmd_visual_check, need_project=True)
    sp.set_defaults(need_project=True)

    # retention
    sp = sub.add_parser("retention", help="Kallaway-style retention skill: cadence, structural anchors, palette, contrast, layout")
    rsub = sp.add_subparsers(dest="retention_cmd", metavar="ACTION")
    rsub.required = True
    ri = rsub.add_parser("init", help="Enable the retention skill on this piece (writes retention_skill into state)")
    ri.add_argument("--disable", action="store_true", help="Disable the retention skill and clear it from state")
    ri.set_defaults(func=cmd_retention_init, need_project=True)
    rc = rsub.add_parser("check", help="Run static + frame retention checks and write .cutline/retention.json")
    rc.add_argument("--at", help="Only inspect the frame window around this time (seconds or MM:SS.s)")
    rc.add_argument("--timeout", type=int, default=300, help="Capture timeout in seconds (default 300)")
    rc.add_argument("--strict", action="store_true", help="Treat warnings as failure")
    rc.set_defaults(func=cmd_retention_check, need_project=True)
    rt = rsub.add_parser("tokens", help="Show the retention skill tokens and resolved rules")
    rt.set_defaults(func=cmd_retention_tokens, need_project=True)
    sp.set_defaults(need_project=True)

    # cut
    sp = sub.add_parser("cut", help="Move a scene cut to a new millisecond (rewrites scene timing + GSAP switches)")
    sp.add_argument("scene", help="Scene id (the scene whose START is the cut)")
    target = sp.add_mutually_exclusive_group(required=True)
    target.add_argument("--to", help="New cut time in seconds or MM:SS.s")
    target.add_argument("--to-ms", type=int, help="New cut time in exact milliseconds")
    sp.add_argument("--dry-run", action="store_true", help="Show the code edit plan without writing")
    sp.set_defaults(func=cmd_cut, need_project=True)

    # transition
    sp = sub.add_parser("transition", help="Add, update, or remove managed transitions at scene cuts")
    tsub = sp.add_subparsers(dest="transition_cmd", metavar="ACTION")
    tsub.required = True
    ta = tsub.add_parser("add", help="Add a transition at the cut before SCENE")
    ta.add_argument("scene")
    ta.add_argument("--kind", choices=["fade", "dip", "slide"], default="fade")
    ta.add_argument("--duration", help="Duration in seconds (default 0.5)")
    ta.add_argument("--duration-ms", type=int, help="Duration in milliseconds")
    ta.add_argument("--from-scene", help="Outgoing scene id (defaults to the previous scene)")
    ta.set_defaults(func=cmd_transition_add, need_project=True)
    tl = tsub.add_parser("list", help="List transitions")
    tl.add_argument("--at", help="Only transitions active at this time")
    tl.set_defaults(func=cmd_transition_list, need_project=True)
    tu = tsub.add_parser("update", help="Change one transition")
    tu.add_argument("id")
    tu.add_argument("--kind", choices=["fade", "dip", "slide"])
    tu.add_argument("--duration", help="Duration in seconds")
    tu.add_argument("--duration-ms", type=int)
    tu.add_argument("--at", help="New start time in seconds or MM:SS.s")
    tu.add_argument("--at-ms", type=int)
    tu.add_argument("--from-scene")
    tu.add_argument("--scene")
    tu.set_defaults(func=cmd_transition_update, need_project=True)
    trm = tsub.add_parser("remove", help="Remove a transition")
    trm.add_argument("id")
    trm.set_defaults(func=cmd_transition_remove, need_project=True)
    sp.set_defaults(need_project=True)

    # animate
    sp = sub.add_parser("animate", help="Animate a managed caption/overlay (fade, fade-up, pop, slide-left)")
    sp.add_argument("target", help="overlay:<id> or caption:<id>")
    sp.add_argument("--preset", choices=["fade", "fade-up", "pop", "slide-left", "none"], default="fade-up")
    sp.add_argument("--in-ms", type=int, default=300, help="Enter animation duration in ms (default 300)")
    sp.add_argument("--out-ms", type=int, default=200, help="Exit animation duration in ms (default 200)")
    sp.add_argument("--clear", action="store_true", help="Remove animation from the item")
    sp.set_defaults(func=cmd_animate, need_project=True)

    # shift
    sp = sub.add_parser("shift", help="Shift an overlay, caption, scene cut, or transition by a millisecond delta")
    sp.add_argument("target", help="<kind>:<id> or plain id (overlay, caption, scene, transition)")
    by = sp.add_mutually_exclusive_group(required=True)
    by.add_argument("--by", help="Delta in seconds (may be negative, e.g. -0.35)")
    by.add_argument("--by-ms", type=int, help="Delta in exact milliseconds")
    sp.add_argument("--dry-run", action="store_true")
    sp.set_defaults(func=cmd_shift, need_project=True)

    # align
    sp = sub.add_parser("align", help="Snap a cut, transition, overlay, or caption to a word, beat, sentence, or nearest beat")
    sp.add_argument("target", help="<kind>:<id> or plain id (scene, transition, overlay, caption)")
    how = sp.add_mutually_exclusive_group(required=True)
    how.add_argument("--to-word", help="Align to a spoken phrase (first word start, or last word end with --which end)")
    how.add_argument("--to-beat", help="Align to beat number (1-based) or beat id (b0003)")
    how.add_argument("--to-sentence", type=int, help="Align to sentence N (1-based)")
    how.add_argument("--to-nearest-beat", action="store_true", help="Snap to the closest vocal beat")
    how.add_argument("--to-nearest-word", action="store_true", help="Snap to the closest word start")
    sp.add_argument("--occurrence", type=int, default=1, help="Which occurrence of the phrase (default 1)")
    sp.add_argument("--which", choices=["start", "end"], default="start", help="Which overlay/caption edge to align (default start)")
    sp.add_argument("--offset-ms", type=int, default=0, help="Extra offset in milliseconds added after resolving")
    sp.add_argument("--force", action="store_true", help="For overlays: allow a collision")
    sp.add_argument("--dry-run", action="store_true")
    sp.set_defaults(func=cmd_align, need_project=True)

    # frame
    sp = sub.add_parser("frame", help="Capture one still frame (never a video)")
    sp.add_argument("time")
    sp.add_argument("-o", "--output", required=True, help="PNG path")
    sp.add_argument("--zoom", help="CSS selector or x,y,w,h crop")
    sp.set_defaults(func=cmd_frame, need_project=True)

    # apply
    sp = sub.add_parser("apply", help="Re-generate and inject the managed captions/overlays layer")
    sp.set_defaults(func=cmd_apply, need_project=True)

    # notes
    sp = sub.add_parser("notes", help="Review annotations from the browser inspector")
    nsub = sp.add_subparsers(dest="notes_cmd", metavar="ACTION")
    nsub.required = True
    nl = nsub.add_parser("list", help="List annotations")
    nl.add_argument("--open", action="store_true", help="Only open annotations")
    nl.set_defaults(func=cmd_notes_list, need_project=True)
    ns = nsub.add_parser("show", help="Show one annotation")
    ns.add_argument("id")
    ns.set_defaults(func=cmd_notes_show, need_project=True)
    nr = nsub.add_parser("resolve", help="Mark an annotation resolved")
    nr.add_argument("id")
    nr.add_argument("--note", help="Optionally replace its note")
    nr.set_defaults(func=cmd_notes_resolve, need_project=True)
    no = nsub.add_parser("reopen", help="Reopen a resolved annotation")
    no.add_argument("id")
    no.set_defaults(func=cmd_notes_reopen, need_project=True)
    nd = nsub.add_parser("delete", help="Delete an annotation")
    nd.add_argument("id")
    nd.set_defaults(func=cmd_notes_delete, need_project=True)
    ne = nsub.add_parser("export", help="Export annotations as Markdown or JSON")
    ne.add_argument("--format", choices=["md", "json"], default="md")
    ne.add_argument("-o", "--output")
    ne.set_defaults(func=cmd_notes_export, need_project=True)
    sp.set_defaults(need_project=True)

    # serve
    sp = sub.add_parser("serve", help="Run the browser inspector (or `serve stop`, or --daemon)")
    sp.add_argument("action", nargs="?", choices=["start", "stop"], default="start")
    sp.add_argument("--port", type=int, default=8787)
    sp.add_argument("--no-open", action="store_true", help="Do not open a browser")
    sp.add_argument("--daemon", action="store_true", help="Start detached in the background")
    sp.add_argument("--stop", action="store_true", help="Stop a running inspector")
    sp.add_argument("--verbose", action="store_true", help="Log HTTP requests")
    sp.set_defaults(func=None, need_project=True)

    # history / undo
    sp = sub.add_parser("history", help="List revisions (newest first)")
    sp.add_argument("--limit", type=int, default=20)
    sp.set_defaults(func=cmd_history, need_project=True)

    sp = sub.add_parser("undo", help="Undo the latest applied revision (hash-guarded)")
    sp.add_argument("--force", action="store_true", help="Restore even if files changed since the revision")
    sp.set_defaults(func=cmd_undo, need_project=True)

    # handoff
    sp = sub.add_parser("handoff", help="Verify gates and print the exact final render command (does not render)")
    sp.add_argument("--engine-check", action="store_true", help="Include HyperFrames engine check before handoff")
    sp.add_argument("--visual-at", help="With visual gate: only inspect the frame window around this time")
    sp.add_argument("--no-visual", action="store_true", help="Skip the still-frame visual gate (faster, less complete)")
    sp.set_defaults(func=cmd_handoff, need_project=True)


    # gaming
    sp = sub.add_parser("gaming", help="Gaming edits: raw gameplay -> beat-synced, lit, sound-designed short")
    gsub = sp.add_subparsers(dest="gaming_cmd", metavar="ACTION")
    gsub.required = True

    def _add_anchor_args(p, *, offset=True):
        p.add_argument("--at-src", help="Anchor to source time (seconds or mm:ss.mmm) inside a clip")
        p.add_argument("--at", help="Anchor to timeline time (seconds or mm:ss.mmm)")
        p.add_argument("--at-beat", type=int, help="Anchor to music beat N (1-based)")
        p.add_argument("--at-clip", help="Anchor to a clip's start")
        p.add_argument("--clip", dest="clip_anchor", help="Clip id (same as --at-clip; used by zoom/shake)")
        if offset:
            p.add_argument("--anchor-offset-ms", type=int, default=0, help="Offset from a clip anchor")

    g = gsub.add_parser("new", help="Create a gaming piece from a raw gameplay video")
    g.add_argument("dir")
    g.add_argument("--video", required=True)
    g.add_argument("--music", help="Optional music track (beats are analyzed on import)")
    g.add_argument("--aspect", help="9:16 (default), 3:4, 4:5, 1:1, 16:9 or WxH like 1080x1424")
    g.add_argument("--width", type=int)
    g.add_argument("--height", type=int)
    g.add_argument("--fps", type=int, default=60)
    g.add_argument("--name")
    g.add_argument("--template", choices=["bedwars", "cinematic", "pov"], help="Style defaults: bedwars (teal + fade-to-black montage), cinematic (bloom grade), pov (clean + captions)")
    g.set_defaults(func=cmd_gaming)

    g = gsub.add_parser("scan", help="Analyze the raw source: motion/cut peaks, audio onsets, pauses, contact sheet")
    g.add_argument("--every", type=float, help="Seconds between contact sheet tiles (default auto)")
    g.add_argument("--no-sheet", action="store_true")
    g.add_argument("--sheet", help="Contact sheet output path")
    g.set_defaults(func=cmd_gaming)

    g = gsub.add_parser("transcribe", help="Transcribe the raw source audio (word timings in source time)")
    g.add_argument("--model")
    g.add_argument("--language", default="en")
    g.set_defaults(func=cmd_gaming)

    g = gsub.add_parser("find", help="Find a spoken phrase in the source transcript and map it to the cut")
    g.add_argument("phrase", nargs="+")
    g.add_argument("--occurrence", type=int, default=1)
    g.set_defaults(func=cmd_gaming)

    g = gsub.add_parser("brief", help="Questions the agent must ask the creator, with timestamps already detected")
    g.add_argument("--set", dest="set_items", action="append", default=[], metavar="KEY=VALUE", help="Save story=..., notes=..., cast=Shadow:me,Clyde:friend")
    g.set_defaults(func=cmd_gaming)

    g = gsub.add_parser("plan", help="Show the gaming plan with resolved timeline, effects, SFX and issues")
    g.set_defaults(func=cmd_gaming)

    g = gsub.add_parser("build", help="Regenerate index.html + media from the gaming plan")
    g.set_defaults(func=cmd_gaming)

    g = gsub.add_parser("check", help="Validate the gaming plan, sync and generated composition")
    g.set_defaults(func=cmd_gaming)

    g = gsub.add_parser("rhythm", help="Show music tempo, beats and how far each cut is from a beat")
    g.set_defaults(func=cmd_gaming)

    g = gsub.add_parser("contact-sheet", help="Capture a contact sheet of the current cut (stills only)")
    g.add_argument("--fps", type=float, default=2)
    g.add_argument("-o", "--output")
    g.set_defaults(func=cmd_gaming)

    g = gsub.add_parser("render", help="Run the handoff gate, render the final MP4 and normalize loudness")
    g.add_argument("-o", "--output")
    g.add_argument("--draft", action="store_true", help="Faster lower-quality render")
    g.add_argument("--no-normalize", action="store_true", help="Skip the -14 LUFS loudness pass")
    g.add_argument("--timeout", type=int, default=1800)
    g.set_defaults(func=cmd_gaming)

    g = gsub.add_parser("sfx-pack", help="List the built-in sound effects (offline, CC0)")
    g.set_defaults(func=cmd_gaming)

    # gaming clip
    g = gsub.add_parser("clip", help="Add, trim, split, move or snap clips (source ranges)")
    csub = g.add_subparsers(dest="gaming_clip_cmd", metavar="ACTION")
    csub.required = True
    c = csub.add_parser("add", help="Add a source range as the next clip")
    c.add_argument("--in", dest="src_in", required=True, help="Source in time (seconds or mm:ss.mmm)")
    c.add_argument("--out", dest="src_out", help="Source out time")
    c.add_argument("--dur", help="Source duration in seconds (alternative to --out)")
    c.add_argument("--speed", type=float, help="Playback speed (0.5 = slow-mo, 2 = fast)")
    c.add_argument("--fit-beats", type=float, help="Fit the clip to N music beats (sets speed automatically)")
    c.add_argument("--fit-ms", type=int, help="Fit the clip to an exact timeline duration")
    c.add_argument("--label")
    c.add_argument("--after", help="Insert after this clip id")
    c.add_argument("--index", type=int, help="Insert at this position (0-based)")
    c.add_argument("--grade", help="Grade preset: " + "|".join(gaming_mod.GRADE_NAMES) + "|none")
    c.add_argument("--grade-intensity", type=float, default=1.0)
    c.add_argument("--audio", choices=["on", "off"], help="Keep or mute this clip's game audio")
    c.add_argument("--fade-out", help="Fade the shot to black: 0..1 opacity (for example 0.96) or 'off'")
    c.add_argument("--fade-ease", choices=["in", "out", "inOut", "linear"], default="in")
    c.add_argument("--fade-start-ms", type=int, default=0, help="Delay the fade by N ms from the clip start")
    c.add_argument("--blur-in-ms", type=int, help="Blur-to-sharp intro in milliseconds")
    c.add_argument("--no-build", action="store_true", help="Update the plan only; run `gaming build` later")
    c.set_defaults(func=cmd_gaming)
    c = csub.add_parser("list", help="List clips with timeline and source ranges")
    c.set_defaults(func=cmd_gaming)
    c = csub.add_parser("set", help="Change a clip's range, speed, grade, fade or blur")
    c.add_argument("id")
    c.add_argument("--in", dest="src_in")
    c.add_argument("--out", dest="src_out")
    c.add_argument("--dur")
    c.add_argument("--speed", type=float)
    c.add_argument("--fit-beats", type=float)
    c.add_argument("--fit-ms", type=int)
    c.add_argument("--label")
    c.add_argument("--grade")
    c.add_argument("--grade-intensity", type=float)
    c.add_argument("--audio", choices=["on", "off"])
    c.add_argument("--fade-out")
    c.add_argument("--fade-ease", choices=["in", "out", "inOut", "linear"])
    c.add_argument("--fade-start-ms", type=int)
    c.add_argument("--blur-in-ms", type=int)
    c.add_argument("--no-build", action="store_true")
    c.set_defaults(func=cmd_gaming)
    c = csub.add_parser("remove", help="Remove a clip")
    c.add_argument("id")
    c.add_argument("--no-build", action="store_true")
    c.set_defaults(func=cmd_gaming)
    c = csub.add_parser("split", help="Split a clip at a source time")
    c.add_argument("id")
    c.add_argument("--at-src", required=True)
    c.add_argument("--no-build", action="store_true")
    c.set_defaults(func=cmd_gaming)
    c = csub.add_parser("move", help="Move a clip to a new position")
    c.add_argument("id")
    c.add_argument("--index", type=int, required=True)
    c.add_argument("--no-build", action="store_true")
    c.set_defaults(func=cmd_gaming)
    c = csub.add_parser("snap", help="Snap a clip's end to the nearest music beat (changes speed)")
    c.add_argument("id")
    c.add_argument("--no-build", action="store_true")
    c.set_defaults(func=cmd_gaming)

    # gaming look
    g = gsub.add_parser("look", help="Set the color grade preset for one clip or all clips")
    lsub = g.add_subparsers(dest="gaming_look_cmd", metavar="ACTION")
    lsub.required = True
    l = lsub.add_parser("set", help="Apply a grade preset")
    l.add_argument("target", help="Clip id or 'all'")
    l.add_argument("--preset", required=True, help="|".join(gaming_mod.GRADE_NAMES) + "|none")
    l.add_argument("--intensity", type=float, default=1.0)
    l.add_argument("--vignette", type=float)
    l.add_argument("--grain", type=float)
    l.add_argument("--bloom", type=float)
    l.add_argument("--no-build", action="store_true")
    l.set_defaults(func=cmd_gaming)

    # gaming fx
    g = gsub.add_parser("fx", help="Lighting and camera effects (flash, dip, dim, tint, vignette, spotlight, pulse, shake, zoom, glitchbars, crt)")
    fsub = g.add_subparsers(dest="gaming_fx_cmd", metavar="ACTION")
    fsub.required = True
    f = fsub.add_parser("add", help="Add an effect")
    f.add_argument("type", help="|".join(gaming_mod.FX_TYPES))
    _add_anchor_args(f)
    f.add_argument("--duration-ms", type=int, help="Effect length (default depends on type; 'clip' spans the anchored clip)")
    f.add_argument("--param", action="append", default=[], metavar="KEY=VALUE", help="Extra effect parameter")
    f.add_argument("--color")
    f.add_argument("--opacity", type=float)
    f.add_argument("--to", type=float, help="Target opacity for dip (0..1)")
    f.add_argument("--ease", choices=["in", "out", "inOut", "linear"])
    f.add_argument("--strength", type=float)
    f.add_argument("--x", type=float, help="Focus X percent (zoom/spotlight)")
    f.add_argument("--y", type=float, help="Focus Y percent (zoom/spotlight)")
    f.add_argument("--radius", type=float)
    f.add_argument("--darkness", type=float)
    f.add_argument("--scale", type=float)
    f.add_argument("--mode", choices=["punch", "hold"])
    f.add_argument("--amp", type=float, help="Shake amplitude in px")
    f.add_argument("--decay-ms", type=int)
    f.add_argument("--attack-ms", type=int)
    f.add_argument("--release-ms", type=int)
    f.add_argument("--hold-ms", type=int)
    f.add_argument("--blend", help="CSS mix-blend-mode: screen, multiply, overlay, soft-light, color")
    f.add_argument("--every-ms", type=int, help="Pulse interval when no music beats exist")
    f.add_argument("--no-build", action="store_true")
    f.set_defaults(func=cmd_gaming)
    f = fsub.add_parser("list", help="List effects")
    f.set_defaults(func=cmd_gaming)
    f = fsub.add_parser("remove", help="Remove an effect")
    f.add_argument("id")
    f.add_argument("--no-build", action="store_true")
    f.set_defaults(func=cmd_gaming)

    # gaming sfx
    g = gsub.add_parser("sfx", help="Sound effects with automatic transient alignment")
    ssub = g.add_subparsers(dest="gaming_sfx_cmd", metavar="ACTION")
    ssub.required = True
    sf = ssub.add_parser("add", help="Add a sound effect")
    sf.add_argument("--name", help="Built-in pack name (bruh, vine-boom, whoosh, ...) or a previously ingested slug")
    sf.add_argument("--file", help="Your own sound file")
    sf.add_argument("--url", help="Download a sound effect from a URL")
    sf.add_argument("--slug", help="Name to store a downloaded/file sound under")
    _add_anchor_args(sf, offset=False)
    sf.add_argument("--offset-ms", type=int, help="Lag after the anchor (default: one frame, e.g. 17 ms at 60 fps)")
    sf.add_argument("--volume", type=float, default=1.0)
    sf.add_argument("--duration-ms", type=int)
    sf.add_argument("--no-build", action="store_true")
    sf.set_defaults(func=cmd_gaming)
    sf = ssub.add_parser("set", help="Retarget or restyle a sound effect")
    sf.add_argument("id")
    sf.add_argument("--name")
    sf.add_argument("--file")
    sf.add_argument("--url")
    _add_anchor_args(sf, offset=False)
    sf.add_argument("--offset-ms", type=int)
    sf.add_argument("--volume", type=float)
    sf.add_argument("--no-build", action="store_true")
    sf.set_defaults(func=cmd_gaming)
    sf = ssub.add_parser("list", help="List sound effects with aligned start times")
    sf.set_defaults(func=cmd_gaming)
    sf = ssub.add_parser("remove", help="Remove a sound effect")
    sf.add_argument("id")
    sf.add_argument("--no-build", action="store_true")
    sf.set_defaults(func=cmd_gaming)

    # gaming music
    g = gsub.add_parser("music", help="Music bed, beat analysis and ducking")
    msub = g.add_subparsers(dest="gaming_music_cmd", metavar="ACTION")
    msub.required = True
    m = msub.add_parser("set", help="Set the music track (analyzes tempo and beats)")
    m.add_argument("--file", required=True)
    m.add_argument("--gain", type=float, default=0.8)
    m.add_argument("--fade-in-ms", type=int, default=150)
    m.add_argument("--fade-out-ms", type=int, default=600)
    m.add_argument("--no-loop", action="store_true", help="Do not loop a short track")
    m.add_argument("--no-build", action="store_true")
    m.set_defaults(func=cmd_gaming)
    m = msub.add_parser("show", help="Show the music bed and duck regions")
    m.set_defaults(func=cmd_gaming)
    m = msub.add_parser("clear", help="Remove the music bed")
    m.add_argument("--no-build", action="store_true")
    m.set_defaults(func=cmd_gaming)
    md = msub.add_parser("duck", help="Duck the music under a voice line or moment")
    dsub = md.add_subparsers(dest="gaming_duck_cmd", metavar="ACTION")
    dsub.required = True
    d = dsub.add_parser("add", help="Add a duck region")
    _add_anchor_args(d)
    d.add_argument("--amount", type=float, default=0.35, help="Music multiplier while ducked (0.35 = 35%%)")
    d.add_argument("--hold-ms", type=int, default=800)
    d.add_argument("--attack-ms", type=int, default=120)
    d.add_argument("--release-ms", type=int, default=350)
    d.add_argument("--no-build", action="store_true")
    d.set_defaults(func=cmd_gaming)
    d = dsub.add_parser("remove", help="Remove a duck region (1-based index, or 'all')")
    d.add_argument("index")
    d.add_argument("--no-build", action="store_true")
    d.set_defaults(func=cmd_gaming)

    # gaming text
    g = gsub.add_parser("text", help="Meme, POV, glitch-title, label and subtitle overlays")
    tsub = g.add_subparsers(dest="gaming_text_cmd", metavar="ACTION")
    tsub.required = True
    t = tsub.add_parser("add", help="Add a text overlay")
    t.add_argument("--text", required=True)
    t.add_argument("--style", choices=list(gaming_mod.TEXT_STYLES), default="meme")
    _add_anchor_args(t)
    t.add_argument("--duration-ms", type=int)
    t.add_argument("--color")
    t.add_argument("--size", type=float, help="Font size in px on a 1080-wide canvas")
    t.add_argument("--position", help="meme/label: top-left, top-right, bottom-left; label/subtitle position")
    t.add_argument("--rotation", type=float)
    t.add_argument("--word-ms", type=int, help="Glitch style: ms each word stays on screen")
    t.add_argument("--max-chars", type=int, help="POV style: wrap width")
    t.add_argument("--top", type=int, help="POV style: top offset px")
    t.add_argument("--bottom", type=int, help="Subtitle style: bottom offset px")
    t.add_argument("--no-build", action="store_true")
    t.set_defaults(func=cmd_gaming)
    t = tsub.add_parser("list", help="List text overlays")
    t.set_defaults(func=cmd_gaming)
    t = tsub.add_parser("remove", help="Remove a text overlay")
    t.add_argument("id")
    t.add_argument("--no-build", action="store_true")
    t.set_defaults(func=cmd_gaming)

    return p


# ---------------------------------------------------------------------------
# Command handlers
# ---------------------------------------------------------------------------

def _project(args):
    return Project.find(getattr(args, "project", None) or ".")


def cmd_doctor(args):
    project = None
    try:
        project = _project(args)
    except CutlineError:
        project = None
    data = run_doctor(project)
    return data, 0 if data["ok"] else 1


def cmd_adopt(args):
    result = create_project(
        args.dir, engine=args.engine, entry=args.entry, width=args.width,
        height=args.height, fps=args.fps, duration=args.duration,
        audio=args.audio, name=args.name, script=args.script,
    )
    return result, 0


def cmd_transcribe(args):
    project = _project(args)
    result = operations.cmd_transcribe(
        project, audio=args.audio, engine=args.engine, model=args.model,
        language=args.language, timing=args.timing, srt=args.srt,
    )
    return result, 0


def cmd_transcript_show(args):
    project = _project(args)
    transcript = load_transcript(project)
    words = transcript.get("words") or []
    if args.from_time is not None or args.to_time is not None:
        start = parse_time(args.from_time, field="--from") if args.from_time is not None else 0
        end = parse_time(args.to_time, field="--to") if args.to_time is not None else 10**12
        words = [w for w in words if start <= w["start_ms"] < end]
    if args.limit and args.limit > 0:
        words = words[:args.limit]
    return {
        "engine": transcript.get("engine"),
        "model": transcript.get("model"),
        "language": transcript.get("language"),
        "audio": transcript.get("audio"),
        "text": join_words(w["text"] for w in words) if (args.from_time or args.to_time or args.limit) else transcript.get("text"),
        "words": words,
        "total_words": len(transcript.get("words") or []),
    }, 0


def cmd_transcript_align(args):
    project = _project(args)
    result = operations.cmd_transcript_align(project, script=args.script)
    return result, 0


def cmd_captions_build(args):
    project = _project(args)
    result = operations.cmd_captions_build(
        project, max_chars=args.max_chars, max_ms=args.max_ms,
        min_ms=args.min_ms, max_lines=args.max_lines, enabled=not args.disabled,
    )
    return result, 0


def cmd_captions_list(args):
    project = _project(args)
    state = project.load_state()
    cues = state["captions"].get("cues", [])
    if args.at:
        t = parse_time(args.at, field="--at")
        cues = [c for c in cues if c["start_ms"] <= t < c["end_ms"]]
    return {"cues": cues, "count": len(cues), "enabled": state["captions"].get("enabled", True)}, 0


def cmd_captions_update(args):
    project = _project(args)
    start_ms = parse_time(args.start, field="--start") if args.start is not None else None
    end_ms = parse_time(args.end, field="--end") if args.end is not None else None
    if args.text is None and start_ms is None and end_ms is None:
        raise InputError("captions update needs at least one of --text, --start, --end")
    result = operations.cmd_caption_update(project, args.id, text=args.text, start_ms=start_ms, end_ms=end_ms)
    return result, 0


def cmd_captions_remove(args):
    project = _project(args)
    return operations.cmd_caption_remove(project, args.id), 0


def cmd_captions_export(args):
    from . import captions as captions_mod
    project = _project(args)
    state = project.load_state()
    project_data = project.load_project()
    content = captions_mod.export_srt(project_data, state) if args.format == "srt" else captions_mod.export_vtt(project_data, state)
    output = None
    if args.output:
        out = Path(args.output).expanduser().resolve()
        atomic_write_bytes(out, content.encode("utf-8"))
        output = str(out)
    return {"format": args.format, "content": content, "output": output, "count": len(state["captions"].get("cues", []))}, 0


def _overlay_kwargs(args, *, adding=False):
    kwargs = {}
    for key in ("text", "style", "slot", "box", "from_word"):
        val = getattr(args, key, None)
        if val is not None:
            kwargs[key] = val
    if getattr(args, "occurrence", None) is not None:
        kwargs["occurrence"] = args.occurrence
    offset = getattr(args, "offset", None)
    if offset is not None:
        kwargs["offset_ms"] = _seconds_ms(offset, "--offset", allow_negative=True)
    if getattr(args, "start", None) is not None:
        kwargs["start_ms"] = parse_time(args.start, field="--start")
    if getattr(args, "end", None) is not None:
        kwargs["end_ms"] = parse_time(args.end, field="--end")
    if getattr(args, "hold", None) is not None:
        kwargs["hold_ms"] = _seconds_ms(args.hold, "--hold", positive=True)
    if hasattr(args, "force"):
        kwargs["force"] = bool(args.force)
    if adding and getattr(args, "id", None):
        kwargs["overlay_id"] = args.id
    return kwargs


def cmd_overlay_add(args):
    project = _project(args)
    if args.box and args.slot:
        raise InputError("Use either --box or --slot, not both")
    if args.from_word and (args.start is not None or args.end is not None):
        raise InputError("Use either --from-word or --start/--end, not both")
    if not args.from_word and (args.start is None or args.end is None):
        raise InputError("overlay add needs --from-word (with optional --hold) or both --start and --end")
    result = operations.cmd_overlay_add(project, **_overlay_kwargs(args, adding=True))
    return result, 0


def cmd_overlay_list(args):
    project = _project(args)
    state = project.load_state()
    overlays = state.get("overlays", [])
    if args.at:
        t = parse_time(args.at, field="--at")
        overlays = [o for o in overlays if o["start_ms"] <= t < o["end_ms"]]
    return {"overlays": overlays, "count": len(overlays)}, 0


def cmd_overlay_update(args):
    project = _project(args)
    kwargs = _overlay_kwargs(args)
    if not kwargs:
        raise InputError("overlay update needs at least one field to change")
    return operations.cmd_overlay_update(project, args.id, **kwargs), 0


def cmd_overlay_remove(args):
    project = _project(args)
    return operations.cmd_overlay_remove(project, args.id), 0


def cmd_overlay_find_space(args):
    project = _project(args)
    if args.from_word:
        start_ms = end_ms = None
        hold_ms = _seconds_ms(args.hold, "--hold", positive=True) if args.hold is not None else 2500
        offset_ms = _seconds_ms(args.offset, "--offset", allow_negative=True) if args.offset is not None else 0
    else:
        if args.start is None or args.end is None:
            raise InputError("find-space needs --from-word or both --start and --end")
        start_ms = parse_time(args.start, field="--start")
        end_ms = parse_time(args.end, field="--end")
        hold_ms = None
        offset_ms = 0
    result = operations.cmd_overlay_find_space(
        project, text=args.text, style=args.style, start_ms=start_ms, end_ms=end_ms,
        from_word=args.from_word, occurrence=args.occurrence, offset_ms=offset_ms, hold_ms=hold_ms,
    )
    return result, 0


def cmd_at(args):
    project = _project(args)
    time_ms = parse_time(args.time, field="TIME")
    return operations.cmd_inspect(project, time_ms, point=_parse_point(args.point)), 0


def cmd_find(args):
    project = _project(args)
    return operations.cmd_find(project, " ".join(args.query)), 0


def cmd_sync_check(args):
    project = _project(args)
    result = operations.cmd_sync_check(project)
    ok = result["summary"]["ok"] and (not args.strict or result["summary"]["warnings"] == 0)
    result["ok"] = ok
    return result, 0 if ok else 1


def cmd_sync_at(args):
    project = _project(args)
    time_ms = parse_time(args.time, field="TIME")
    info = operations.cmd_inspect(project, time_ms)
    from .overlays import check_overlay_sync
    anchors = check_overlay_sync(project.load_project(), project.load_state(), load_transcript(project))
    active_ids = {o["id"] for o in info["active"]["overlays"]}
    return {
        "at_ms": info["at_ms"], "display": info["display"], "frame": info["frame"],
        "active": info["active"],
        "anchors": [a for a in anchors if a.get("target") in active_ids],
        "body": "librosa-like waveform analysis is not part of the core; latency is read from word timestamps and anchors.",
    }, 0


def cmd_check(args):
    project = _project(args)
    at_ms = parse_time(args.visual_at, field="--visual-at") if args.visual_at else None
    report = operations.cmd_check(
        project, engine_check=args.engine_check, strict=args.strict,
        visual=bool(args.visual or at_ms is not None), visual_at=at_ms, visual_elements=not args.no_elements,
        force_retention=bool(getattr(args, "retention", False)),
    )
    return report, 0 if report["ok"] else 1


def _ms_or_seconds(args, ms_attr, sec_attr, field, *, positive=False, allow_negative=False):
    ms = getattr(args, ms_attr, None)
    if ms is not None:
        if not allow_negative and ms < 0:
            raise InputError(f"{field} cannot be negative")
        if positive and ms <= 0:
            raise InputError(f"{field} must be greater than zero")
        return int(ms)
    sec = getattr(args, sec_attr, None)
    if sec is None:
        return None
    return _seconds_ms(sec, field, allow_negative=allow_negative, positive=positive)


def cmd_beats_extract(args):
    project = _project(args)
    return operations.cmd_beats_extract(project, audio=args.audio), 0


def cmd_beats_list(args):
    project = _project(args)
    from_ms = parse_time(args.from_time, field="--from") if args.from_time else None
    to_ms = parse_time(args.to_time, field="--to") if args.to_time else None
    return operations.cmd_beats_list(project, from_ms=from_ms, to_ms=to_ms), 0


def cmd_visual_check(args):
    project = _project(args)
    at_ms = parse_time(args.at, field="--at") if args.at else None
    report = operations.cmd_visual_check(
        project, at_ms=at_ms, layout=not args.no_elements, timeout=args.timeout,
        force_retention=bool(getattr(args, "retention", False)),
    )
    ok = report["ok"] and (not args.strict or report["summary"]["warning"] == 0)
    report["ok"] = ok
    return report, 0 if ok else 1


def cmd_retention_init(args):
    project = _project(args)
    result = operations.cmd_retention_init(project, enabled=not args.disable)
    return result, 0


def cmd_retention_check(args):
    project = _project(args)
    at_ms = parse_time(args.at, field="--at") if args.at else None
    report = operations.cmd_retention_check(project, at_ms=at_ms, timeout=args.timeout)
    ok = report["ok"] and (not args.strict or report["summary"]["warning"] == 0)
    report["ok"] = ok
    return report, 0 if ok else 1


def cmd_retention_tokens(args):
    project = _project(args)
    bundle = retention_mod.load_bundle(project)
    return {
        "skill_dir": bundle["skill_dir"],
        "skill": bundle["meta"],
        "tokens": bundle["tokens"],
        "rules": bundle["rules"],
    }, 0


def cmd_cut(args):
    project = _project(args)
    new_ms = _ms_or_seconds(args, "to_ms", "to", "--to")
    if new_ms is None:
        raise InputError("cut needs --to or --to-ms")
    return operations.cmd_cut(project, args.scene, new_ms, dry_run=args.dry_run), 0


def cmd_transition_add(args):
    project = _project(args)
    duration_ms = _ms_or_seconds(args, "duration_ms", "duration", "--duration", positive=True)
    if duration_ms is None:
        duration_ms = 500
    return operations.cmd_transition_add(project, args.scene, kind=args.kind, duration_ms=duration_ms, from_scene=args.from_scene), 0


def cmd_transition_list(args):
    project = _project(args)
    at_ms = parse_time(args.at, field="--at") if args.at else None
    return operations.cmd_transition_list(project, at_ms=at_ms), 0


def cmd_transition_update(args):
    project = _project(args)
    duration_ms = _ms_or_seconds(args, "duration_ms", "duration", "--duration", positive=True)
    if args.at and args.at_ms is not None:
        raise InputError("Use either --at or --at-ms, not both")
    at_ms = args.at_ms if args.at_ms is not None else (parse_time(args.at, field="--at") if args.at else None)
    return operations.cmd_transition_update(
        project, args.id, kind=args.kind, duration_ms=duration_ms, at_ms=at_ms,
        from_scene=args.from_scene, scene=args.scene,
    ), 0


def cmd_transition_remove(args):
    project = _project(args)
    return operations.cmd_transition_remove(project, args.id), 0


def cmd_animate(args):
    project = _project(args)
    result = operations.cmd_animate(
        project, args.target, preset=args.preset, in_ms=args.in_ms, out_ms=args.out_ms, clear=args.clear,
    )
    return result, 0


def cmd_shift(args):
    project = _project(args)
    delta_ms = _ms_or_seconds(args, "by_ms", "by", "--by", allow_negative=True)
    return operations.cmd_shift(project, args.target, delta_ms, dry_run=args.dry_run), 0


def cmd_align(args):
    project = _project(args)
    result = operations.cmd_align(
        project, args.target, to_word=args.to_word, occurrence=args.occurrence,
        to_beat=args.to_beat, to_sentence=args.to_sentence,
        to_nearest_beat=args.to_nearest_beat, to_nearest_word=args.to_nearest_word,
        which=args.which, offset_ms=args.offset_ms, force=args.force, dry_run=args.dry_run,
    )
    return result, 0


def cmd_frame(args):
    project = _project(args)
    time_ms = parse_time(args.time, field="TIME")
    out = Path(args.output).expanduser().resolve()
    if out.suffix.lower() in (".mp4", ".mov", ".webm", ".mkv"):
        raise InputError("Cutline never renders video. Use an image path (.png/.jpg/.webp) for stills.")
    result = operations.cmd_frame(project, time_ms, str(out), zoom=args.zoom)
    return result, 0


def cmd_apply(args):
    project = _project(args)
    return operations.cmd_apply(project), 0


def cmd_notes_list(args):
    project = _project(args)
    annotations = project.load_annotations()
    items = annotations["annotations"]
    if args.open:
        items = [a for a in items if a.get("status") != "resolved"]
    items = sorted(items, key=lambda a: (a["time_ms"], a["id"]))
    open_count = sum(1 for a in annotations["annotations"] if a.get("status") != "resolved")
    return {"annotations": items, "count": len(items), "open": open_count, "total": len(annotations["annotations"])}, 0


def _find_annotation(annotations, annotation_id):
    target = next((a for a in annotations["annotations"] if a["id"] == annotation_id), None)
    if target is None:
        from .errors import NotFoundError
        raise NotFoundError(f"Annotation not found: {annotation_id}", code="annotation_not_found")
    return target


def cmd_notes_show(args):
    project = _project(args)
    annotations = project.load_annotations()
    return {"annotation": _find_annotation(annotations, args.id)}, 0


def cmd_notes_resolve(args):
    project = _project(args)
    return ann_mod.update_annotation(project, args.id, status="resolved", note=args.note), 0


def cmd_notes_reopen(args):
    project = _project(args)
    return ann_mod.update_annotation(project, args.id, status="open"), 0


def cmd_notes_delete(args):
    project = _project(args)
    return ann_mod.delete_annotation(project, args.id), 0


def cmd_notes_export(args):
    project = _project(args)
    annotations = project.load_annotations()
    if args.format == "md":
        content = ann_mod.export_markdown(project, annotations)
    else:
        content = json.dumps({
            "project": project.load_project(),
            "annotations": sorted(annotations["annotations"], key=lambda a: (a["time_ms"], a["id"])),
        }, indent=2, ensure_ascii=False) + "\n"
    output = None
    if args.output:
        out = Path(args.output).expanduser().resolve()
        atomic_write_bytes(out, content.encode("utf-8"))
        output = str(out)
    return {"format": args.format, "content": content, "output": output, "count": len(annotations["annotations"])}, 0


def cmd_history(args):
    project = _project(args)
    items = history(project)
    return {"revisions": items[:args.limit] if args.limit else items}, 0


def cmd_undo(args):
    project = _project(args)
    result = undo(project, force=args.force)
    result["state"] = project.load_state()
    result["annotations"] = project.load_annotations()
    return result, 0


def cmd_handoff(args):
    project = _project(args)
    visual_at = parse_time(args.visual_at, field="--visual-at") if args.visual_at else None
    result = operations.cmd_handoff(
        project, visual=not args.no_visual, visual_at=visual_at, engine_check=args.engine_check,
    )
    return result, 0 if result["ready"] else 1


def _gaming_params(args):
    """Collect fx/text params from CLI flags + --param key=value."""
    params = {}
    for item in getattr(args, "param", None) or []:
        if "=" not in str(item):
            raise InputError(f"--param must be KEY=VALUE, got {item!r}")
        k, v = str(item).split("=", 1)
        params[k.strip()] = v.strip()
    flag_map = {
        "color": "color", "opacity": "opacity", "to": "to", "ease": "ease", "strength": "strength",
        "x": "x", "y": "y", "radius": "radius", "darkness": "darkness", "scale": "scale", "mode": "mode",
        "amp": "amplitude", "decay_ms": "decay_ms", "attack_ms": "attack_ms", "release_ms": "release_ms",
        "hold_ms": "hold_ms", "blend": "blend", "every_ms": "every_ms", "rotation": "rotation",
        "word_ms": "word_ms", "max_chars": "max_chars", "top": "top", "bottom": "bottom",
        "position": "position", "size": "size",
    }
    for attr, key in flag_map.items():
        val = getattr(args, attr, None)
        if val is not None:
            params[key] = val
    return params


def _gaming_anchor(project, args):
    plan = gaming_mod.load_plan(project)
    return gaming_mod.make_anchor(
        project, plan,
        at_src=args.at_src, at_ms=args.at, at_beat=args.at_beat,
        at_clip=args.at_clip, clip=getattr(args, "clip_anchor", None),
        offset_ms=getattr(args, "anchor_offset_ms", 0) or 0,
    )


def _parse_fade_out(raw):
    if raw is None:
        return None
    if str(raw).lower() in ("off", "none"):
        return "off"
    try:
        return float(raw)
    except ValueError as exc:
        raise InputError("--fade-out must be a number between 0 and 1, or 'off'") from exc


def _audio_flag(raw):
    if raw is None:
        return None
    return raw == "on"


def cmd_gaming(args):
    action = args.gaming_cmd
    if action == "new":
        data = gaming_mod.new_piece(
            args.dir, args.video, music=args.music, aspect=args.aspect, width=args.width, height=args.height,
            fps=args.fps, name=args.name, template=args.template,
        )
        return data, 0
    if action == "sfx-pack":
        return gaming_mod.sfx_pack_list(), 0
    project = _project(args)
    if action == "scan":
        data = gaming_mod.scan_source(project, every=args.every, sheet=not args.no_sheet, sheet_path=args.sheet)
        return data, 0
    if action == "transcribe":
        data = gaming_mod.transcribe_source(project, model=args.model, language=args.language)
        return data, 0
    if action == "find":
        data = gaming_mod.find_in_source(project, " ".join(args.phrase), occurrence=args.occurrence)
        return data, 0
    if action == "brief":
        story = notes = None
        cast = None
        for item in args.set_items or []:
            if "=" not in item:
                raise InputError("--set must be KEY=VALUE (story=..., notes=..., cast=Shadow:me,Clyde:friend)")
            k, v = item.split("=", 1)
            k = k.strip().lower()
            if k == "story":
                story = v
            elif k == "notes":
                notes = v
            elif k == "cast":
                cast = {}
                for pair in v.split(","):
                    if ":" in pair:
                        name, who = pair.split(":", 1)
                        cast[name.strip()] = who.strip()
            else:
                raise InputError(f"Unknown brief key: {k}")
        if story is not None or notes is not None or cast is not None:
            gaming_mod.save_brief(project, story=story, notes=notes, cast=cast)
        return gaming_mod.brief_data(project), 0
    if action == "plan":
        data = gaming_mod.plan_summary(project)
        return data, 0 if data["ok"] else 1
    if action == "build":
        plan = gaming_mod.load_plan(project)
        data = gaming_mod._strip_build(gaming_mod.build_piece(project, plan))
        return data, 0
    if action == "check":
        summary = gaming_mod.plan_summary(project)
        issues = summary.get("issues") or []
        counts = {sev: sum(1 for i in issues if i.get("severity") == sev) for sev in ("error", "warning", "info")}
        report = {
            "ok": counts["error"] == 0,
            "checked_at": gaming_mod._now(),
            "summary": {**counts, "total": len(issues)},
            "total_ms": summary.get("total_ms"),
            "canvas": summary.get("canvas"),
            "issues": issues,
        }
        gaming_mod.write_json(project.meta / "gaming-check.json", report)
        return report, 0 if report["ok"] else 1
    if action == "rhythm":
        return gaming_mod.rhythm_info(project), 0
    if action == "contact-sheet":
        return gaming_mod.make_contact_sheet(project, fps=args.fps, out=args.output), 0
    if action == "render":
        data = gaming_mod.render_piece(
            project, output=args.output, draft=args.draft, normalize=not args.no_normalize, timeout=args.timeout,
        )
        return data, 0 if data.get("ready") and data.get("rendered") else 1

    build = not getattr(args, "no_build", False)
    if action == "clip":
        sub = args.gaming_clip_cmd
        if sub == "add":
            data = gaming_mod.add_clip(
                project, src_in=args.src_in, src_out=args.src_out, dur=args.dur, speed=args.speed,
                fit_beats=args.fit_beats, fit_ms=args.fit_ms, label=args.label, after=args.after, index=args.index,
                grade=args.grade, grade_intensity=args.grade_intensity, audio=_audio_flag(args.audio),
                fade_out=_parse_fade_out(args.fade_out), fade_ease=args.fade_ease, fade_start_ms=args.fade_start_ms,
                blur_in_ms=args.blur_in_ms, build=build,
            )
        elif sub == "list":
            summary = gaming_mod.plan_summary(project)
            data = {"clips": summary["clips"], "total_ms": summary["total_ms"], "count": len(summary["clips"])}
        elif sub == "set":
            data = gaming_mod.set_clip(
                project, args.id, src_in=args.src_in, src_out=args.src_out, dur=args.dur, speed=args.speed,
                fit_beats=args.fit_beats, fit_ms=args.fit_ms, label=args.label, grade=args.grade,
                grade_intensity=args.grade_intensity, audio=_audio_flag(args.audio),
                fade_out=_parse_fade_out(args.fade_out), fade_ease=args.fade_ease,
                fade_start_ms=args.fade_start_ms, blur_in_ms=args.blur_in_ms, build=build,
            )
        elif sub == "remove":
            data = gaming_mod.remove_clip(project, args.id, build=build)
        elif sub == "split":
            data = gaming_mod.split_clip(project, args.id, args.at_src, build=build)
        elif sub == "move":
            data = gaming_mod.move_clip(project, args.id, args.index, build=build)
        elif sub == "snap":
            data = gaming_mod.snap_clip(project, args.id, build=build)
        else:
            raise InputError(f"Unknown clip action: {sub}")
        return data, 0
    if action == "look":
        data = gaming_mod.look_set(
            project, args.target, preset=args.preset, intensity=args.intensity,
            vignette=args.vignette, grain=args.grain, bloom=args.bloom, build=build,
        )
        return data, 0
    if action == "fx":
        sub = args.gaming_fx_cmd
        if sub == "add":
            duration = args.duration_ms
            anchor = _gaming_anchor(project, args)
            data = gaming_mod.add_fx(project, args.type, anchor=anchor, duration_ms=duration,
                                     params=_gaming_params(args), build=build)
        elif sub == "list":
            data = {"fx": gaming_mod.plan_summary(project)["fx"]}
        elif sub == "remove":
            data = gaming_mod.remove_fx(project, args.id, build=build)
        else:
            raise InputError(f"Unknown fx action: {sub}")
        return data, 0
    if action == "sfx":
        sub = args.gaming_sfx_cmd
        if sub == "add":
            anchor = _gaming_anchor(project, args)
            data = gaming_mod.add_sfx(
                project, name=args.name, file=args.file, url=args.url, anchor=anchor,
                offset_ms=args.offset_ms, volume=args.volume, duration_ms=args.duration_ms, build=build, slug=args.slug,
            )
        elif sub == "set":
            anchor = None
            if any(x is not None for x in (args.at_src, args.at, args.at_beat, args.at_clip, args.clip_anchor)):
                anchor = _gaming_anchor(project, args)
            data = gaming_mod.set_sfx(
                project, args.id, anchor=anchor, offset_ms=args.offset_ms, volume=args.volume,
                name=args.name, file=args.file, url=args.url, build=build,
            )
        elif sub == "list":
            data = {"sfx": gaming_mod.plan_summary(project)["sfx"]}
        elif sub == "remove":
            data = gaming_mod.remove_sfx(project, args.id, build=build)
        else:
            raise InputError(f"Unknown sfx action: {sub}")
        return data, 0
    if action == "music":
        sub = args.gaming_music_cmd
        if sub == "set":
            data = gaming_mod.set_music(
                project, file=args.file, gain=args.gain, fade_in_ms=args.fade_in_ms,
                fade_out_ms=args.fade_out_ms, loop=not args.no_loop, build=build,
            )
        elif sub == "show":
            summary = gaming_mod.plan_summary(project)
            data = {"music": summary["music"], "beats": summary["beats"]}
        elif sub == "clear":
            data = gaming_mod.clear_music(project, build=build)
        elif sub == "duck":
            dsub = args.gaming_duck_cmd
            if dsub == "add":
                anchor = _gaming_anchor(project, args)
                data = gaming_mod.add_duck(
                    project, anchor=anchor, amount=args.amount, hold_ms=args.hold_ms,
                    attack_ms=args.attack_ms, release_ms=args.release_ms, build=build,
                )
            elif dsub == "remove":
                data = gaming_mod.remove_duck(project, args.index, build=build)
            else:
                raise InputError(f"Unknown duck action: {dsub}")
        else:
            raise InputError(f"Unknown music action: {sub}")
        return data, 0
    if action == "text":
        sub = args.gaming_text_cmd
        if sub == "add":
            anchor = _gaming_anchor(project, args)
            data = gaming_mod.add_text(
                project, text=args.text, style=args.style, anchor=anchor, duration_ms=args.duration_ms,
                params=_gaming_params(args), build=build,
            )
        elif sub == "list":
            data = {"text": gaming_mod.plan_summary(project)["text"]}
        elif sub == "remove":
            data = gaming_mod.remove_text(project, args.id, build=build)
        else:
            raise InputError(f"Unknown text action: {sub}")
        return data, 0
    raise InputError(f"Unknown gaming action: {action}")


# ---------------------------------------------------------------------------
# Human output
# ---------------------------------------------------------------------------

def _q(text, limit=None):
    text = str(text)
    if limit and len(text) > limit:
        text = text[:limit - 1] + "…"
    return text


def _print_issue_list(issues, stream=sys.stdout):
    for issue in issues:
        at = f" @ {fmt_time(issue['time_ms'])}" if issue.get("time_ms") is not None else ""
        print(f"  [{issue['severity'].upper():7}] {issue['code']}{at}: {issue['message']}", file=stream)
        if issue.get("fix"):
            print(f"            fix: {issue['fix']}", file=stream)


def print_human(command, data):
    out = sys.stdout
    if command in ("adopt", "init"):
        p = data["project"]
        c = p["canvas"]
        print(f"Adopted {p['name']} ({p['engine']}) at {data['project_dir']}")
        print(f"  entry: {p['entry']} | canvas: {c['width']}x{c['height']} @ {c['fps']} fps | duration: {c['duration_ms'] / 1000:.2f}s")
        print(f"  audio: {p.get('audio') or '(none)'} | scenes indexed: {len(data['index'].get('scenes') or [])}")
        for warning in data.get("warnings") or []:
            print(f"  warning: {warning}")
    elif command == "transcribe":
        t = data["transcript"]
        words = t["words"]
        print(f"Transcribed {len(words)} words with {t.get('engine')}/{t.get('model')} ({t.get('audio', {}).get('duration_ms', 0) / 1000:.2f}s audio)")
        if words:
            print(f"  first: {fmt_time(words[0]['start_ms'])} {words[0]['text']!r}")
            print(f"  last:  {fmt_time(words[-1]['end_ms'])} {words[-1]['text']!r}")
        print(f"  saved: {data['path']}")
        print(f"  text:  {_q(t.get('text', ''), 150)}")
    elif command == "transcript show":
        print(f"{data['total_words']} words ({data.get('engine')}/{data.get('model')})")
        for w in data["words"]:
            print(f"  {fmt_time(w['start_ms'], digits=3)}–{fmt_time(w['end_ms'], digits=3)}  {w['text']}")
    elif command == "transcript align":
        t = data["transcript"]
        print(f"Aligned {data['words_after']} words ({data['words_before']} before) to script {data['script']}")
        print(f"  timing from: {t.get('engine')}/{t.get('model')} | spelling from: script")
        print(f"  text: {_q(t.get('text', ''), 150)}")
    elif command == "captions build":
        cues = data["cues"]
        state = data["state"]
        print(f"Built {len(cues)} caption cues (revision {state.get('revision')})")
        for cue in cues[:8]:
            print(f"  {cue['id']}  {fmt_time(cue['start_ms'])}–{fmt_time(cue['end_ms'])}  {_q(cue['text'], 64)}")
        if len(cues) > 8:
            print(f"  … {len(cues) - 8} more (use `cutline captions list --json`)")
    elif command == "captions list":
        print(f"{data['count']} caption cue(s)" + ("" if data["enabled"] else " [disabled]"))
        for cue in data["cues"]:
            print(f"  {cue['id']}  {fmt_time(cue['start_ms'])}–{fmt_time(cue['end_ms'])}  {_q(cue['text'], 70)}")
    elif command == "captions update":
        cue = data["cue"]
        print(f"Updated {cue['id']}: {fmt_time(cue['start_ms'])}–{fmt_time(cue['end_ms'])}  {_q(cue['text'], 70)}")
    elif command == "captions remove":
        print(f"Removed caption {data['removed']}")
    elif command == "captions export":
        if data["output"]:
            print(f"Wrote {data['count']} cues ({data['format']}) to {data['output']}")
        else:
            sys.stdout.write(data["content"])
    elif command == "overlay add":
        ov = data["overlay"]
        _print_overlay(ov, prefix="Added ")
    elif command == "overlay update":
        ov = data["overlay"]
        _print_overlay(ov, prefix="Updated ")
    elif command == "overlay remove":
        print(f"Removed overlay {data['removed']}")
    elif command == "overlay list":
        print(f"{data['count']} overlay(s)")
        for ov in data["overlays"]:
            _print_overlay(ov, prefix="  ")
    elif command == "overlay find-space":
        print(f"Slots for \"{data['text']}\" from {fmt_time(data['start_ms'])} to {fmt_time(data['end_ms'])}:")
        for cand in data["candidates"]:
            box = cand["box"]
            if cand["available"]:
                print(f"  FREE  {cand['slot']:<14} box {box['x']},{box['y']},{box['w']},{box['h']}")
            else:
                first = cand["collisions"][0]
                print(f"  BUSY  {cand['slot']:<14} {first['message']}")
    elif command == "at":
        print(f"{data['display']} ({data['seconds_str']}s, frame {data['frame']})")
        active = data["active"]
        print("  words:    " + (", ".join(f"{w['text']} [{w['start_ms']}-{w['end_ms']}ms]" for w in active["words"]) or "—"))
        print("  captions: " + (", ".join(f"{c['id']} \"{_q(c['text'], 50)}\"" for c in active["captions"]) or "—"))
        print("  overlays: " + (", ".join(f"{o['id']} \"{_q(o['text'], 40)}\" box {o['box']['x']},{o['box']['y']},{o['box']['w']},{o['box']['h']}" for o in active["overlays"]) or "—"))
        print("  scenes:   " + (", ".join(f"{s.get('id')} {s.get('label') or ''}".strip() for s in active["scenes"]) or "—"))
        if data.get("sentence"):
            sen = data["sentence"]
            mark = "now" if sen.get("active") else "nearest"
            print(f"  sentence: [{mark}] {sen['text']} ({sen['start_ms']}-{sen['end_ms']} ms)")
        if data.get("nearest_beat"):
            b = data["nearest_beat"]
            print(f"  beat:     {b['id']} at {b['time_ms']} ms ({b['delta_ms']:+d} ms from now, strength {b['strength']})")
        if data.get("active_transitions"):
            print("  transition: " + ", ".join(f"{t['id']} {t['kind']} {round(t['progress'] * 100)}%" for t in data["active_transitions"]))
        for issue in data.get("visual_issues") or []:
            print(f"  visual:   [{issue['severity']}] {issue['code']}: {_q(issue['message'], 90)}")
        if data.get("point"):
            pt = data["point"]
            hits = ", ".join(f"{h['kind']} {h['id']}" for h in pt["hits"]) or "no managed box"
            print(f"  point {pt['x']:g},{pt['y']:g}: {hits}")
        for ref in data["refs"][:8]:
            print(f"  code:     {ref.get('file')}:{ref.get('line')} {ref.get('selector') or ''} ({ref.get('label') or ref.get('kind')})")
    elif command == "find":
        print(f"Find \"{data['query']}\" ({data['type']})")
        for m in data["phrase_matches"]:
            print(f"  spoken {m['display']}  {_q(m['text'], 80)}")
        for m in data["code_matches"]:
            when = f" @ {fmt_time(m['time_ms'])}" if m.get("time_ms") is not None else ""
            print(f"  code   {m['kind']} {m.get('file')}:{m.get('line')} {m.get('selector') or ''}{when}")
        if data["type"] == "none":
            print("  no matches")
    elif command == "sync check":
        s = data["summary"]
        print(f"Sync: {'PASS' if s['ok'] else 'FAIL'} ({s['errors']} errors, {s['warnings']} warnings, {s['passed']}/{s['total']} checks passed)")
        for chk in data["checks"]:
            mark = "OK  " if chk["ok"] else chk["severity"].upper()[:4]
            print(f"  [{mark}] {chk['code']}: {chk['message']}")
    elif command == "sync at":
        print(f"{data['display']} (frame {data['frame']})")
        print("  words:    " + (", ".join(w["text"] for w in data["active"]["words"]) or "—"))
        for a in data.get("anchors") or []:
            print(f"  anchor:   {a['message']} [{a['code']}]")
    elif command == "check":
        s = data["summary"]
        print(f"Check: {'PASS' if data['ok'] else 'FAIL'} — {s['error']} errors, {s['warning']} warnings, {s['info']} info")
        if data.get("engine_check", {}).get("requested"):
            ec = data["engine_check"]
            print(f"  engine check: {'ran' if ec.get('ran') else 'not run'} ({ec.get('detail') or 'HyperFrames'})")
        if data.get("visual"):
            v = data["visual"]
            vs = v.get("summary") or {}
            mode = f"window @ {v.get('at_ms')} ms" if v.get("mode") == "window" else f"{v.get('cuts', 0)} cut(s)"
            print(f"  visual: {v.get('frames_captured', 0)} stills, {mode} — {vs.get('total', 0)} visual issue(s)")
        if data.get("retention"):
            r = data["retention"]
            rs = r.get("summary") or {}
            print(f"  retention: {'PASS' if r.get('ok') else 'FAIL'} — {rs.get('total', 0)} issue(s)"
                  + (f", {r.get('frames_checked')} stills" if r.get("frames_checked") else ""))
        _print_issue_list(data["issues"])
    elif command == "beats extract":
        print(f"Beats: {data['count']} onsets, {data['speech_segments_count']} speech segments, {data['pauses_count']} pauses" +
              (f", tempo {data['tempo_bpm']} bpm" if data.get("tempo_bpm") else "") + f" ({data['duration_ms'] / 1000:.2f}s audio)")
        print(f"  saved: {data['path']}")
        for b in data["beats"][:8]:
            print(f"  {b['id']}  {fmt_time(b['time_ms'], digits=3)} ({b['time_ms']} ms)  strength {b['strength']}")
        if data["count"] > 8:
            print(f"  … {data['count'] - 8} more (use `cutline beats list --json`)")
    elif command == "beats list":
        print(f"{data['count']} beat(s) shown of {data['total_beats']}" +
              (f", tempo {data['tempo_bpm']} bpm" if data.get("tempo_bpm") else ""))
        for b in data["beats"][:60]:
            print(f"  {b['id']}  {fmt_time(b['time_ms'], digits=3)} ({b['time_ms']} ms)  strength {b['strength']}" + ("" if b.get("in_speech") else "  [gap]"))
        if data["count"] > 60:
            print(f"  … {data['count'] - 60} more")
        for p in data.get("pauses") or []:
            print(f"  pause {fmt_time(p['start_ms'], digits=3)}–{fmt_time(p['end_ms'], digits=3)} ({p['duration_ms']} ms)")
    elif command == "retention init":
        if data.get("active"):
            print(f"Retention skill enabled (revision {data.get('revision')})")
            print(f"  skill: {data.get('skill_dir')}")
            rules = data.get("rules") or {}
            print(f"  micro gap: {rules.get('micro_event_gap_min_ms')}–{rules.get('micro_event_gap_max_ms')} ms | "
                  f"scene hold: {rules.get('scene_hold_min_ms')}–{rules.get('macro_reset_max_ms')} ms | "
                  f"structural min: {rules.get('structural_anchor_ratio_min')}")
        else:
            print(f"Retention skill disabled (revision {data.get('revision')})")
    elif command == "retention check":
        s = data["summary"]
        m = data.get("metrics") or {}
        scope = f"window @ {data.get('at_ms')} ms" if data.get("mode") == "window" else "full piece"
        print(f"Retention: {'PASS' if data['ok'] else 'FAIL'} — {s['error']} errors, {s['warning']} warnings, {s['info']} info "
              f"({scope}, {data.get('frames_checked', 0)} stills)")
        print(f"  events: {m.get('structural_events', 0)}/{m.get('total_events', 0)} structural "
              f"({(m.get('structural_ratio') or 0) * 100:.0f}%), {m.get('scenes', 0)} scene(s), "
              f"palette {((m.get('palette_ratio') or 1) * 100):.0f}%")
        _print_issue_list(data.get("issues") or [])
    elif command == "retention tokens":
        print(f"Skill: {data.get('skill_dir')}")
        print(json.dumps(data.get("rules") or {}, indent=2, ensure_ascii=False))
    elif command == "visual check":
        s = data["summary"]
        scope = f"window @ {data['at_ms']} ms" if data.get("mode") == "window" else f"{len(data.get('cuts') or [])} cut(s)"
        print(f"Visual: {'PASS' if data['ok'] else 'FAIL'} — {data['frames_captured']} stills, {scope}, "
              f"{s['error']} errors, {s['warning']} warnings")
        for cut in data.get("cuts") or []:
            tr = cut.get("transition")
            label = f"{cut.get('outgoing') or '?'} -> {cut.get('incoming') or '?'} @ {fmt_time(cut['at_ms'], digits=3)} ({cut['at_ms']} ms, f{cut.get('frame')})"
            if cut.get("smooth") is False:
                print(f"  [FAIL] {label} jump {cut.get('jump')}" + (f", {tr['kind']} {tr['duration_ms']} ms" if tr else ", no transition"))
            elif cut.get("smooth") is True:
                print(f"  [ok  ] {label} jump {cut.get('jump')}, {tr['kind']} {tr['duration_ms']} ms smooth")
            else:
                print(f"  [ok  ] {label} jump {cut.get('jump')}")
        _print_issue_list(data["issues"])
    elif command == "cut":
        if data.get("dry_run"):
            print(f"Cut plan (dry run): scene {data['scene']} start {fmt_time(data['from_ms'], digits=3)} -> {fmt_time(data['to_ms'], digits=3)} "
                  f"({data['delta_ms']:+d} ms)")
        elif not data.get("changed"):
            print(f"Cut unchanged: scene {data['scene']} already starts at {data['from_ms']} ms")
        else:
            print(f"Moved cut before {data['scene']}: {fmt_time(data['from_ms'], digits=3)} -> {fmt_time(data['to_ms'], digits=3)} "
                  f"({data['delta_ms']:+d} ms, outgoing {data['outgoing']}, revision {data.get('revision')})")
        print(f"  switches updated: {data.get('switches_updated', 0)}, scene animations shifted: {len(data.get('shifted_animations') or [])}")
        for anim in (data.get("shifted_animations") or [])[:12]:
            print(f"    {anim['selector']} .{anim['method']} line {anim['line']}: {anim['old_ms']} -> {anim['new_ms']} ms")
        for name in data.get("moved_transitions") or []:
            print(f"  moved transition: {name}")
        for warning in data.get("warnings") or []:
            print(f"  warning: {warning}")
        if data.get("dry_run"):
            print("  (dry run: no files changed)")
    elif command in ("transition add", "transition update"):
        tr = data["transition"]
        print(f"Transition {tr['id']}: {tr['from_scene']} -> {tr['scene']} {tr['kind']} {tr['duration_ms']} ms @ {fmt_time(tr['at_ms'], digits=3)} "
              f"({tr['at_ms']} ms) — revision {data.get('revision')}")
    elif command == "transition remove":
        print(f"Removed transition {data['removed']}")
    elif command == "transition list":
        print(f"{data['count']} transition(s)")
        for tr in data["transitions"]:
            print(f"  {tr['id']}  {fmt_time(tr['at_ms'], digits=3)}  {tr['kind']} {tr['duration_ms']} ms  {tr['from_scene']} -> {tr['scene']}")
    elif command == "animate":
        anim = data.get("animation")
        if anim:
            print(f"Animated {data['kind']} {data['id']}: {anim['preset']} in {anim['in_ms']} ms, out {anim['out_ms']} ms (revision {data.get('revision')})")
        else:
            print(f"Cleared animation on {data['kind']} {data['id']} (revision {data.get('revision')})")
    elif command == "shift":
        prefix = "Shift plan (dry run)" if data.get("dry_run") else "Shifted"
        print(f"{prefix}: {data['target_kind']} {data['target_id']} by {data['delta_ms']:+d} ms")
        if "from_ms" in data:
            print(f"  {data['from_ms']} -> {data['to_ms']} ms")
        if data.get("dry_run"):
            print("  (dry run: no files changed)")
    elif command == "align":
        res = data["resolved"]
        verb = "Align plan (dry run)" if data.get("dry_run") else ("Aligned" if data.get("changed") else "Already aligned")
        what = res.get("matched_text") or res.get("text") or res.get("beat_id") or res.get("source")
        print(f"{verb}: {data['target_kind']} {data['target_id']} ({data.get('which')}) -> {data['to_ms']} ms "
              f"from {res['source']} \"{what}\"")
        if data.get("delta_ms") is not None:
            print(f"  {data.get('from_ms')} -> {data['to_ms']} ms ({data['delta_ms']:+d} ms)")
        if data.get("target_kind") == "scene" and data.get("shifted_animations") is not None:
            print(f"  switches updated: {data.get('switches_updated', 0)}, scene animations shifted: {len(data.get('shifted_animations') or [])}")
        for warning in data.get("warnings") or []:
            print(f"  warning: {warning}")
        if data.get("dry_run"):
            print("  (dry run: no files changed)")
    elif command == "frame":
        print(f"Wrote still at {fmt_time(data['time_ms'])} to {data['path']}")
    elif command == "apply":
        print(f"Applied managed layer (revision {data.get('revision')}); files: {', '.join(data.get('files') or []) or 'none'}")
    elif command == "notes list":
        print(f"{data['count']} annotation(s) shown, {data['open']} open of {data['total']} total")
        for a in data["annotations"]:
            box = _shape_brief(a["shape"])
            print(f"  {a['id']}  {fmt_time(a['time_ms'])} ({a['time_ms'] / 1000:.1f}s, f{a.get('frame')})  {box}  [{a.get('status', 'open')}]  {_q(a.get('note') or '(no note)', 60)}")
    elif command == "notes show":
        print(json.dumps(data["annotation"], indent=2, ensure_ascii=False))
    elif command in ("notes resolve", "notes reopen"):
        a = data["annotation"]
        print(f"{a['id']} is now {a.get('status')}")
    elif command == "notes delete":
        print(f"Deleted annotation {data['removed']['id']}")
    elif command == "notes export":
        if data["output"]:
            print(f"Wrote {data['count']} annotation(s) to {data['output']}")
        else:
            sys.stdout.write(data["content"])
    elif command == "history":
        revs = data["revisions"]
        if not revs:
            print("No revisions yet.")
        for r in revs:
            print(f"  {r['id']}  {r.get('at')}  [{r.get('status', 'applied')}]  {r.get('action')}  ({', '.join(r.get('files') or [])})")
    elif command == "undo":
        print(f"Undid {data['undone']} ({data.get('action')}); restored: {', '.join(data.get('files') or [])}")
    elif command == "handoff":
        print(f"Handoff: {'READY' if data['ready'] else 'NOT READY'} ({data['gates']['errors']} errors, {data['gates']['warnings']} warnings)")
        if data.get("retention"):
            r = data["retention"]
            if r.get("active"):
                rs = r.get("summary") or {}
                print(f"  retention: {'PASS' if r.get('ok') else 'FAIL'} — {rs.get('total', 0)} issue(s)")
        if not data["ready"]:
            _print_issue_list(data["issues"])
        print(f"  output:  {data['output']}")
        print(f"  command: {data['shell']}")
        print(f"  note:    {data['note']}")
        if data.get("existing_videos"):
            print(f"  existing video files present: {', '.join(data['existing_videos'])}")
    elif command.startswith("gaming"):
        _print_gaming(command, data)
    elif command == "doctor":
        print(f"Cutline {data['version']} doctor: {'OK' if data['ok'] else 'PROBLEMS'}")
        for c in data["checks"]:
            mark = "ok  " if c["ok"] else ("MISS" if c["required"] else "opt ")
            req = "required" if c["required"] else "optional"
            print(f"  [{mark}] {c['name']} ({req}): {c['detail']}")
            if c.get("hint"):
                print(f"         hint: {c['hint']}")
    elif command == "serve":
        if "url" in data:
            print(f"Inspector{' already running' if data.get('already_running') else ' started'}: {data['url']}" + (f" (pid {data.get('pid')})" if data.get("pid") else ""))
        else:
            print(f"Inspector stopped: {data.get('stopped')} {data.get('detail') or ''}".rstrip())
    else:
        print(json.dumps(data, indent=2, ensure_ascii=False))



def _print_gaming(command, data):
    sub = command[len("gaming"):].strip()
    if sub.startswith(("clip add", "clip set", "clip snap", "clip split")):
        clips = data.get("clips") if sub == "clip split" else None
        if clips:
            for c in clips:
                print(f"Clip {c['id']}: src {c['src_in_ms'] / 1000:.2f}-{c['src_out_ms'] / 1000:.2f}s -> {c.get('dur_ms', 0) / 1000:.2f}s (x{c.get('speed', 1):.3f})")
        elif data.get("clip"):
            c = data["clip"]
            dur = c.get("dur_ms") or round((c["src_out_ms"] - c["src_in_ms"]) / max(0.001, c.get("speed", 1)))
            print(f"Clip {c['id']}: src {c['src_in_ms'] / 1000:.2f}-{c['src_out_ms'] / 1000:.2f}s -> {dur / 1000:.2f}s (x{c.get('speed', 1):.3f}), "
                  f"grade {(c.get('grade') or {}).get('preset') if isinstance(c.get('grade'), dict) else 'clean'}, label {c.get('label') or '-'}")
        if data.get("total_ms"):
            print(f"  timeline {data['total_ms'] / 1000:.2f}s, {len(data.get('clips') or [])} clip(s), revision {data.get('revision')}")
        for issue in data.get("issues") or []:
            if issue.get("severity") in ("error", "warning"):
                print(f"  [{issue['severity']}] {issue['code']}: {issue['message']}")
        return
    if sub in ("clip remove", "fx remove", "sfx remove", "text remove"):
        print(f"Removed {data.get('removed')} (timeline {data.get('total_ms', 0) / 1000:.2f}s)")
        return
    if sub == "clip move":
        print(f"Moved {data.get('clip', {}).get('id', '')} to index {data.get('index')}")
        return
    if sub == "look set":
        print(f"Grade applied to {', '.join(data.get('clips') or [])} (timeline {data.get('total_ms', 0) / 1000:.2f}s)")
        return
    if sub.startswith("fx add"):
        fx = data.get("fx") or {}
        print(f"Added {fx.get('type')} {fx.get('id')} at {fx.get('anchor')} (duration {fx.get('duration_ms')})")
        return
    if sub.startswith("sfx add") or sub.startswith("sfx set"):
        sfx = data.get("sfx") or {}
        print(f"SFX {sfx.get('id')} {sfx.get('name')}: file {sfx.get('file')}, offset {sfx.get('offset_ms')} ms, onset {sfx.get('aligned_onset_ms')} ms")
        for s in data.get("sfx") if isinstance(data.get("sfx"), list) else []:
            print(f"  {s['id']} {s.get('name'):<14} target {s['target_ms'] / 1000:.3f}s  start {s['start_ms'] / 1000:.3f}s")
        return
    if sub.startswith("text add"):
        t = data.get("text") or {}
        print(f"Text {t.get('id')} [{t.get('style')}]: {t.get('text')}")
        return
    if sub == "music set":
        m = data.get("music") or {}
        b = data.get("beats") or {}
        print(f"Music: {m.get('file')} gain {m.get('gain')} fade-out {m.get('fade_out_ms')} ms; tempo {b.get('tempo_bpm')} BPM ({b.get('count')} beats)")
        return
    if sub == "music clear":
        print("Music cleared")
        return
    if sub.startswith("music duck"):
        print(f"Music ducks: {len(data.get('ducks') or [])} region(s) (removed={data.get('removed')})")
        return
    if sub == "new" or (sub == "build"):
        print(f"Gaming piece {'built' if data.get('built') else 'updated'}: {data.get('total_ms', 0) / 1000:.2f}s, "
              f"{len(data.get('clips') or [])} clip(s), {len(data.get('fx') or [])} fx, {len(data.get('sfx') or [])} sfx, "
              f"{len(data.get('text') or [])} text")
        if data.get("piece"):
            print(f"  piece: {data['piece']}")
        for c in data.get("clips") or []:
            print(f"  {c['id']:>3}  {c['start_ms'] / 1000:6.2f}-{c['end_ms'] / 1000:6.2f}s  src {c['src_in_ms'] / 1000:.2f}-{c['src_out_ms'] / 1000:.2f}s  "
                  f"x{c.get('speed', 1):g}  {c.get('grade') or 'clean'}  {c.get('label') or ''}")
        if data.get("music"):
            m = data["music"]
            print(f"  music: {m.get('file')} gain {m.get('gain')} ({m.get('duration_ms', 0) / 1000:.1f}s)")
        if data.get("beats"):
            print(f"  beats: {data['beats'].get('tempo_bpm')} BPM, {data['beats'].get('count')} beats")
        for issue in data.get("issues") or []:
            if issue.get("severity") in ("error", "warning"):
                print(f"  [{issue['severity']}] {issue['code']}: {issue['message']}")
        return
    if sub == "plan" or sub == "clip list":
        print(f"{data.get('name') or 'gaming'} — {data.get('total_ms', 0) / 1000:.2f}s  "
              f"{data.get('canvas', {}).get('width')}x{data.get('canvas', {}).get('height')}@{data.get('canvas', {}).get('fps')}")
        for c in data.get("clips") or []:
            fo = c.get("fade_out")
            extra = f" fade→{fo.get('to')}" if fo else ""
            print(f"  {c['id']:>3}  {c['start_ms'] / 1000:6.2f}-{c['end_ms'] / 1000:6.2f}s  src {c['src_in_ms'] / 1000:.2f}-{c['src_out_ms'] / 1000:.2f}s  "
                  f"x{c.get('speed', 1):g}{extra}  {c.get('label') or ''}")
        for f in data.get("fx") or []:
            print(f"  fx {f['id']} {f['type']:<11} {f['start_ms'] / 1000:6.2f}-{f['end_ms'] / 1000:6.2f}s")
        for s in data.get("sfx") or []:
            print(f"  sfx {s['id']} {s.get('name'):<14} target {s['target_ms'] / 1000:6.3f}s  (file starts {s['start_ms'] / 1000:.3f}s)")
        for t in data.get("text") or []:
            print(f"  text {t['id']} [{t.get('style')}] {t['start_ms'] / 1000:6.2f}-{t['end_ms'] / 1000:6.2f}s  {t.get('text')}")
        for issue in data.get("issues") or []:
            print(f"  [{issue['severity']}] {issue['code']}: {issue['message']}")
        return
    if sub == "check":
        s = data["summary"]
        print(f"Gaming check: {'OK' if data['ok'] else 'FAIL'} ({s['error']} errors, {s['warning']} warnings, {s['info']} info)")
        _print_issue_list(data.get("issues") or [])
        return
    if sub == "scan":
        src = data["source"]
        print(f"Source: {src['duration_ms'] / 1000:.2f}s {src['width']}x{src['height']}@{src['fps']:g} audio={'yes' if src['has_audio'] else 'no'}")
        v = data.get("video") or {}
        cuts_txt = ", ".join("%.2fs" % (c["time_ms"] / 1000.0) for c in (v.get("cuts") or [])) or "none"
        print(f"  cuts: {cuts_txt}")
        a = data.get("audio") or {}
        if a:
            onsets_txt = ", ".join("%.2fs" % (o["time_ms"] / 1000.0) for o in (a.get("onsets") or [])[:16])
            print(f"  tempo: {a.get('tempo_bpm')} BPM; onsets: {onsets_txt}")
        if data.get("sheet"):
            print(f"  sheet: {data['sheet']['path']} ({data['sheet']['cols']}x{data['sheet']['rows']}, step {data['sheet']['step_ms']} ms)")
        if data.get("transcript"):
            print(f"  transcript: {data['transcript']['text'][:160]}")
        return
    if sub == "transcribe":
        print(f"Transcribed {data.get('words', 0)} words: {data.get('text', '')[:300]}")
        if data.get("error"):
            print(f"  note: {data['error']}")
        return
    if sub == "find":
        m = data.get("match")
        if m:
            tl = f"timeline {m['timeline_ms'] / 1000:.3f}s ({m['clip_id']})" if m.get("timeline_ms") is not None else "not inside the current cut"
            print(f"\"{m['text']}\" at source {m['src_start']} ({m['src_start_ms']} ms) -> {tl}")
        print(f"  {data['count']} match(es)")
        return
    if sub == "brief":
        print("Ask the creator these questions (in order):")
        for q in data["questions"]:
            print(f"  [{q['id']}] {q['ask']}")
        return
    if sub == "rhythm":
        print(f"Tempo: {data.get('tempo_bpm')} BPM (beat {data.get('beat_ms')} ms), {data.get('beat_count')} beats")
        for c in data.get("cuts") or []:
            print(f"  cut {c['clip']} at {c['cut_ms']} ms: nearest beat {c['beat_ms']} ms ({c['delta_ms']:+d} ms)")
        return
    if sub == "contact-sheet":
        print(f"Contact sheet: {data['path']} ({data['frames']} frames)")
        return
    if sub == "render":
        if not data.get("rendered"):
            print(f"Render blocked: {data.get('gates')}")
            _print_issue_list(data.get("issues") or [])
            return
        print(f"Rendered: {data['output']} ({data['duration_ms'] / 1000:.2f}s, {data['size_bytes'] / 1024 / 1024:.1f} MB)")
        if data.get("audio_after"):
            a = data["audio_after"]
            print(f"  audio: mean {a.get('mean_db')} dB, peak {a.get('max_db')} dB (normalized={data.get('normalized')})")
        return
    if sub == "sfx-pack":
        print(f"Built-in SFX pack ({data.get('dir')}):")
        for s in data.get("sounds") or []:
            print(f"  {s['name']:<14} {s.get('duration_ms', 0):5d} ms  {s.get('mood', '')}")
        return
    print(json.dumps(data, indent=2, ensure_ascii=False))

def _print_overlay(ov, prefix=""):
    box = ov["box"]
    drive = ov.get("drive") or {}
    anchor = ""
    if drive.get("mode") == "word":
        anchor = f" | word \"{drive.get('phrase')}\" +{drive.get('offset_ms', 0)}ms"
    print(f"{prefix}{ov['id']}: {fmt_time(ov['start_ms'])}–{fmt_time(ov['end_ms'])}  [{ov.get('style')}]  "
          f"box {box['x']},{box['y']},{box['w']},{box['h']}{anchor}")
    print(f"  \"{ov.get('text')}\"")


def _shape_brief(shape):
    if shape["kind"] == "rect":
        return f"rect({shape['x']:g},{shape['y']:g},{shape['w']:g},{shape['h']:g})"
    if shape["kind"] == "ellipse":
        return f"ellipse({shape['cx']:g},{shape['cy']:g},{shape['rx']:g},{shape['ry']:g})"
    if shape["kind"] == "arrow":
        return f"arrow({shape['from'][0]:g},{shape['from'][1]:g}->{shape['to'][0]:g},{shape['to'][1]:g})"
    return f"freehand({len(shape.get('points') or [])} pts)"


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def _handle_serve(args):
    from .server import run_server, start_daemon, stop_server
    project = _project(args)
    action = "stop" if (args.stop or args.action == "stop") else "start"
    if action == "stop":
        data = stop_server(project)
        return data, 0, "serve"
    if args.daemon:
        data = start_daemon(project, port=args.port)
        return data, 0, "serve"
    # Foreground server prints its own readiness line and blocks.
    run_server(project, port=args.port, open_browser=not args.no_open, verbose=args.verbose)
    return None, 0, "serve"


def main(argv=None):
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    json_mode = False
    try:
        json_mode, project_arg, rest = _split_globals(raw_argv)
        parser = build_parser()
        args = parser.parse_args(rest)
        args.project = project_arg
        command = args.command
        if command == "serve":
            data, code, label = _handle_serve(args)
            if data is None:
                return code
            if json_mode:
                print(json.dumps({"ok": True, "command": label, "data": data, "warnings": [], "error": None}, indent=2, ensure_ascii=False))
            else:
                print_human(label, data)
            return code
        data, code = args.func(args)
        # Build a stable command label such as "captions build".
        if command == "gaming":
            parts = [p for p in (
                getattr(args, "gaming_cmd", None),
                getattr(args, f"gaming_{getattr(args, 'gaming_cmd', '')}_cmd", None),
                getattr(args, "gaming_duck_cmd", None) if getattr(args, "gaming_cmd", None) == "music" else None,
            ) if p]
            label = "gaming " + " ".join(parts)
        else:
            sub = getattr(args, f"{command}_cmd", None) if command in ("captions", "overlay", "sync", "notes", "transcript", "beats", "visual", "transition", "retention") else None
            label = f"{command} {sub}" if sub else command
        if json_mode:
            payload = {"ok": code == 0, "command": label, "data": data, "warnings": [], "error": None}
            print(json.dumps(payload, indent=2, ensure_ascii=False))
        else:
            print_human(label, data)
        return code
    except CutlineError as exc:
        if json_mode:
            print(json.dumps({"ok": False, "command": None, "data": None, "warnings": [],
                              "error": exc.to_dict()}, indent=2, ensure_ascii=False))
        print(f"cutline: {exc.message}", file=sys.stderr)
        return exc.exit_code
    except BrokenPipeError:
        return 0
    except SystemExit:
        raise
    except Exception as exc:  # unexpected: keep traceback visible
        import traceback
        traceback.print_exc(file=sys.stderr)
        if json_mode:
            print(json.dumps({"ok": False, "command": None, "data": None, "warnings": [],
                              "error": {"code": "internal_error", "message": f"{type(exc).__name__}: {exc}"}},
                             indent=2, ensure_ascii=False))
        else:
            print(f"cutline: internal error: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
