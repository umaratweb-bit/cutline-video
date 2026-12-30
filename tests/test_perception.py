"""Tests for perception and millisecond editing: beats, sentences, visual
still-frame checks, HTML/GSAP cut rewrites, transitions, animation, shift,
align, and the new sync checks. Stdlib unittest + numpy only; no browser or
engine calls are needed here."""

import copy
import json
import math
import re
import shutil
import unittest
import wave
from pathlib import Path

import numpy as np

from helpers import (
    TempProjectCase, add_timing_transcript, build_basic_project, make_piece,
    run_cli,
)

from cutline import beats as beats_mod
from cutline import managed, model, operations, store, sync, timeline, transcript, visual
from cutline.errors import ConflictError, InputError, NotFoundError, StateError
from cutline.inspect import inspect_at
from cutline.project import Project, create_project
from cutline.transcript import load_transcript, save_transcript


def editable_piece(case, name="editable"):
    """A test piece whose GSAP timeline has scene switches and scoped tweens."""
    root = make_piece(case.tmp / name, with_sidecar=False)
    html = (root / "index.html").read_text(encoding="utf-8")
    html = html.replace(
        '<section class="scene" data-scene="one"',
        '<section class="scene" id="one" data-scene="one"',
        1,
    )
    html = html.replace(
        '<section class="scene" data-scene="two"',
        '<section class="scene" id="two" data-scene="two"',
        1,
    )
    old = 'tl.fromTo("#dot", { x: 0 }, { x: 520, duration: 8, ease: "none" }, 0);'
    new = (
        'const S2 = 4;\n'
        'tl.set("#one", { autoAlpha: 1 }, 0);\n'
        'tl.set("#one", { autoAlpha: 0 }, S2);\n'
        'tl.set("#two", { autoAlpha: 1 }, S2);\n'
        'tl.fromTo("#two h1", { y: 20, opacity: 0 }, { y: 0, opacity: 1, duration: 0.5, ease: "none" }, S2 + 0.1);\n'
        'tl.fromTo("#dot", { x: 0 }, { x: 520, duration: 8, ease: "none" }, 0);'
    )
    assert old in html
    (root / "index.html").write_text(html.replace(old, new, 1), encoding="utf-8")
    create_project(root, audio="assets/vo.wav", script="script.txt")
    project = Project(root)
    add_timing_transcript(project)
    operations.cmd_captions_build(project)
    return project


def frames_for(items):
    """items: [(time_ms, rgb_array)] -> frames list accepted by analyze_cut_window."""
    return [
        {"time_ms": int(t), "rgb": rgb, "stats": visual.frame_stats(rgb)}
        for t, rgb in items
    ]


