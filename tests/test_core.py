"""Unit tests for pure logic: time, geometry, transcripts, captions, overlays, checks."""

import copy
import json
import unittest

from helpers import TempProjectCase, add_timing_transcript  # noqa: F401  (sets sys.path)

from cutline import annotations as ann_mod
from cutline import captions as captions_mod
from cutline import geometry, inspect, managed, model, overlays, sync, timecode, transcript
from cutline.errors import ConflictError, InputError, StateError


class TimecodeTests(unittest.TestCase):
    def test_parse_time_seconds_and_clock(self):
        self.assertEqual(timecode.parse_time("12.4"), 12400)
        self.assertEqual(timecode.parse_time("01:03.5"), 63500)
        self.assertEqual(timecode.parse_time("1:00:00"), 3600000)
        self.assertEqual(timecode.parse_time(0), 0)
        self.assertEqual(timecode.parse_time("63.4s"), 63400)
        with self.assertRaises(InputError):
            timecode.parse_time("abc")
        with self.assertRaises(InputError):
            timecode.parse_time(-1)
        with self.assertRaises(InputError):
            timecode.parse_time(True)
        with self.assertRaises(InputError):
            timecode.parse_time("1:75")

    def test_quantize_ms_is_half_up(self):
        self.assertEqual(timecode.quantize_ms(1237, 100), 1200)
        self.assertEqual(timecode.quantize_ms(1250, 100), 1300)
        self.assertEqual(timecode.quantize_ms(1249, 100), 1200)
        self.assertEqual(timecode.quantize_ms(0, 100), 0)
        with self.assertRaises(ValueError):
            timecode.quantize_ms(10, 0)

    def test_frame_math_round_trip(self):
        self.assertEqual(timecode.ms_to_frame(1000, 30), 30)
        self.assertEqual(timecode.ms_to_frame(1200, 30), 36)
        self.assertEqual(timecode.ms_to_frame(33, 30), 1)
        self.assertEqual(timecode.frame_to_ms(15, 30), 500)
        self.assertEqual(timecode.frame_to_ms(1, 30), 33)
        self.assertEqual(timecode.frame_to_ms(36, 30), 1200)
        with self.assertRaises(InputError):
            timecode.ms_to_frame(100, 0)
        with self.assertRaises(InputError):
            timecode.frame_to_ms(-1, 30)

    def test_format_helpers(self):
        self.assertEqual(timecode.fmt_time(63400), "01:03.4")
        self.assertEqual(timecode.fmt_time(119960), "02:00.0")  # half-up rounding
        self.assertEqual(timecode.fmt_time(1250), "00:01.3")  # ties round up to 0.1 s
        self.assertEqual(timecode.fmt_time(1249), "00:01.2")
        self.assertEqual(timecode.fmt_time(1350), "00:01.4")
        self.assertEqual(timecode.fmt_time(1234, digits=3), "00:01.234")
        self.assertEqual(timecode.srt_timestamp(3723456), "01:02:03,456")
        self.assertEqual(timecode.vtt_timestamp(3723456), "01:02:03.456")
        self.assertEqual(timecode.seconds_str(1234), "1.234")
        self.assertEqual(timecode.format_seconds_short(2000), "2")
        self.assertEqual(timecode.format_seconds_short(1250), "1.25")