def content(seed=1, level=235, box_level=20, h=18, w=32):
    arr = np.full((h, w, 3), float(level), dtype=np.float32)
    arr[h // 4:3 * h // 4, w // 4:3 * w // 4, :] = float(box_level)
    # Add a second block whose position changes with seed so frames differ.
    x0 = 1 + (seed * 3) % max(1, w - 6)
    arr[h // 2:h - 2, x0:x0 + 4, :] = float(box_level // 2)
    return arr


def blank(level=250.0, tone=(250.0, 250.0, 250.0), h=18, w=32):
    arr = np.empty((h, w, 3), dtype=np.float32)
    arr[:, :, 0], arr[:, :, 1], arr[:, :, 2] = tone
    return arr


def blend(a, b, p):
    return a * (1.0 - p) + b * p


class BeatTests(TempProjectCase):
    def test_analyze_samples_finds_bursts_segments_and_pauses(self):
        rate = 16000
        seconds = 4.0
        samples = np.zeros(int(rate * seconds), dtype=np.float32)
        rng = np.random.default_rng(7)
        for start, end in ((0.5, 1.0), (1.5, 2.0), (2.5, 3.0)):
            a, b = int(start * rate), int(end * rate)
            t = np.arange(b - a) / rate
            burst = 0.4 * np.sin(2 * np.pi * 220 * t) + 0.2 * rng.standard_normal(b - a)
            samples[a:b] = burst.astype(np.float32)
        data = beats_mod.analyze_samples(samples, rate, duration_ms=4000)
        self.assertEqual(data["duration_ms"], 4000)
        self.assertGreaterEqual(len(data["beats"]), 3)
        self.assertLessEqual(len(data["beats"]), 40)
        for beat in data["beats"]:
            self.assertIsInstance(beat["time_ms"], int)
            self.assertTrue(0 <= beat["strength"] <= 1.0)
            self.assertTrue(beat["id"].startswith("b"))
        first_hits = [b for b in data["beats"] if 420 <= b["time_ms"] <= 700]
        self.assertTrue(first_hits, f"expected a beat near the first burst, got {[b['time_ms'] for b in data['beats'][:10]]}")
        self.assertGreaterEqual(len(data["speech_segments"]), 3)
        self.assertTrue(any(p["start_ms"] <= 1350 and p["end_ms"] >= 1450 for p in data["pauses"]))
        # resolve_beat supports 1-based numbers and ids.
        self.assertEqual(beats_mod.resolve_beat(data, 1)["id"], data["beats"][0]["id"])
        self.assertEqual(beats_mod.resolve_beat(data, data["beats"][0]["id"])["time_ms"], data["beats"][0]["time_ms"])
        with self.assertRaises(InputError):
            beats_mod.resolve_beat(data, 9999)

    def test_extract_beats_cli_and_file(self):
        project = self.piece("beats", with_transcript=False, with_captions=False)
        # Replace the silent WAV with a signal that has clear pulses.
        rate = 16000
        seconds = 8.0
        samples = np.zeros(int(rate * seconds), dtype=np.float32)
        rng = np.random.default_rng(3)
        for start in (0.5, 1.5, 2.5, 4.5, 6.5):
            a = int(start * rate)
            n = int(0.15 * rate)
            t = np.arange(n) / rate
            samples[a:a + n] = (0.8 * np.sin(2 * np.pi * 180 * t) + 0.2 * rng.standard_normal(n)).astype(np.float32)
        path = project.root / "assets" / "vo.wav"
        with wave.open(str(path), "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(rate)
            wf.writeframes((np.clip(samples, -1, 1) * 32767).astype("<i2").tobytes())
        result = operations.cmd_beats_extract(project)
        self.assertGreaterEqual(result["count"], 4)
        self.assertTrue((project.meta / "beats.json").is_file())
        listed = operations.cmd_beats_list(project, from_ms=1000, to_ms=3000)
        self.assertTrue(all(1000 <= b["time_ms"] < 3000 for b in listed["beats"]))
        loaded = beats_mod.load_beats(project)
        self.assertEqual(loaded["count"] if "count" in loaded else len(loaded["beats"]), len(loaded["beats"]))
        # CLI surface.
        code, payload, _, _ = run_cli("beats", "list", "-p", str(project.root), "--json")
        self.assertEqual(code, 0)
        self.assertEqual(payload["data"]["total_beats"], result["count"])

    def test_sentences_from_words_and_sentence_at(self):
        words = [
            {"id": "w1", "text": "Hello", "start_ms": 100, "end_ms": 300},
            {"id": "w2", "text": "world.", "start_ms": 320, "end_ms": 600},
            {"id": "w3", "text": "Again", "start_ms": 900, "end_ms": 1200},
            {"id": "w4", "text": "here?", "start_ms": 1210, "end_ms": 1500},
        ]
        sentences = transcript.sentences_from_words(words)
        self.assertEqual(len(sentences), 2)
        self.assertEqual(sentences[0]["text"], "Hello world.")
        self.assertEqual((sentences[0]["start_ms"], sentences[0]["end_ms"]), (100, 600))
        self.assertEqual(sentences[1]["text"], "Again here?")
        self.assertEqual(sentences[1]["index"], 2)
        self.assertTrue(transcript.sentence_at(words, 400)["active"])
        near = transcript.sentence_at(words, 750)
        self.assertEqual(near["index"], 1)
        self.assertFalse(near["active"])


class VisualUnitTests(unittest.TestCase):
    def test_frame_stats_classifies_blank_and_content(self):
        black = visual.frame_stats(blank(tone=(0, 0, 0)))
        self.assertTrue(black["flat"])
        self.assertEqual(black["tone"], "black")
        self.assertTrue(black["blank"])
        self.assertFalse(black["has_content"])
        gray = visual.frame_stats(blank(tone=(128, 128, 128)))
        self.assertEqual(gray["tone"], "gray")
        self.assertTrue(gray["flat"])
        white = visual.frame_stats(blank(tone=(250, 250, 250)))
        self.assertEqual(white["tone"], "white")
        self.assertTrue(white["flat"])
        busy = visual.frame_stats(content(1))
        self.assertFalse(busy["flat"])
        self.assertFalse(busy["blank"])
        self.assertTrue(busy["has_content"])

    def test_flash_frame_is_detected(self):
        a, b = content(1), content(2, level=20, box_level=220)
        frames = frames_for([(967, a), (1000, blank()), (1033, b)])
        issues, info = visual.analyze_cut_window(frames, 1000, fps=30, outgoing="s1", incoming="s2")
        codes = [i["code"] for i in issues]
        self.assertIn("flash_frame", codes)
        flash = next(i for i in issues if i["code"] == "flash_frame")
        self.assertEqual(flash["time_ms"], 1000)
        self.assertEqual(flash["severity"], "error")
        self.assertIn("white", flash["message"])
        self.assertEqual(info["flash_frames"], [1000])
        self.assertFalse(info["smooth"])

    def test_multiple_blank_frames_report_blank_frames(self):
        a, b = content(1), content(2, level=20, box_level=220)
        frames = frames_for([(967, a), (1000, blank()), (1033, blank()), (1067, b)])
        issues, _ = visual.analyze_cut_window(frames, 1000, fps=30, outgoing="s1", incoming="s2")
        codes = [i["code"] for i in issues]
        self.assertIn("blank_frames", codes)
        issue = next(i for i in issues if i["code"] == "blank_frames")
        self.assertEqual(issue["time_ms"], 1000)
        self.assertEqual(issue["end_ms"], 1066)  # 1033 + rounded 30 fps frame (33 ms)

    def test_abrupt_cut_is_detected_without_transition(self):
        a, b = content(1), content(2, level=20, box_level=220)
        frames = frames_for([(933, a), (967, a), (1000, b), (1033, b)])
        issues, info = visual.analyze_cut_window(frames, 1000, fps=30, outgoing="s1", incoming="s2")
        codes = [i["code"] for i in issues]
        self.assertIn("abrupt_transition", codes)
        issue = next(i for i in issues if i["code"] == "abrupt_transition")
        self.assertEqual(issue["time_ms"], 1000)
        self.assertGreater(issue["metrics"]["jump"], 20)
        self.assertFalse(info["smooth"])

    def test_declared_fade_smooth_vs_missing_runtime_break(self):
        a, b = content(1), content(2, level=20, box_level=220)
        tr = {"id": "tr-1", "kind": "fade", "at_ms": 1000, "duration_ms": 200}
        times = [967, 1000, 1050, 1100, 1150, 1200]
        ps = {967: 0.0, 1000: 0.0, 1050: 0.25, 1100: 0.5, 1150: 0.75, 1200: 1.0}
        smooth_frames = frames_for([(t, blend(a, b, ps[t]) if t > 967 else a) for t in times])
        issues, info = visual.analyze_cut_window(
            smooth_frames, 1000, fps=30, outgoing="s1", incoming="s2", transition=tr,
        )
        self.assertEqual(issues, [])
        self.assertTrue(info["smooth"])
        # Runtime missing: the incoming scene appears at the cut with no blend.
        broken_frames = frames_for([(t, a if t < 1000 else b) for t in times])
        issues2, info2 = visual.analyze_cut_window(
            broken_frames, 1000, fps=30, outgoing="s1", incoming="s2", transition=tr,
        )
        codes = [i["code"] for i in issues2]
        self.assertIn("transition_broken", codes)
        self.assertFalse(info2["smooth"])
        broken = next(i for i in issues2 if i["code"] == "transition_broken")
        self.assertEqual(broken["time_ms"], 1000)

    def test_dip_transition_allows_blank_midpoint(self):
        a, b = content(1), content(2, level=20, box_level=220)
        dark = blank(tone=(14, 14, 14))
        tr = {"id": "tr-1", "kind": "dip", "at_ms": 1000, "duration_ms": 400}
        frames = frames_for([
            (967, a), (1000, a), (1050, blend(a, dark, 0.5)), (1100, dark),
            (1150, blend(dark, b, 0.5)), (1200, blend(dark, b, 0.8)), (1400, b),
        ])
        issues, info = visual.analyze_cut_window(
            frames, 1000, fps=30, outgoing="s1", incoming="s2", transition=tr,
        )
        self.assertNotIn("blank_frames", [i["code"] for i in issues])
        self.assertTrue(info["smooth"])

    def test_layout_detects_overlap_and_clipping_but_not_nested_or_tiny(self):
        canvas = {"width": 1920, "height": 1080}
        elements = [
            {"kind": "text", "selector": "#title", "label": "Hello World", "box": [0.10, 0.20, 0.36, 0.30]},
            {"kind": "text", "selector": "#badge", "label": "NEW", "box": [0.25, 0.22, 0.45, 0.28]},
            {"kind": "text", "selector": "#title > em", "label": "World", "box": [0.20, 0.20, 0.32, 0.30]},
            {"kind": "text", "selector": "#clipped", "label": "Edge", "box": [0.95, 0.10, 1.05, 0.20]},
            {"kind": "block", "selector": "#panel", "label": "", "box": [0.0, 0.0, 1.0, 1.0]},
            {"kind": "text", "selector": "#num", "label": "1.2k", "box": [0.40, 0.60, 0.50, 0.70]},
            {"kind": "text", "selector": "#lbl", "label": "yours", "box": [0.492, 0.695, 0.52, 0.712]},
        ]
        issues = visual.analyze_layout(elements, canvas, 5000)
        codes = sorted(i["code"] for i in issues)
        self.assertEqual(codes, ["element_clipped", "text_overlap"])
        overlap = next(i for i in issues if i["code"] == "text_overlap")
        self.assertEqual(overlap["items"], ["#title", "#badge"])
        self.assertIn("box", overlap)
        self.assertEqual(overlap["time_ms"], 5000)
        clip = next(i for i in issues if i["code"] == "element_clipped")
        self.assertEqual(clip["items"], ["#clipped"])

    def test_sample_size_handles_landscape_and_portrait(self):
        self.assertEqual(visual.sample_size(1920, 1080), (160, 90))
        self.assertEqual(visual.sample_size(1080, 1920), (90, 160))


class TimelineEditTests(TempProjectCase):
    def test_plan_cut_rewrites_switches_scoped_tweens_and_tags(self):
        project = editable_piece(self)
        html_path = project.root / "index.html"
        before = html_path.read_text(encoding="utf-8")
        plan = operations.cmd_cut(project, "two", 4200, dry_run=True)
        self.assertTrue(plan["dry_run"])
        self.assertEqual(html_path.read_text(encoding="utf-8"), before)
        self.assertEqual(plan["from_ms"], 4000)
        self.assertEqual(plan["to_ms"], 4200)
        self.assertEqual(plan["delta_ms"], 200)
        self.assertEqual(plan["switches_updated"], 2)
        self.assertTrue(plan["warnings"] == [], plan["warnings"])
        shifted = {(a["selector"], a["method"]): a for a in plan["shifted_animations"]}
        self.assertIn(("#two h1", "fromTo"), shifted)
        self.assertEqual(shifted[("#two h1", "fromTo")]["old_ms"], 4100)
        self.assertEqual(shifted[("#two h1", "fromTo")]["new_ms"], 4300)
        self.assertNotIn(("#dot", "fromTo"), shifted)

    def test_move_cut_commits_code_and_state_and_undo_restores(self):
        project = editable_piece(self)
        html_path = project.root / "index.html"
        operations.cmd_transition_add(project, "two", kind="fade", duration_ms=500)
        html_before = html_path.read_bytes()
        state_before = project.load_state()
        result = operations.cmd_cut(project, "two", 4200)
        self.assertTrue(result["changed"])
        self.assertEqual(result["revision"], "r0003")
        self.assertEqual(result["moved_transitions"], ["tr-1"])
        html = html_path.read_text(encoding="utf-8")
        self.assertIn('data-scene="two" data-start="4.2" data-end="8"', html)
        self.assertIn('data-scene="one" data-start="0" data-end="4.2"', html)
        self.assertIn('tl.set("#one", { autoAlpha: 0 }, 4.2);', html)
        self.assertIn('tl.set("#two", { autoAlpha: 1 }, 4.2);', html)
        self.assertIn('tl.fromTo("#two h1", { y: 20, opacity: 0 }, { y: 0, opacity: 1, duration: 0.5, ease: "none" }, (S2 + 0.1) + (+0.200));', html)
        self.assertIn('tl.fromTo("#dot", { x: 0 }, { x: 520, duration: 8, ease: "none" }, 0);', html)
        state = project.load_state()
        self.assertEqual(state["transitions"][0]["at_ms"], 4200)
        self.assertEqual(state["revision"], state_before["revision"] + 1)
        index = project.load_index()
        two = next(s for s in index["scenes"] if s["id"] == "two")
        self.assertEqual(two["start_ms"], 4200)
        # Undo restores HTML bytes and state (transition back at 4000).
        store.undo(project)
        self.assertEqual(html_path.read_bytes(), html_before)
        self.assertEqual(project.load_state()["transitions"][0]["at_ms"], 4000)

    def test_move_cut_validation_errors(self):
        project = editable_piece(self)
        with self.assertRaises(InputError):
            operations.cmd_cut(project, "one", 1000)  # first scene start is fixed
        with self.assertRaises(NotFoundError):
            operations.cmd_cut(project, "nope", 2000)
        with self.assertRaises(InputError):
            operations.cmd_cut(project, "two", 7900)  # leaves scene two < 300 ms
        with self.assertRaises(InputError):
            operations.cmd_cut(project, "two", -10)
        with self.assertRaises(InputError):
            operations.cmd_cut(project, "one", 100)  # leaves scene one < 300 ms
        # No partial writes after a rejected command.
        self.assertEqual(project.load_state()["transitions"], [])

    def test_scan_html_calls_parses_nested_objects_and_expressions(self):
        html = """<script>
        const A = 1.5;
        const tl = gsap.timeline();
        tl.set("#s1", { autoAlpha: 0 }, A);
        tl.fromTo("#s2 .x", { y: 10 }, { y: 0, ease: "expo.out" }, A + 0.25);
        </script>"""
        calls = timeline.scan_html_calls(html)
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0]["selector"], "#s1")
        self.assertEqual(calls[0]["opacity"], 0.0)
        self.assertEqual(calls[0]["time_ms"], 1500)
        self.assertEqual(calls[1]["selector"], "#s2 .x")
        self.assertEqual(calls[1]["method"], "fromTo")
        self.assertEqual(calls[1]["time_ms"], 1750)
        self.assertIsNotNone(calls[1]["pos_span"])

    def test_incoming_data_duration_is_preserved_when_cut_moves(self):
        project = editable_piece(self)
        html_path = project.root / "index.html"
        html = html_path.read_text(encoding="utf-8").replace(
            'data-scene="two" data-start="4" data-end="8"',
            'data-scene="two" data-start="4" data-duration="4"',
        )
        html_path.write_text(html, encoding="utf-8")
        plan = timeline.plan_cut(project, "two", 4200)
        new_html = plan["files"]["index.html"].decode("utf-8")
        # End stays at 8 s, so the explicit duration shrinks from 4 s to 3.8 s.
        self.assertIn('data-scene="two" data-start="4.2" data-duration="3.8" data-label="Closing">', new_html)
        self.assertIn('data-scene="one" data-start="0" data-end="4.2"', new_html)
        self.assertNotIn('>>', new_html)


class TransitionAndAnimationTests(TempProjectCase):
    def test_transition_lifecycle_validation_and_runtime(self):
        project = editable_piece(self)
        result = operations.cmd_transition_add(project, "two", kind="fade", duration_ms=500)
        tr = result["transition"]
        self.assertEqual((tr["id"], tr["scene"], tr["from_scene"], tr["kind"], tr["at_ms"], tr["duration_ms"]),
                         ("tr-1", "two", "one", "fade", 4000, 500))
        html = (project.root / "index.html").read_text(encoding="utf-8")
        self.assertIn('"transitions":[{"id":"tr-1"', html)
        self.assertIn("applyTransitions", html)
        self.assertEqual(operations.cmd_transition_list(project)["count"], 1)
        # Duplicate at the same cut is a conflict.
        with self.assertRaises(ConflictError):
            operations.cmd_transition_add(project, "two", kind="dip", duration_ms=300)
        with self.assertRaises(InputError):
            operations.cmd_transition_add(project, "one", kind="fade", duration_ms=300)
        with self.assertRaises(InputError):
            operations.cmd_transition_add(project, "two", kind="warp", duration_ms=300)
        with self.assertRaises(InputError):
            operations.cmd_transition_update(project, "tr-1", duration_ms=9000)
        with self.assertRaises(InputError):
            operations.cmd_transition_update(project, "tr-1", kind="nope")
        with self.assertRaises(NotFoundError):
            operations.cmd_transition_update(project, "tr-99", duration_ms=400)
        updated = operations.cmd_transition_update(project, "tr-1", kind="slide", duration_ms=350)
        self.assertEqual((updated["transition"]["kind"], updated["transition"]["duration_ms"]), ("slide", 350))
        removed = operations.cmd_transition_remove(project, "tr-1")
        self.assertEqual(removed["removed"], "tr-1")
        self.assertEqual(project.load_state()["transitions"], [])
        self.assertNotIn('"transitions":[{"id":"tr-1"', (project.root / "index.html").read_text(encoding="utf-8"))

    def test_two_transitions_cannot_overlap(self):
        project = editable_piece(self)
        operations.cmd_transition_add(project, "two", kind="fade", duration_ms=500)
        project_state = copy.deepcopy(project.load_state())
        project_state["transitions"].append({
            "id": "tr-2", "scene": "two", "from_scene": "one", "kind": "fade", "at_ms": 4200, "duration_ms": 500,
        })
        project_data = project.load_project()
        with self.assertRaises(StateError):
            model.validate_state(project_data, project_state)
        # Update that would overlap a second transition at 4200 must fail.
        operations.cmd_transition_add  # keep import used
        def add_second(state):
            state["transitions"].append({
                "id": "tr-2", "scene": "two", "from_scene": "one", "kind": "fade", "at_ms": 5000, "duration_ms": 100,
            })
            return state
        # 5000 + 100 fits, and 4000 + 500 ends before 5000: valid.
        store.commit(project, "add tr-2", state_mutator=add_second)
        with self.assertRaises(ConflictError):
            operations.cmd_transition_update(project, "tr-1", duration_ms=1200)
        with self.assertRaises(ConflictError):
            operations.cmd_transition_update(project, "tr-2", at_ms=4200)

    def test_animate_set_clear_and_errors(self):
        project = editable_piece(self)
        state = project.load_state()
        cue = state["captions"]["cues"][0]
        dur = cue["end_ms"] - cue["start_ms"]
        in_ms, out_ms = 150, 100
        self.assertLessEqual(in_ms + out_ms, dur, "fixture cue too short for animation test")
        result = operations.cmd_animate(project, f"caption:{cue['id']}", preset="fade-up", in_ms=in_ms, out_ms=out_ms)
        self.assertEqual(result["animation"], {"preset": "fade-up", "in_ms": in_ms, "out_ms": out_ms})
        html = (project.root / "index.html").read_text(encoding="utf-8")
        self.assertIn('"preset":"fade-up"', html)
        self.assertIn("function applyItem", html)
        # Overlay animation + clear via preset none.
        ops = operations.cmd_overlay_add(project, text="Beta", start_ms=1000, end_ms=3000, slot="bottom-left", force=True)
        ov = ops["overlay"]
        operations.cmd_animate(project, f"overlay:{ov['id']}", preset="pop", in_ms=200, out_ms=150)
        self.assertEqual(project.load_state()["overlays"][-1]["animation"]["preset"], "pop")
        with self.assertRaises(InputError):
            operations.cmd_animate(project, f"overlay:{ov['id']}", preset="fade", in_ms=3000, out_ms=200)
        cleared = operations.cmd_animate(project, f"overlay:{ov['id']}", clear=True)
        self.assertIsNone(cleared["animation"])
        self.assertNotIn("animation", project.load_state()["overlays"][-1])
        with self.assertRaises(NotFoundError):
            operations.cmd_animate(project, "overlay:nope", preset="fade")


class ShiftAlignTests(TempProjectCase):
    def _overlay(self, project, *, start=1000, end=3000, word=False, text="Alpha"):
        if word:
            return operations.cmd_overlay_add(
                project, text=text, from_word="Hello", occurrence=1, offset_ms=0, hold_ms=2000, slot="top-left",
            )["overlay"]
        return operations.cmd_overlay_add(project, text=text, start_ms=start, end_ms=end, slot="top-left")["overlay"]

    def test_shift_overlay_word_driven_keeps_anchor_consistent(self):
        project = editable_piece(self)
        ov = self._overlay(project, word=True)
        self.assertEqual(ov["drive"]["mode"], "word")
        anchor = project.load_state()["sync"]["anchors"][0]
        self.assertEqual(ov["start_ms"], anchor["expected_ms"])
        dry = operations.cmd_shift(project, f"overlay:{ov['id']}", 120, dry_run=True)
        self.assertTrue(dry["dry_run"])
        self.assertEqual(project.load_state()["overlays"][-1]["start_ms"], ov["start_ms"])
        moved = operations.cmd_shift(project, f"overlay:{ov['id']}", 120)
        self.assertEqual(moved["from_ms"], ov["start_ms"])
        self.assertEqual(moved["to_ms"], ov["start_ms"] + 120)
        updated = project.load_state()["overlays"][-1]
        self.assertEqual(updated["start_ms"], ov["start_ms"] + 120)
        self.assertEqual(updated["end_ms"], ov["end_ms"] + 120)
        self.assertEqual(updated["drive"]["offset_ms"], 120)
        checks = [c for c in sync.check_overlay_sync(project.load_project(), project.load_state(), load_transcript(project)) if c["code"].startswith("anchor")]
        self.assertEqual(checks[0]["code"], "anchor_ok")
        with self.assertRaises(InputError):
            operations.cmd_shift(project, f"overlay:{ov['id']}", -999999)

    def test_drift_injection_is_reported_by_sync_and_check(self):
        project = editable_piece(self)
        ov = self._overlay(project, word=True)
        state = project.load_state()
        # Simulate a manual/state-only drift: move the overlay without updating its anchor.
        state["overlays"][-1]["start_ms"] += 350
        state["overlays"][-1]["end_ms"] += 350
        (project.meta / "state.json").write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")
        checks = sync.run_sync(project.load_project(), state, load_transcript(project), project.load_index())
        drift = [c for c in checks if c["code"] == "anchor_drift"]
        self.assertEqual(len(drift), 1)
        self.assertEqual(drift[0]["delta_ms"], 350)
        report = operations.cmd_check(project, save=False)
        self.assertIn("anchor_drift", [i["code"] for i in report["issues"]])

    def test_shift_caption_bounds_and_overlap(self):
        project = editable_piece(self)
        state = project.load_state()

        def set_two_cues(s):
            s["captions"]["cues"] = [
                {"id": "c1", "start_ms": 500, "end_ms": 2500, "text": "First cue"},
                {"id": "c2", "start_ms": 3000, "end_ms": 5000, "text": "Second cue"},
            ]
            return s

        store.commit(project, "test cues", state_mutator=set_two_cues)
        moved = operations.cmd_shift(project, "caption:c1", 100, dry_run=True)
        self.assertEqual((moved["item"]["start_ms"], moved["item"]["end_ms"]), (600, 2600))
        with self.assertRaises(ConflictError):
            operations.cmd_shift(project, "caption:c1", 600)
        with self.assertRaises(InputError):
            operations.cmd_shift(project, "caption:c1", -600)
        real = operations.cmd_shift(project, "caption:c1", -100)
        self.assertEqual((real["item"]["start_ms"], real["item"]["end_ms"]), (400, 2400))
        self.assertEqual(project.load_state()["captions"]["cues"][0]["start_ms"], 400)
        with self.assertRaises(NotFoundError):
            operations.cmd_shift(project, "caption:nope", 100)

    def test_shift_scene_and_transition(self):
        project = editable_piece(self)
        operations.cmd_transition_add(project, "two", kind="fade", duration_ms=500)
        plan = operations.cmd_shift(project, "scene:two", -200, dry_run=True)
        self.assertEqual((plan["from_ms"], plan["to_ms"]), (4000, 3800))
        self.assertEqual(project.load_state()["transitions"][0]["at_ms"], 4000)
        real = operations.cmd_shift(project, "scene:two", -200)
        self.assertEqual(real["from_ms"], 4000)
        self.assertEqual(real["to_ms"], 3800)
        self.assertEqual(project.load_state()["transitions"][0]["at_ms"], 3800)
        shifted_tr = operations.cmd_shift(project, "transition:tr-1", 150)
        self.assertEqual(shifted_tr["transition"]["at_ms"], 3950)
        self.assertEqual(project.load_state()["transitions"][0]["at_ms"], 3950)
        with self.assertRaises(InputError):
            operations.cmd_shift(project, "transition:tr-1", -5000)
        with self.assertRaises(NotFoundError):
            operations.cmd_shift(project, "bogus-id", 10)

    def test_align_overlay_caption_transition_to_word_beat_and_sentence(self):
        project = editable_piece(self)
        words = load_transcript(project)["words"]
        hello = transcript.resolve_phrase(words, "Hello")
        # --- overlay aligned to word start
        ov = self._overlay(project, start=100, end=1200)
        dry = operations.cmd_align(project, f"overlay:{ov['id']}", to_word="Hello", which="start", dry_run=True)
        self.assertTrue(dry["changed"])
        self.assertEqual(dry["to_ms"], hello["start_ms"])
        self.assertEqual(project.load_state()["overlays"][-1]["start_ms"], 100)
        aligned = operations.cmd_align(project, f"overlay:{ov['id']}", to_word="Hello", which="start")
        self.assertEqual(aligned["item"]["start_ms"], hello["start_ms"])
        self.assertEqual(aligned["item"]["end_ms"], hello["start_ms"] + 1100)
        self.assertEqual(aligned["item"]["drive"]["mode"], "word")
        self.assertEqual(aligned["item"]["drive"]["offset_ms"], 0)
        anchors = sync.check_overlay_sync(project.load_project(), project.load_state(), load_transcript(project))
        self.assertTrue(all(a["ok"] for a in anchors), anchors)
        # --- overlay aligned to word end (a later word keeps start >= 0)
        opening = transcript.resolve_phrase(words, "opening")
        self.assertGreaterEqual(opening["end_ms"], 1100)
        aligned_end = operations.cmd_align(project, f"overlay:{ov['id']}", to_word="opening", which="end")
        self.assertEqual(aligned_end["item"]["end_ms"], opening["end_ms"])
        self.assertEqual(aligned_end["item"]["start_ms"], opening["end_ms"] - 1100)
        # --- caption aligned to word start (preserves duration)
        def one_cue(s):
            s["captions"]["cues"] = [{"id": "c1", "start_ms": 0, "end_ms": 1500, "text": "Hello"}]
            return s
        store.commit(project, "single cue", state_mutator=one_cue)
        cap = operations.cmd_align(project, "caption:c1", to_word="Hello", which="start")
        self.assertEqual(cap["item"]["start_ms"], hello["start_ms"])
        self.assertEqual(cap["item"]["end_ms"], hello["start_ms"] + 1500)
        with self.assertRaises(InputError):
            operations.cmd_align(project, "caption:c1", to_word="Hello", which="end")  # would start negative
        # --- beats: write a synthetic beat map and align overlay + transition
        beats_mod.save_beats(project, {
            "version": 1, "beats": [
                {"id": "b0001", "time_ms": 2500, "strength": 0.9, "in_speech": True},
                {"id": "b0002", "time_ms": 5200, "strength": 0.7, "in_speech": True},
            ], "speech_segments": [], "pauses": [],
        })
        by_beat = operations.cmd_align(project, f"overlay:{ov['id']}", to_beat=2)
        self.assertEqual(by_beat["item"]["start_ms"], 5200)
        self.assertEqual(by_beat["resolved"]["beat_id"], "b0002")
        # Move overlay near beat 1 then snap to nearest beat.
        operations.cmd_shift(project, f"overlay:{ov['id']}", -2700)  # 5200 -> 2500 is exact; nudge instead
        operations.cmd_shift(project, f"overlay:{ov['id']}", 240)     # 2740
        nearest = operations.cmd_align(project, f"overlay:{ov['id']}", to_nearest_beat=True)
        self.assertEqual(nearest["item"]["start_ms"], 2500)
        self.assertEqual(nearest["resolved"]["beat_id"], "b0001")
        # --- sentence alignment (caption c1: sentence 1 starts at first word)
        sentences = transcript.sentences_from_words(words)
        self.assertGreaterEqual(len(sentences), 2)
        sent = operations.cmd_align(project, "caption:c1", to_sentence=2, which="start", force=True)
        self.assertEqual(sent["item"]["start_ms"], sentences[1]["start_ms"])
        # --- transition aligned to nearest word
        operations.cmd_transition_add(project, "two", kind="fade", duration_ms=500)
        near = operations.cmd_align(project, "scene:two", to_nearest_word=True, dry_run=True)
        self.assertTrue(near["changed"])
        self.assertIn("shifted_animations", near)
        tr = operations.cmd_align(project, "transition:tr-1", to_beat=1)
        self.assertEqual(tr["transition"]["at_ms"], 2500)
        self.assertEqual(project.load_state()["transitions"][0]["at_ms"], 2500)
        # --- errors
        with self.assertRaises(InputError):
            operations.cmd_align(project, "caption:c1")
        with self.assertRaises(NotFoundError):
            operations.cmd_align(project, "caption:c1", to_word="not in transcript at all")
        with self.assertRaises(InputError):
            operations.cmd_align(project, "caption:c1", to_sentence=99)
        with self.assertRaises(InputError):
            operations.cmd_align(project, f"overlay:{ov['id']}", to_beat=99)
        with self.assertRaises(NotFoundError):
            operations.cmd_align(project, "caption:nope", to_word="Hello")

    def test_align_scene_to_word_commits_cut(self):
        project = editable_piece(self)
        words = load_transcript(project)["words"]
        hit = transcript.resolve_phrase(words, "That")
        dry = operations.cmd_align(project, "scene:two", to_word="That", dry_run=True)
        self.assertEqual(dry["to_ms"], hit["start_ms"])
        self.assertEqual(project.load_index()["scenes"][1]["start_ms"], 4000)
        result = operations.cmd_align(project, "scene:two", to_word="That")
        self.assertEqual(result["to_ms"], hit["start_ms"])
        self.assertEqual(project.load_index()["scenes"][1]["start_ms"], hit["start_ms"])
        self.assertGreater(result["switches_updated"], 0)


class SyncCheckTests(TempProjectCase):
    def test_cut_sentence_and_word_checks(self):
        words = [
            {"id": "w1", "text": "Hello", "start_ms": 300, "end_ms": 700},
            {"id": "w2", "text": "there.", "start_ms": 1100, "end_ms": 1600},
            {"id": "w3", "text": "Next", "start_ms": 2500, "end_ms": 2900},
            {"id": "w4", "text": "sentence.", "start_ms": 3000, "end_ms": 3600},
        ]
        tr = {"words": words}
        index = {"scenes": [
            {"id": "s1", "start_ms": 0, "end_ms": 850},
            {"id": "s2", "start_ms": 850, "end_ms": 2000},
            {"id": "s3", "start_ms": 2000, "end_ms": 4000},
        ]}
        state = {"transitions": []}
        checks = {c["code"]: c for c in sync.check_scene_cuts(index, tr)}
        # Cut at 2000 sits in a gap inside sentence 1 (300-1600)? No: after sentence end, before sentence 2 start -> aligned.
        self.assertNotIn("cut_inside_word", checks)
        # Move cut 2 into the gap between words of sentence 1 (700-1100).
        index2 = {"scenes": [
            {"id": "s1", "start_ms": 0, "end_ms": 850},
            {"id": "s2", "start_ms": 850, "end_ms": 2000},
            {"id": "s3", "start_ms": 2000, "end_ms": 4000},
        ]}
        index2["scenes"][1]["start_ms"] = 850
        self.assertTrue(850 in range(100, 2000))  # sanity
        # Use a boundary at 900 (between 700 and 1100, inside sentence 300-1600).
        index3 = {"scenes": [{"id": "s1", "start_ms": 0, "end_ms": 900}, {"id": "s2", "start_ms": 900, "end_ms": 4000}], "transitions": []}
        checks3 = [c for c in sync.check_cut_sentence({}, state, tr, index3) if c["code"] == "cut_off_sentence"]
        self.assertEqual(len(checks3), 1)
        self.assertEqual(checks3[0]["time_ms"], 900)
        self.assertEqual(checks3[0]["scene"], "s2")
        self.assertEqual(checks3[0]["severity"], "warning")
        # Cut inside word "Hello" (400 ms between edges) -> only cut_inside_word, not cut_off_sentence.
        index4 = {"scenes": [{"id": "s1", "start_ms": 0, "end_ms": 450}, {"id": "s2", "start_ms": 450, "end_ms": 4000}], "transitions": []}
        self.assertEqual(sync.check_cut_sentence({}, state, tr, index4), [])
        inside = [c for c in sync.check_scene_cuts(index4, tr) if c["code"] == "cut_inside_word"]
        self.assertEqual(len(inside), 1)
        self.assertEqual(inside[0]["word"]["text"], "Hello")

    def test_cut_beat_check_and_pauses(self):
        beats_data = {
            "beats": [
                {"id": "b0001", "time_ms": 1000, "strength": 1.0, "in_speech": True},
                {"id": "b0002", "time_ms": 3000, "strength": 0.8, "in_speech": True},
            ],
            "pauses": [{"start_ms": 1800, "end_ms": 2300, "duration_ms": 500}],
        }
        index = {"scenes": [
            {"id": "s1", "start_ms": 0, "end_ms": 1400},
            {"id": "s2", "start_ms": 1400, "end_ms": 2000},
            {"id": "s3", "start_ms": 2000, "end_ms": 4000},
        ]}
        checks = [c for c in sync.check_cut_beats({}, {"transitions": []}, {}, index, beats_data) if not c["ok"]]
        # Cut at 1400: 400 ms from beat b0001, outside pause -> warning. Cut at 2000: inside pause -> clean.
        self.assertEqual(len(checks), 1)
        self.assertEqual(checks[0]["code"], "cut_off_beat")
        self.assertEqual(checks[0]["time_ms"], 1400)
        self.assertEqual(checks[0]["delta_ms"], -400)
        self.assertEqual(checks[0]["beat_id"], "b0001")
        # No beats file -> no checks.
        self.assertEqual(sync.check_cut_beats({}, {"transitions": []}, {}, index, {}), [])

    def test_caption_sync_checks(self):
        words = [
            {"id": "w1", "text": "Hello", "start_ms": 600, "end_ms": 900},
            {"id": "w2", "text": "world.", "start_ms": 950, "end_ms": 1400},
        ]
        state = {"captions": {"cues": [
            {"id": "c1", "start_ms": 0, "end_ms": 1500, "text": "Hello world."},
            {"id": "c2", "start_ms": 3000, "end_ms": 4000, "text": "Silence"},
            {"id": "c3", "start_ms": 560, "end_ms": 1500, "text": "Hello world."},
        ]}}
        checks = sync.check_caption_sync({}, state, {"words": words})
        by_id = {c.get("caption_id"): c for c in checks}
        self.assertEqual(by_id["c1"]["code"], "caption_drift")
        self.assertEqual(by_id["c1"]["delta_ms"], 600)
        self.assertEqual(by_id["c2"]["code"], "caption_off_speech")
        self.assertNotIn("c3", by_id)

    def test_audio_offset_and_duration(self):
        index = {"audio": {"src": "assets/vo.wav", "data_start_ms": 250}}
        res = sync.check_audio_start({}, index, {})
        self.assertFalse(res["ok"])
        self.assertEqual(res["code"], "audio_offset")
        self.assertEqual(res["time_ms"], 250)
        self.assertIsNone(sync.check_audio_start({}, {"audio": {"data_start_ms": 0}}, {}))
        project_data = {"canvas": {"width": 960, "height": 540, "fps": 30, "duration_ms": 8000}}
        ok = sync.check_audio_duration(project_data, {"audio": {"duration_ms": 8050}})
        self.assertTrue(ok["ok"])
        bad = sync.check_audio_duration(project_data, {"audio": {"duration_ms": 9500}})
        self.assertFalse(bad["ok"])
        self.assertEqual(bad["delta_ms"], 1500)


class InspectPerceptionTests(TempProjectCase):
    def test_inspect_includes_sentence_beat_transition_and_visual_hits(self):
        project = editable_piece(self)
        operations.cmd_transition_add(project, "two", kind="fade", duration_ms=500)
        state = project.load_state()
        data = project.load_project()
        words = load_transcript(project)["words"]
        beats_data = {
            "beats": [{"id": "b0001", "time_ms": 4050, "strength": 0.9, "in_speech": True}],
            "speech_segments": [], "pauses": [],
        }
        visual_report = {
            "issues": [
                {"id": "flash_frame:s2@4210", "code": "flash_frame", "severity": "error", "time_ms": 4210, "end_ms": 4243, "message": "flash"},
                {"id": "text_overlap:x@5000", "code": "text_overlap", "severity": "error", "time_ms": 5000, "message": "overlap"},
            ]
        }
        info = inspect_at(data, state, load_transcript(project), project.load_index(refresh=True), 4220, beats=beats_data, visual=visual_report)
        self.assertIsNotNone(info["sentence"])
        self.assertTrue(info["sentence"]["active"])
        self.assertIn("second", info["sentence"]["text"])
        self.assertEqual(info["nearest_beat"]["id"], "b0001")
        self.assertEqual(info["nearest_beat"]["delta_ms"], -170)
        self.assertEqual(len(info["active_transitions"]), 1)
        self.assertEqual(info["active_transitions"][0]["id"], "tr-1")
        self.assertAlmostEqual(info["active_transitions"][0]["progress"], (4220 - 4000) / 500.0, places=3)
        self.assertEqual([v["code"] for v in info["visual_issues"]], ["flash_frame"])
        # Outside transition + no overlapping visual issue.
        info2 = inspect_at(data, state, load_transcript(project), project.load_index(), 6000, beats=beats_data, visual=visual_report)
        self.assertEqual(info2["active_transitions"], [])
        self.assertEqual(info2["visual_issues"], [])

    def test_at_cli_shows_perception_lines(self):
        project = editable_piece(self)
        code, payload, _, _ = run_cli("at", "4.2", "-p", str(project.root))
        self.assertEqual(code, 0)
        code, payload, stdout, _ = run_cli("at", "4.2", "-p", str(project.root))
        self.assertIn("sentence:", stdout)


class CliErgonomicsTests(TempProjectCase):
    def test_cli_transition_cut_shift_align_dry_runs_and_json(self):
        project = editable_piece(self)
        code, payload, _, stderr = run_cli("transition", "add", "two", "--kind", "fade", "--duration-ms", "500", "-p", str(project.root), "--json")
        self.assertEqual(code, 0, stderr)
        self.assertEqual(payload["data"]["transition"]["duration_ms"], 500)
        self.assertTrue(payload["ok"])
        code, payload, _, _ = run_cli("transition", "list", "-p", str(project.root), "--json")
        self.assertEqual(payload["data"]["count"], 1)
        code, payload, _, stderr = run_cli("cut", "two", "--to-ms", "4200", "--dry-run", "-p", str(project.root), "--json")
        self.assertEqual(code, 0, stderr)
        self.assertTrue(payload["data"]["dry_run"])
        self.assertEqual(payload["data"]["switches_updated"], 2)
        self.assertEqual(project.load_index()["scenes"][1]["start_ms"], 4000)
        code, payload, _, stderr = run_cli("align", "scene:two", "--to-nearest-word", "--dry-run", "-p", str(project.root), "--json")
        self.assertEqual(code, 0, stderr)
        self.assertTrue(payload["data"]["dry_run"])
        code, payload, _, stderr = run_cli("shift", "transition:tr-1", "--by-ms", "-50", "--dry-run", "-p", str(project.root), "--json")
        self.assertEqual(code, 0, stderr)
        self.assertEqual(payload["data"]["to_ms"], 3950)
        # Validation errors return exit code 2 and a structured error.
        code, payload, _, stderr = run_cli("cut", "one", "--to-ms", "1000", "-p", str(project.root), "--json")
        self.assertEqual(code, 2)
        self.assertFalse(payload["ok"])
        self.assertIsNotNone(payload["error"])
        code, payload, _, stderr = run_cli("align", "scene:two", "--to-word", "Hello", "--dry-run", "-p", str(project.root), "--json")
        self.assertEqual(code, 0, stderr)
        self.assertTrue(payload["ok"])


if __name__ == "__main__":
    unittest.main()