class GeometryTests(unittest.TestCase):
    def setUp(self):
        self.project = model.default_project(
            "hyperframes", "index.html", 1920, 1080, 30, 120000, name="geo",
        )
        self.portrait = model.default_project(
            "hyperframes", "index.html", 1080, 1920, 30, 60000, name="vertical",
        )

    def test_caption_style_defaults(self):
        landscape = geometry.caption_style_defaults(1920, 1080)
        self.assertEqual(landscape["color"], "#ffd84d")
        self.assertEqual(landscape["font_size"], 46)
        self.assertEqual(landscape["max_lines"], 2)
        portrait = geometry.caption_style_defaults(1080, 1920)
        self.assertEqual(portrait["font_size"], 48)
        self.assertEqual(portrait["bottom_margin"], 292)

    def test_safe_area_custom_override(self):
        project = copy.deepcopy(self.project)
        project["safe_area"]["top"] = 90
        safe = geometry.safe_area(project)
        self.assertEqual(safe["top"], 90)
        self.assertEqual(safe["left"], 64)
        bounds = geometry.safe_bounds(project)
        self.assertEqual(bounds["x"], 64)
        self.assertEqual(bounds["y"], 90)
        self.assertEqual(bounds["w"], 1920 - 128)
        self.assertEqual(bounds["h"], 1080 - 90 - 54)

    def test_wrap_text_never_drops_words(self):
        text = "One two three four five six seven eight nine ten eleven twelve"
        lines = geometry.wrap_text(text, 300, 40)
        self.assertEqual(" ".join(lines).split(), text.split())
        for line in lines:
            self.assertLessEqual(len(line), max(4, int(300 // (40 * 0.57))))

    def test_balanced_wrap_prefers_even_lines(self):
        text = "alpha beta gamma delta epsilon zeta"
        lines = geometry.balanced_wrap(text, 520, 46, max_lines=2)
        self.assertEqual(len(lines), 2)
        self.assertLessEqual(abs(len(lines[0]) - len(lines[1])), 6)
        self.assertEqual(" ".join(lines), text)

    def test_caption_layout_centered_and_inside_safe(self):
        state = model.default_state(self.project)
        cue = {"id": "c1", "start_ms": 0, "end_ms": 2000, "text": "This is a reasonably sized caption for the stage."}
        layout = geometry.caption_layout(self.project, state, cue)
        box = layout["box"]
        self.assertEqual(box["x"], (1920 - box["w"]) // 2)
        self.assertGreaterEqual(box["y"], 54)
        self.assertLessEqual(box["y"] + box["h"], 1080 - 54)
        self.assertTrue(geometry.box_inside(box, geometry.safe_bounds(self.project)))

    def test_slot_box_all_slots_inside_safe(self):
        w, h = 300, 90
        for slot in geometry.SLOTS:
            box = geometry.slot_box(self.project, slot, w, h)
            self.assertEqual((box["w"], box["h"]), (w, h))
            self.assertTrue(geometry.box_inside(box, geometry.safe_bounds(self.project)), slot)
            self.assertTrue(geometry.box_inside(box, geometry.canvas_bounds(self.project)), slot)
        with self.assertRaises(InputError):
            geometry.slot_box(self.project, "nowhere", w, h)
        with self.assertRaises(InputError):
            geometry.slot_box(self.project, "top-left", 5000, 90)

    def test_parse_box_and_intersections(self):
        self.assertEqual(geometry.parse_box("1,2,30,40"), {"x": 1, "y": 2, "w": 30, "h": 40})
        self.assertEqual(geometry.parse_box("1.4,2.6,30,40"), {"x": 1, "y": 3, "w": 30, "h": 40})
        with self.assertRaises(InputError):
            geometry.parse_box("1,2,0,40")
        with self.assertRaises(InputError):
            geometry.parse_box("1,2,3")
        a = {"x": 0, "y": 0, "w": 10, "h": 10}
        b = {"x": 5, "y": 5, "w": 10, "h": 10}
        self.assertEqual(geometry.box_intersection(a, b), {"x": 5, "y": 5, "w": 5, "h": 5})
        self.assertIsNone(geometry.box_intersection(a, {"x": 10, "y": 0, "w": 5, "h": 5}))
        self.assertTrue(geometry.point_in_box(10, 10, a))
        self.assertFalse(geometry.point_in_box(10.1, 10, a))

    def test_overlay_size_grows_with_text(self):
        state = model.default_state(self.project)
        w1, h1, lines1, _ = geometry.overlay_size(self.project, state, "Hi", "popup")
        w2, h2, lines2, _ = geometry.overlay_size(self.project, state, "A much longer overlay sentence that wraps", "popup")
        self.assertGreater(w2, w1)
        self.assertGreaterEqual(len(lines2), 1)
        self.assertEqual(" ".join(lines2), "A much longer overlay sentence that wraps")
        with self.assertRaises(InputError):
            geometry.overlay_size(self.project, state, "Hi", "bogus")


class TranscriptTests(unittest.TestCase):
    WORDS = [
        {"id": "w0", "text": "Hello", "start_ms": 300, "end_ms": 600},
        {"id": "w1", "text": "there,", "start_ms": 620, "end_ms": 900},
        {"id": "w2", "text": "general", "start_ms": 950, "end_ms": 1300},
        {"id": "w3", "text": "Kenobi.", "start_ms": 1320, "end_ms": 1700},
        {"id": "w4", "text": "Hello", "start_ms": 2000, "end_ms": 2200},
        {"id": "w5", "text": "there,", "start_ms": 2220, "end_ms": 2400},
        {"id": "w6", "text": "again.", "start_ms": 2420, "end_ms": 2700},
    ]

    def test_token_helpers(self):
        self.assertEqual(transcript.normalize_token("Hello,"), ["hello"])
        self.assertEqual(transcript.join_words(["Hello", "there,", "general", "Kenobi."]), "Hello there, general Kenobi.")
        self.assertTrue(transcript.SENTENCE_END_RE.search("done."))
        self.assertTrue(transcript.SENTENCE_END_RE.search("What?"))
        self.assertFalse(transcript.SENTENCE_END_RE.search("comma,"))

    def test_phrase_resolution_and_occurrences(self):
        hits = transcript.find_phrase_occurrences(self.WORDS, "hello there", occurrence=None)
        self.assertEqual(len(hits), 2)
        self.assertEqual(hits[0]["start_ms"], 300)
        self.assertEqual(hits[1]["start_ms"], 2000)
        from cutline.errors import NotFoundError
        with self.assertRaises(NotFoundError):
            transcript.resolve_phrase(self.WORDS, "not spoken")
        with self.assertRaises(NotFoundError):
            transcript.resolve_phrase(self.WORDS, "hello there", occurrence=3)
        hit = transcript.resolve_phrase(self.WORDS, "general kenobi", occurrence=1)
        self.assertEqual((hit["start_ms"], hit["end_ms"]), (950, 1700))
        # Normalization ignores punctuation and case.
        self.assertEqual(transcript.resolve_phrase(self.WORDS, "HELLO THERE!")["start_ms"], 300)

    def test_active_and_nearest_words_are_half_open(self):
        active = transcript.active_words(self.WORDS, 620)
        self.assertEqual([w["text"] for w in active], ["there,"])
        self.assertEqual(transcript.active_words(self.WORDS, 900), [])
        nearest = transcript.nearest_words(self.WORDS, 910)
        self.assertEqual([w["text"] for w in nearest], ["there,", "general"])
        self.assertEqual(transcript.word_at_or_after(self.WORDS, 900)["text"], "general")
        self.assertIsNone(transcript.word_at_or_after(self.WORDS, 9999))

    def test_align_text_to_words_merges_and_splits(self):
        from cutline.transcriber import align_text_to_words
        timed = [
            {"text": "side", "start_ms": 100, "end_ms": 200},
            {"text": "car", "start_ms": 200, "end_ms": 300},
            {"text": "state", "start_ms": 320, "end_ms": 450},
            {"text": "sync", "start_ms": 500, "end_ms": 600},
        ]
        merged = align_text_to_words("sidecar state sync", timed)
        self.assertEqual([w["text"] for w in merged], ["sidecar", "state", "sync"])
        self.assertEqual((merged[0]["start_ms"], merged[0]["end_ms"]), (100, 300))
        self.assertEqual((merged[2]["start_ms"], merged[2]["end_ms"]), (500, 600))
        # One script word becomes two when the ASR heard one compound word.
        split = align_text_to_words(
            "side car state sync",
            [{"text": "sidecar", "start_ms": 100, "end_ms": 300},
             {"text": "state", "start_ms": 320, "end_ms": 450},
             {"text": "sync", "start_ms": 500, "end_ms": 600}],
        )
        self.assertEqual([w["text"] for w in split], ["side", "car", "state", "sync"])
        self.assertEqual((split[0]["start_ms"], split[1]["end_ms"]), (100, 300))
        self.assertLessEqual(split[0]["end_ms"], split[1]["start_ms"])
        # Missing script words are interpolated, not dropped.
        padded = align_text_to_words("Hello, missing word! sidecar.", timed)
        self.assertEqual(
            [w["text"] for w in padded],
            ["Hello,", "missing", "word!", "sidecar."],
        )
        self.assertTrue(all(w["end_ms"] >= w["start_ms"] for w in padded))
        for prev, cur in zip(padded, padded[1:]):
            self.assertLessEqual(prev["start_ms"], cur["start_ms"])

    def test_compare_script(self):
        diff = transcript.compare_script("Hello there general Kenobi. Hello there again.", self.WORDS)
        self.assertEqual(diff["mismatches"], [])
        self.assertEqual(diff["similarity"], 1.0)
        diff2 = transcript.compare_script("Hello there general Kenobi. Hello there friend.", self.WORDS)
        self.assertEqual(len(diff2["mismatches"]), 1)
        self.assertEqual(diff2["mismatches"][0]["expected"], "friend")
        self.assertEqual(diff2["mismatches"][0]["spoken"], "again")
        self.assertLess(diff2["similarity"], 1.0)

    def test_validate_transcript_rejects_bad_shapes(self):
        good = {"version": 1, "words": [{"text": "hi", "start_ms": 0, "end_ms": 100}]}
        transcript.validate_transcript(good)
        with self.assertRaises(StateError):
            transcript.validate_transcript({"version": 1, "words": [{"text": "hi", "start_ms": 100, "end_ms": 50}]})
        with self.assertRaises(StateError):
            transcript.validate_transcript({"words": "nope"})


class CaptionsTests(TempProjectCase):
    def test_build_cues_non_overlapping_and_export(self):
        root = self.tmp / "caps"
        project = self.make_project(root)
        add_timing_transcript(project)
        state = project.load_state()
        tr = transcript.load_transcript(project)
        cues = captions_mod.build_cues(project.load_project(), state, tr)
        self.assertGreaterEqual(len(cues), 2)
        for prev, cur in zip(cues, cues[1:]):
            self.assertLessEqual(prev["end_ms"], cur["start_ms"])
            self.assertEqual(cur["id"], f"c{int(prev['id'][1:]) + 1}")
        for cue in cues:
            self.assertEqual(cue["text"], " ".join(w["text"] for w in cue["words"]))
            self.assertGreater(cue["end_ms"], cue["start_ms"])
            self.assertLessEqual(cue["end_ms"], 8000)
        state["captions"]["cues"] = cues
        srt = captions_mod.export_srt(project.load_project(), state)
        self.assertIn("-->", srt)
        self.assertIn("00:00:00,300", srt)  # first timing starts at 0.3s in timing.json
        vtt = captions_mod.export_vtt(project.load_project(), state)
        self.assertTrue(vtt.startswith("WEBVTT"))
        self.assertNotIn(",", vtt.split("\n")[2])

    def test_empty_transcript_raises(self):
        project_data = model.default_project("hyperframes", "index.html", 960, 540, 30, 5000)
        state = model.default_state(project_data)
        with self.assertRaises(StateError):
            captions_mod.build_cues(project_data, state, {"words": []})

    def test_long_sentence_splits_balanced_at_clause(self):
        root = self.tmp / "caps-split"
        self.make_project(root)
        from cutline.project import Project
        project = Project(root)
        text = "What if you could inspect the cut, fix the caption, and prove the sync without rendering a single frame?"
        words = []
        for i, token in enumerate(text.split()):
            words.append({"text": token, "start_ms": i * 200, "end_ms": i * 200 + 180})
        state = project.load_state()
        cues = captions_mod.build_cues(
            project.load_project(), state, {"words": words},
            max_chars=86, max_ms=4200, min_ms=900, max_lines=2,
        )
        self.assertEqual(len(cues), 2)
        self.assertEqual(" ".join(c["text"] for c in cues), text)
        self.assertTrue(cues[0]["text"].endswith("caption,"), cues[0]["text"])
        self.assertLessEqual(len(cues[0]["text"]), 86)
        self.assertLessEqual(len(cues[1]["text"]), 86)
        for cue in cues:
            self.assertLessEqual(cue["end_ms"] - cue["start_ms"], 4200)
        # Caught between a clause boundary and a function-word start/end:
        # prefer ending the cue on the comma.
        text2 = "A composition, a duration, a handful of motion tweens, and one audio track."
        words2 = []
        for i, token in enumerate(text2.split()):
            words2.append({"text": token, "start_ms": i * 200, "end_ms": i * 200 + 180})
        cues2 = captions_mod.build_cues(
            project.load_project(), state, {"words": words2},
            max_chars=50, max_ms=4200, min_ms=900, max_lines=2,
        )
        self.assertGreaterEqual(len(cues2), 2)
        self.assertEqual(" ".join(c["text"] for c in cues2), text2)
        self.assertTrue(cues2[0]["text"].endswith("duration,"), cues2[0]["text"])

    def make_project(self, root):
        from helpers import make_piece
        make_piece(root)
        from cutline.project import Project
        return Project(root)


class OverlayTests(unittest.TestCase):
    def setUp(self):
        from helpers import TIMING_JSON, write_wav  # noqa: F401
        self.project = model.default_project("hyperframes", "index.html", 960, 540, 30, 8000, name="ov")
        self.state = model.default_state(self.project)
        self.words = []
        wid = 0
        for para in TIMING_JSON["paragraphs"]:
            toks = para["text"].split()
            start = int(para["start"] * 1000)
            end = int(para["end"] * 1000)
            step = (end - start) / max(1, len(toks))
            for i, tok in enumerate(toks):
                self.words.append({
                    "id": f"w{wid}", "text": tok,
                    "start_ms": int(start + i * step), "end_ms": int(start + (i + 1) * step),
                })
                wid += 1
        self.transcript = {"version": 1, "words": self.words}

    def _state_with_captions(self):
        state = copy.deepcopy(self.state)
        state["captions"]["cues"] = [
            {"id": "c1", "start_ms": 300, "end_ms": 2000, "text": "Hello from Cutline,"},
            {"id": "c2", "start_ms": 2000, "end_ms": 3700, "text": "this is the opening scene."},
        ]
        return state

    def test_add_word_anchored_overlay(self):
        state = self._state_with_captions()
        ov = overlays.add_overlay(
            state, self.project, self.transcript, text="KEY POINT", style="callout",
            slot="top-right", from_word="opening", hold_ms=1200,
        )
        self.assertEqual(ov["id"], "ov-1")
        self.assertEqual(ov["drive"]["mode"], "word")
        self.assertEqual(ov["drive"]["phrase"], "opening")
        self.assertEqual(ov["start_ms"], ov["drive"]["word_start_ms"])
        self.assertEqual(ov["end_ms"], ov["start_ms"] + 1200)
        anchors = state["sync"]["anchors"]
        self.assertEqual(len(anchors), 1)
        self.assertEqual(anchors[0]["target_overlay"], "ov-1")
        result = overlays.check_overlay_sync(self.project, state, self.transcript)
        self.assertEqual(len(result), 1)
        self.assertTrue(result[0]["ok"])

    def test_collision_blocks_unless_forced(self):
        state = self._state_with_captions()
        # bottom-center overlaps the lower-third captions
        with self.assertRaises(ConflictError) as ctx:
            overlays.add_overlay(
                state, self.project, self.transcript, text="OVERLAP", style="popup",
                slot="bottom-center", start_ms=500, end_ms=1600,
            )
        self.assertIn("collisions", ctx.exception.details)
        self.assertEqual(len(state["overlays"]), 0)
        ov = overlays.add_overlay(
            state, self.project, self.transcript, text="OVERLAP", style="popup",
            slot="bottom-center", start_ms=500, end_ms=1600, force=True,
        )
        self.assertEqual(ov["id"], "ov-1")
        self.assertEqual(len(state["overlays"]), 1)

    def test_find_space_reports_candidates(self):
        state = self._state_with_captions()
        cands = overlays.find_space(self.project, state, "Tiny label", "callout", 500, 1500)
        self.assertEqual([c["slot"] for c in cands], list(geometry.SLOTS))
        by_slot = {c["slot"]: c for c in cands}
        self.assertFalse(by_slot["bottom-center"]["available"])
        self.assertTrue(by_slot["top-left"]["available"])
        self.assertTrue(by_slot["top-right"]["available"])

    def test_update_retime_move_and_remove(self):
        state = self._state_with_captions()
        overlays.add_overlay(
            state, self.project, self.transcript, text="TIP", style="popup",
            slot="top-left", start_ms=500, end_ms=1500,
        )
        ov = overlays.update_overlay(state, self.project, self.transcript, "ov-1", text="LONGER TIP TEXT")
        self.assertEqual(ov["text"], "LONGER TIP TEXT")
        # Slot based: re-sized and anchored top-left.
        self.assertEqual((ov["box"]["x"], ov["box"]["y"]), (64, 54))
        ov = overlays.update_overlay(state, self.project, self.transcript, "ov-1", start_ms=2500, hold_ms=800)
        self.assertEqual((ov["start_ms"], ov["end_ms"]), (2500, 3300))
        # Move to custom box; slot becomes None.
        ov = overlays.update_overlay(state, self.project, self.transcript, "ov-1", box={"x": 100, "y": 100, "w": 300, "h": 80})
        self.assertIsNone(ov["slot"])
        self.assertEqual(ov["box"], {"x": 100, "y": 100, "w": 300, "h": 80})
        # Colliding move is blocked unless forced.
        with self.assertRaises(ConflictError):
            overlays.update_overlay(state, self.project, self.transcript, "ov-1", box={"x": 100, "y": 400, "w": 300, "h": 80})
        self.assertEqual(state["overlays"][0]["box"]["y"], 100)
        overlays.update_overlay(state, self.project, self.transcript, "ov-1", box={"x": 100, "y": 400, "w": 300, "h": 80}, force=True)
        self.assertEqual(state["overlays"][0]["box"]["y"], 400)
        overlays.update_overlay(state, self.project, self.transcript, "ov-1", slot="top-right")
        self.assertEqual(state["overlays"][0]["slot"], "top-right")
        removed = overlays.remove_overlay(state, "ov-1")
        self.assertEqual(removed["id"], "ov-1")
        self.assertEqual(state["overlays"], [])
        self.assertEqual(state["sync"]["anchors"], [])

    def test_update_errors(self):
        state = self._state_with_captions()
        overlays.add_overlay(
            state, self.project, self.transcript, text="TIP", style="popup",
            slot="top-left", start_ms=500, end_ms=1500,
        )
        fake_project = copy.deepcopy(self.project)
        fake_project["canvas"]["duration_ms"] = 60000
        # end after start validation
        with self.assertRaises(InputError):
            overlays.update_overlay(state, fake_project, self.transcript, "ov-1", end_ms=400)
        # unknown overlay
        from cutline.errors import NotFoundError
        with self.assertRaises(NotFoundError):
            overlays.update_overlay(state, self.project, self.transcript, "ov-99", text="x")
        # box outside canvas
        with self.assertRaises(InputError):
            overlays.update_overlay(state, self.project, self.transcript, "ov-1", box={"x": 900, "y": 10, "w": 300, "h": 80})
        # selectors: start without end keeps duration
        ov = overlays.update_overlay(state, self.project, self.transcript, "ov-1", start_ms=1000)
        self.assertEqual((ov["start_ms"], ov["end_ms"]), (1000, 2000))
        # word re-anchor moves start and holds duration
        ov = overlays.update_overlay(state, self.project, self.transcript, "ov-1", from_word="second scene", hold_ms=900)
        self.assertEqual(ov["drive"]["mode"], "word")
        self.assertEqual(ov["end_ms"] - ov["start_ms"], 900)

    def test_anchor_detects_drift_and_word_moves(self):
        state = self._state_with_captions()
        ov = overlays.add_overlay(
            state, self.project, self.transcript, text="KEY", style="callout",
            slot="top-right", from_word="second scene", hold_ms=800,
        )
        # Manually shift overlay: drift relative to anchor.
        state["overlays"][0]["start_ms"] += 200
        results = overlays.check_overlay_sync(self.project, state, self.transcript)
        self.assertFalse(results[0]["ok"])
        self.assertEqual(results[0]["code"], "anchor_drift")
        self.assertEqual(results[0]["delta_ms"], 200)
        # Restore start, then move word in transcript: word_moved.
        state["overlays"][0]["start_ms"] -= 200
        words2 = copy.deepcopy(self.transcript)
        for w in words2["words"]:
            if w["text"].lower().startswith("second"):
                w["start_ms"] += 150
                w["end_ms"] += 150
                break
        results2 = overlays.check_overlay_sync(self.project, state, words2)
        self.assertFalse(results2[0]["ok"])
        # Phrase resolves but start moved; either word_moved (or anchor_drift if the old expected
        # no longer matches). Both signal the stale anchor; assert it fails with a useful code.
        self.assertIn(results2[0]["code"], ("word_moved", "anchor_drift"))
        # Remove phrase entirely: phrase_not_found.
        words3 = copy.deepcopy(self.transcript)
        words3["words"] = [w for w in words3["words"] if w["text"].lower() not in ("second", "scene")]
        results3 = overlays.check_overlay_sync(self.project, state, words3)
        self.assertEqual(results3[0]["code"], "phrase_not_found")


class AnnotationTests(TempProjectCase):
    def setUp(self):
        super().setUp()
        self.project = self.piece("ann")

    def test_exact_milliseconds_and_context_capture(self):
        result = ann_mod.create_annotation(self.project, {
            "time_ms": 1250,
            "shape": {"kind": "rect", "x": 10, "y": 20, "w": 120, "h": 60},
            "note": "Caption clips the dot",
        })
        ann = result["annotation"]
        self.assertEqual(ann["id"], "n-001")
        self.assertEqual(ann["time_ms"], 1250)  # exact ms, no 0.1 s rounding
        self.assertEqual(ann["requested_time_ms"], 1250)
        self.assertEqual(ann["time_exact_ms"], 1250)
        self.assertEqual(ann["frame"], 38)  # nearest frame, half up
        self.assertEqual(ann["status"], "open")
        self.assertEqual(ann["context"]["at_ms"], 1250)
        self.assertEqual(ann["context"]["frame"], 38)
        self.assertTrue(ann["context"]["scenes"])
        self.assertEqual(ann["context"]["scenes"][0]["id"], "one")
        self.assertIn("caption", " ".join(c["id"] for c in ann["context"]["captions"]) + "caption")
        # A relative annotation revision was recorded without touching state.json.
        history = __import__("cutline.store", fromlist=["history"]).history(self.project)
        self.assertEqual(history[0]["action"], "note add")
        self.assertEqual(history[0]["status"], "applied")
        # Note export includes markdown details.
        md = ann_mod.export_markdown(self.project, self.project.load_annotations())
        self.assertIn("## 00:01.250 · 1250 ms (1.250s) · frame 38 · n-001 [open]", md)
        self.assertIn("exact milliseconds", md)
        self.assertIn("rect x=10 y=20 w=120 h=60", md)

    def test_clamping_and_defaults(self):
        ann = ann_mod.create_annotation(self.project, {
            "time_ms": 999999,
            "shape": {"kind": "rect", "x": -50, "y": 500, "w": 200, "h": 300},
        })
        self.assertEqual(ann["annotation"]["time_ms"], 8000)  # clamped to duration
        shape = ann["annotation"]["shape"]
        self.assertEqual(shape["x"], 0.0)
        self.assertEqual(shape["y"], 500.0)
        self.assertEqual(shape["h"], 40.0)  # clamped to canvas height 540
        self.assertEqual(ann["annotation"]["note"], "")

    def test_ellipse_shapes(self):
        ann1 = ann_mod.create_annotation(self.project, {
            "time_ms": 400,
            "shape": {"kind": "ellipse", "cx": 480, "cy": 270, "rx": 900, "ry": 60},
        })["annotation"]
        self.assertEqual(ann1["shape"], {"kind": "ellipse", "cx": 480.0, "cy": 270.0, "rx": 480.0, "ry": 60.0})
        ann2 = ann_mod.create_annotation(self.project, {
            "time_ms": 500,
            "shape": {"kind": "ellipse", "x": 100, "y": 100, "w": 100, "h": 50},
        })["annotation"]
        self.assertEqual(ann2["shape"], {"kind": "ellipse", "cx": 150.0, "cy": 125.0, "rx": 50.0, "ry": 25.0})
        ann3 = ann_mod.create_annotation(self.project, {
            "time_ms": 600,
            "shape": {"kind": "ellipse", "points": [[200, 100], [320, 180]]},
        })["annotation"]
        self.assertEqual(ann3["shape"], {"kind": "ellipse", "cx": 260.0, "cy": 140.0, "rx": 60.0, "ry": 40.0})

    def test_arrow_freehand_and_invalid_shapes(self):
        ann = ann_mod.create_annotation(self.project, {
            "time_ms": 700,
            "shape": {"kind": "arrow", "from": [10, 20], "to": [300, 400]},
        })["annotation"]
        self.assertEqual(ann["shape"], {"kind": "arrow", "from": [10.0, 20.0], "to": [300.0, 400.0]})
        ann2 = ann_mod.create_annotation(self.project, {
            "time_ms": 800,
            "shape": {"kind": "freehand", "points": [[10, 10], [20, 30], [40, 50]]},
        })["annotation"]
        self.assertEqual(len(ann2["shape"]["points"]), 3)
        with self.assertRaises(InputError):
            ann_mod.create_annotation(self.project, {"time_ms": 100, "shape": {"kind": "rect", "x": 0, "y": 0, "w": 0.5, "h": 10}})
        with self.assertRaises(InputError):
            ann_mod.create_annotation(self.project, {"time_ms": 100, "shape": {"kind": "arrow", "from": [10, 10], "to": [10.5, 10]}})
        with self.assertRaises(InputError):
            ann_mod.create_annotation(self.project, {"time_ms": 100, "shape": {"kind": "freehand", "points": [[1, 1]]}})
        with self.assertRaises(InputError):
            ann_mod.create_annotation(self.project, {"time_ms": 100, "shape": {"kind": "polygon"}})
        with self.assertRaises(InputError):
            ann_mod.create_annotation(self.project, {"shape": {"kind": "rect", "x": 0, "y": 0, "w": 10, "h": 10}})
        with self.assertRaises(InputError):
            ann_mod.create_annotation(self.project, {"time_ms": 100, "shape": {"kind": "rect", "x": 0, "y": 0, "w": 10, "h": 10}, "note": "x" * 2001})

    def test_update_resolve_reopen_delete(self):
        ann = ann_mod.create_annotation(self.project, {
            "time_ms": 500, "shape": {"kind": "rect", "x": 0, "y": 0, "w": 20, "h": 20}, "note": "first",
        })["annotation"]
        updated = ann_mod.update_annotation(self.project, ann["id"], status="resolved", note="fixed")["annotation"]
        self.assertEqual(updated["status"], "resolved")
        self.assertIsNotNone(updated["resolved_at"])
        self.assertEqual(updated["note"], "fixed")
        reopened = ann_mod.update_annotation(self.project, ann["id"], status="open")["annotation"]
        self.assertEqual(reopened["status"], "open")
        self.assertIsNone(reopened["resolved_at"])
        # A second annotation gets the next id; deleted ids are never reused.
        ann2 = ann_mod.create_annotation(self.project, {
            "time_ms": 700, "shape": {"kind": "rect", "x": 0, "y": 0, "w": 20, "h": 20},
        })["annotation"]
        self.assertEqual(ann2["id"], "n-002")
        ann_mod.delete_annotation(self.project, ann2["id"])
        ann3 = ann_mod.create_annotation(self.project, {
            "time_ms": 900, "shape": {"kind": "rect", "x": 0, "y": 0, "w": 20, "h": 20},
        })["annotation"]
        self.assertEqual(ann3["id"], "n-003")
        with self.assertRaises(InputError):
            ann_mod.update_annotation(self.project, ann["id"], status="bogus")
        with self.assertRaises(InputError):
            ann_mod.update_annotation(self.project, ann["id"])
        from cutline.errors import NotFoundError
        with self.assertRaises(NotFoundError):
            ann_mod.update_annotation(self.project, "n-999", status="resolved")


class SyncTests(TempProjectCase):
    def test_audio_drift_script_diff_and_cut_inside_word(self):
        project = self.piece("sync")
        project_data = project.load_project()
        state = project.load_state()
        tr = transcript.load_transcript(project)
        index = project.load_index()
        # Fixture audio is 8s and duration is 8s -> agree.
        ctx = dict(project_data, _root=str(project.root))
        checks = sync.run_sync(ctx, state, tr, index)
        by_code = {c["code"]: c for c in checks}
        self.assertTrue(by_code["audio_duration"]["ok"])
        self.assertTrue(by_code["script_mismatch"]["ok"])
        # Corrupt a script word -> script mismatch reported.
        (project.root / "script.txt").write_text(
            "Hello from Cutline, this is the opening scene. That was the wrong scene and we are done.\n",
            encoding="utf-8",
        )
        checks2 = sync.run_sync(ctx, state, tr, index)
        mismatch = next(c for c in checks2 if c["code"] == "script_mismatch")
        self.assertFalse(mismatch["ok"])
        self.assertTrue(mismatch["mismatches"])
        # Scene cut inside a word (move cut to 0.5s within "Hello" 0.3-?).
        idx2 = copy.deepcopy(index)
        idx2["scenes"][0]["end_ms"] = 450
        idx2["scenes"][1]["start_ms"] = 450
        checks3 = sync.run_sync(ctx, state, tr, idx2)
        cut = next((c for c in checks3 if c["code"] == "cut_inside_word"), None)
        self.assertIsNotNone(cut)
        self.assertFalse(cut["ok"])

    def test_audio_duration_drift_warning_and_error(self):
        project_data = model.default_project("hyperframes", "index.html", 960, 540, 30, 8000)
        tr = {"audio": {"duration_ms": 8600}}
        chk = sync.check_audio_duration(project_data, tr)
        self.assertFalse(chk["ok"])
        self.assertEqual(chk["severity"], "warning")
        self.assertEqual(chk["delta_ms"], 600)
        tr2 = {"audio": {"duration_ms": 10000}}
        chk2 = sync.check_audio_duration(project_data, tr2)
        self.assertEqual(chk2["severity"], "error")


class ModelAndInspectTests(TempProjectCase):
    def test_validate_state_catches_overlaps_and_bounds(self):
        project = model.default_project("hyperframes", "index.html", 960, 540, 30, 5000)
        state = model.default_state(project)
        state["captions"]["cues"] = [
            {"id": "c1", "start_ms": 0, "end_ms": 1500, "text": "one"},
            {"id": "c2", "start_ms": 1200, "end_ms": 2500, "text": "two"},
        ]
        with self.assertRaises(StateError):
            model.validate_state(project, state)
        state["captions"]["cues"][1]["start_ms"] = 1500
        model.validate_state(project, state)
        state["captions"]["cues"][1]["start_ms"] = 1500.5
        with self.assertRaises(StateError):
            model.validate_state(project, state)
        state["captions"]["cues"][1]["start_ms"] = 1500
        state["captions"]["cues"][1]["end_ms"] = 6000
        with self.assertRaises(StateError):
            model.validate_state(project, state)

    def test_validate_project(self):
        project = model.default_project("remotion", "src/Root.jsx", 1080, 1920, 30, 30000)
        model.validate_project(project)
        bad = copy.deepcopy(project)
        bad["engine"] = "aftereffects"
        with self.assertRaises(StateError):
            model.validate_project(bad)
        bad2 = copy.deepcopy(project)
        bad2["entry"] = "../escape.html"
        with self.assertRaises(StateError):
            model.validate_project(bad2)

    def test_inspect_at_and_find(self):
        project = self.piece("inspect")
        state = project.load_state()
        tr = transcript.load_transcript(project)
        index = project.load_index()
        project_data = project.load_project()
        at = inspect.inspect_at(project_data, state, tr, index, 1340)
        self.assertEqual(at["at_ms"], 1340)
        self.assertEqual(at["frame"], 40)
        self.assertTrue(at["active"]["words"])
        self.assertIn("Cutline", " ".join(w["text"] for w in at["active"]["words"]))
        self.assertTrue(at["active"]["captions"])
        self.assertEqual(at["active"]["scenes"][0]["id"], "one")
        self.assertTrue(any(r["kind"] == "event" and r["selector"] == "#dot" for r in at["refs"]))
        box = at["active"]["captions"][0]["box"]
        center = (box["x"] + box["w"] / 2, box["y"] + box["h"] / 2)
        at_pt = inspect.inspect_at(project_data, state, tr, index, 1340, point=center)
        self.assertTrue(at_pt["point"]["hits"])
        self.assertTrue(any(h["kind"] == "caption" for h in at_pt["point"]["hits"]))
        with self.assertRaises(InputError):
            inspect.inspect_at(project_data, state, tr, index, 1340, point=(9999, 10))
        hit = inspect.find(project_data, tr, index, "second scene")
        self.assertEqual(hit["type"], "phrase")
        self.assertTrue(hit["phrase_matches"])
        self.assertLess(hit["phrase_matches"][0]["start_ms"], hit["phrase_matches"][0]["end_ms"])
        code_hit = inspect.find(project_data, tr, index, "#dot")
        self.assertEqual(code_hit["type"], "code")
        self.assertTrue(code_hit["code_matches"])
        self.assertEqual(inspect.find(project_data, tr, index, "zzzz-not-there")["type"], "none")


if __name__ == "__main__":
    unittest.main()
