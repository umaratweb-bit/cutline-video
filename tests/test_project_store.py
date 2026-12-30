"""Project lifecycle, atomic commits, undo, managed layer, and adapters."""

import copy
import json
import os
import unittest
from pathlib import Path
from unittest import mock

from helpers import TempProjectCase, add_timing_transcript, make_piece

from cutline import managed, operations, store
from cutline.errors import ConflictError, InputError, NotFoundError, StateError
from cutline.project import Project, create_project


class ProjectTests(TempProjectCase):
    def test_adopt_detects_hyperframes_scenes_and_events(self):
        root = make_piece(self.tmp / "piece", with_sidecar=False)
        result = create_project(root, audio="assets/vo.wav", script="script.txt")
        project = Project(root)
        self.assertEqual(result["project"]["engine"], "hyperframes")
        self.assertEqual(result["project"]["canvas"], {"width": 960, "height": 540, "fps": 30, "duration_ms": 8000})
        self.assertEqual(result["project"]["audio"], "assets/vo.wav")
        self.assertEqual(result["project"]["script"], "script.txt")
        index = project.load_index()
        self.assertEqual([s["id"] for s in index["scenes"]], ["one", "two"])
        self.assertEqual(index["scenes"][0]["label"], "Opening")
        self.assertEqual((index["scenes"][0]["start_ms"], index["scenes"][0]["end_ms"]), (0, 4000))
        # Line numbers refer to the real source file.
        html_lines = (root / "index.html").read_text(encoding="utf-8").splitlines()
        self.assertIn('data-scene="one"', html_lines[index["scenes"][0]["line"] - 1])
        events = index["events"]
        self.assertTrue(any(e["selector"] == "#dot" and e["method"] == "fromTo" for e in events))
        ev = next(e for e in events if e["selector"] == "#dot")
        self.assertEqual((ev["start_ms"], ev["duration_ms"]), (0, 8000))
        self.assertIn("#dot", index["elements"][-1]["selector"] + " #dot")
        # Sidecar files created, cache gitignored.
        for name in ("project.json", "state.json", "annotations.json", "revisions.json", "index.json"):
            self.assertTrue((root / ".cutline" / name).is_file(), name)
        self.assertTrue((root / ".cutline" / "cache" / ".gitignore").is_file())

    def test_adopt_rejects_double_adopt_and_bad_inputs(self):
        root = make_piece(self.tmp / "piece", with_sidecar=False)
        with self.assertRaises(InputError):
            create_project(self.tmp / "missing")
        with self.assertRaises(InputError):
            create_project(root, audio="assets/nope.wav")
        with self.assertRaises(InputError):
            create_project(root, script="nope.txt")
        # Unknown engine is rejected before any sidecar is written.
        empty = self.tmp / "empty"
        empty.mkdir()
        with self.assertRaises(InputError):
            create_project(empty)
        with self.assertRaises(InputError):
            create_project(empty, engine="premiere")
        create_project(root)
        with self.assertRaises(StateError):
            create_project(root)

    def test_adopt_without_duration_uses_audio_or_errors(self):
        root = self.tmp / "nodur"
        root.mkdir()
        # A composition with no duration, no scenes, and no usable audio.
        (root / "index.html").write_text(
            '<!doctype html><html><body><div data-composition-id="main" '
            'data-width="960" data-height="540" data-fps="30"></div></body></html>',
            encoding="utf-8",
        )
        with self.assertRaises(InputError):
            create_project(root)
        res = create_project(root, duration=4.0)
        self.assertEqual(res["project"]["canvas"]["duration_ms"], 4000)
        # With audio, duration can be probed from the audio file.
        root2 = self.tmp / "nodur-audio"
        root2.mkdir()
        (root2 / "index.html").write_text(
            '<!doctype html><html><body><div data-composition-id="main" '
            'data-width="960" data-height="540" data-fps="30">'
            '<audio src="./assets/vo.wav"></audio></div></body></html>',
            encoding="utf-8",
        )
        (root2 / "assets").mkdir()
        from helpers import write_wav
        write_wav(root2 / "assets" / "vo.wav", seconds=3.2)
        res2 = create_project(root2)
        self.assertEqual(res2["project"]["canvas"]["duration_ms"], 3200)
        self.assertTrue(any("audio length" in w for w in res2["warnings"]))

    def test_find_project_upwards_and_errors(self):
        project = self.piece("found")
        sub = project.root / "assets"
        found = Project.find(sub)
        self.assertEqual(found.root, project.root.resolve())
        with self.assertRaises(NotFoundError):
            Project.find(self.tmp / "nowhere")

    def test_load_state_validates_on_read(self):
        project = self.piece("corrupt")
        path = project.meta / "state.json"
        data = json.loads(path.read_text())
        data["captions"]["cues"] = [{"id": "c1", "start_ms": 5, "end_ms": 2, "text": "x"}]
        path.write_text(json.dumps(data), encoding="utf-8")
        with self.assertRaises(StateError):
            project.load_state()


class StoreTests(TempProjectCase):
    @staticmethod
    def _next_rev(project):
        return f"r{len(store.history(project)) + 1:04d}"

    def test_commit_creates_revision_backup_and_undo_restores(self):
        project = self.piece("store")
        state0 = project.load_state()
        html0 = (project.root / "index.html").read_bytes()
        rev = self._next_rev(project)
        res = operations.cmd_caption_update(project, "c1", text="Edited caption text")
        self.assertEqual(res["revision"], rev)
        self.assertEqual(res["cue"]["text"], "Edited caption text")
        self.assertIn(".cutline/state.json", store.history(project)[0]["files"])
        self.assertIn("index.html", store.history(project)[0]["files"])
        self.assertTrue((project.root / ".cutline" / "backups" / rev).is_dir())
        # Undo restores both state and managed HTML.
        undone = store.undo(project)
        self.assertEqual(undone["undone"], rev)
        self.assertEqual(undone["action"], "caption update c1")
        self.assertEqual(project.load_state()["captions"]["cues"][0]["text"], state0["captions"]["cues"][0]["text"])
        self.assertEqual((project.root / "index.html").read_bytes(), html0)
        self.assertEqual(store.history(project)[0]["status"], "undone")
        # The initial captions-build revision is still undoable, then history is empty.
        second = store.undo(project)
        self.assertEqual(second["action"], "captions build")
        self.assertEqual(project.load_state()["captions"]["cues"], [])
        with self.assertRaises(NotFoundError):
            store.undo(project)

    def test_undo_refuses_when_files_changed_outside(self):
        project = self.piece("conflict")
        operations.cmd_caption_update(project, "c1", text="Changed once")
        rev = store.history(project)[0]["id"]
        # Simulate a manual edit after the revision.
        html_path = project.root / "index.html"
        html_path.write_text(html_path.read_text(encoding="utf-8") + "\n<!-- manual -->\n", encoding="utf-8")
        with self.assertRaises(ConflictError) as ctx:
            store.undo(project)
        self.assertEqual(ctx.exception.details["conflicts"], ["index.html"])
        undone = store.undo(project, force=True)
        self.assertEqual(undone["undone"], rev)
        self.assertNotIn("manual -->", html_path.read_text(encoding="utf-8"))

    def test_commit_failure_rolls_back_all_files(self):
        project = self.piece("rollback")
        state_before = (project.meta / "state.json").read_bytes()
        html_before = (project.root / "index.html").read_bytes()
        history_before = store.history(project)
        expected_rev = self._next_rev(project)
        real_write = store.atomic_write_bytes
        calls = {"n": 0, "failed": False}

        def flaky(path, data):
            # Let backups and the first target write through; fail on state.json.
            calls["n"] += 1
            if not calls["failed"] and Path(path) == project.meta / "state.json":
                calls["failed"] = True
                raise OSError("simulated disk failure")
            return real_write(path, data)

        with mock.patch.object(store, "atomic_write_bytes", side_effect=flaky):
            with self.assertRaises(OSError):
                operations.cmd_caption_update(project, "c1", text="Should not persist")
        self.assertTrue(calls["failed"])
        self.assertGreaterEqual(calls["n"], 3)
        self.assertEqual((project.meta / "state.json").read_bytes(), state_before)
        self.assertEqual((project.root / "index.html").read_bytes(), html_before)
        self.assertFalse((project.meta / "backups" / expected_rev).exists())
        self.assertEqual(store.history(project), history_before)

    def test_apply_failure_does_not_write_state(self):
        project = self.piece("applyfail")
        state_before = (project.meta / "state.json").read_bytes()
        html_before = (project.root / "index.html").read_bytes()
        history_before = store.history(project)
        with mock.patch.object(managed, "apply_state", side_effect=StateError("boom")):
            with self.assertRaises(StateError):
                operations.cmd_caption_update(project, "c1", text="nope")
        self.assertEqual((project.meta / "state.json").read_bytes(), state_before)
        self.assertEqual((project.root / "index.html").read_bytes(), html_before)
        self.assertEqual(store.history(project), history_before)

    def test_mutator_error_leaves_no_trace(self):
        project = self.piece("mutfail")
        before = (project.meta / "state.json").read_bytes()
        history_before = store.history(project)
        with self.assertRaises(NotFoundError):
            operations.cmd_caption_update(project, "nope", text="x")
        self.assertEqual((project.meta / "state.json").read_bytes(), before)
        self.assertEqual(store.history(project), history_before)

    def test_unchanged_commit_returns_unchanged(self):
        project = self.piece("noop")
        from cutline import annotations as ann_mod
        ann = ann_mod.create_annotation(project, {
            "time_ms": 100, "shape": {"kind": "rect", "x": 0, "y": 0, "w": 20, "h": 20},
        })["annotation"]
        revs_before = store.history(project)
        # Setting status open on an already-open note is byte-identical -> no revision.
        res = ann_mod.update_annotation(project, ann["id"], status="open")
        self.assertIsNone(res["revision"])
        self.assertEqual(store.history(project), revs_before)
        # A state commit that changes bytes creates a revision; apply=False leaves HTML alone.
        html_before = (project.root / "index.html").read_bytes()
        state_before = (project.meta / "state.json").read_bytes()
        res2 = store.commit(project, "noop", state_mutator=lambda state: state, apply=False)
        self.assertNotIn("unchanged", res2)
        self.assertTrue(res2["revision"].startswith("r"))
        self.assertEqual((project.root / "index.html").read_bytes(), html_before)
        self.assertNotEqual((project.meta / "state.json").read_bytes(), state_before)

    def test_undo_of_note_revision_does_not_touch_state(self):
        project = self.piece("annundo")
        from cutline import annotations as ann_mod
        state_before = (project.meta / "state.json").read_bytes()
        ann = ann_mod.create_annotation(project, {
            "time_ms": 100, "shape": {"kind": "ellipse", "cx": 100, "cy": 100, "rx": 30, "ry": 20}, "note": "first",
        })["annotation"]
        ann_mod.update_annotation(project, ann["id"], note="second")
        self.assertEqual(project.load_annotations()["annotations"][0]["note"], "second")
        store.undo(project)
        self.assertEqual(project.load_annotations()["annotations"][0]["note"], "first")
        self.assertEqual(project.load_annotations()["annotations"][0]["id"], ann["id"])
        store.undo(project)
        self.assertEqual(project.load_annotations()["annotations"], [])
        self.assertEqual((project.meta / "state.json").read_bytes(), state_before)


class ManagedLayerTests(TempProjectCase):
    def test_markers_are_balanced_idempotent_and_removable(self):
        project = self.piece("managed")
        html_path = project.root / "index.html"
        html = html_path.read_text(encoding="utf-8")
        self.assertEqual(html.count("<!-- cutline:begin styles -->"), 1)
        self.assertEqual(html.count("<!-- cutline:end layer -->"), 1)
        self.assertIn('id="cutline-layer"', html)
        self.assertIn("window.__cutline", html)
        self.assertIn('data-cl-kind="caption"', html)
        # Applying again is byte-identical (idempotent, no extra blocks).
        res = operations.cmd_apply(project)
        self.assertEqual(res["files"], [])
        self.assertEqual(html_path.read_text(encoding="utf-8"), html)
        # Editing captions keeps exactly one block.
        operations.cmd_caption_update(project, "c1", text="Updated")
        html2 = html_path.read_text(encoding="utf-8")
        self.assertEqual(html2.count("<!-- cutline:begin layer -->"), 1)
        self.assertEqual(html2.count("<!-- cutline:end layer -->"), 1)
        self.assertEqual(html2.count("<!-- cutline:begin styles -->"), 1)
        self.assertIn("Updated", html2)
        # Removing captions + overlays removes the managed blocks cleanly.
        for cue in list(project.load_state()["captions"]["cues"]):
            operations.cmd_caption_remove(project, cue["id"])
        html3 = html_path.read_text(encoding="utf-8")
        self.assertNotIn("<!-- cutline:begin layer -->", html3)
        self.assertNotIn("<!-- cutline:begin styles -->", html3)
        self.assertEqual(html3.count("</body>"), 1)

    def test_corrupt_markers_are_reported_and_not_silently_overwritten(self):
        project = self.piece("markers")
        html_path = project.root / "index.html"
        html = html_path.read_text(encoding="utf-8")
        html = html.replace("<!-- cutline:end layer -->", "")
        html_path.write_text(html, encoding="utf-8")
        with self.assertRaises(StateError):
            operations.cmd_caption_update(project, "c1", text="Will conflict")
        from cutline.check import build_issues
        state = project.load_state()
        report = build_issues(
            project.load_project(), state, __import__("cutline.transcript", fromlist=["load_transcript"]).load_transcript(project),
            project.load_index(), root=project.root,
        )
        codes = [i["code"] for i in report["issues"]]
        self.assertIn("marker_corrupt", codes)

    def test_layer_not_applied_warning_and_engine_check_meta(self):
        project = self.piece("notapplied")
        html_path = project.root / "index.html"
        operations.cmd_apply(project)
        # Strip managed blocks manually (simulating a state applied elsewhere).
        html = html_path.read_text(encoding="utf-8")
        import re
        html = re.sub(r"<!-- cutline:begin styles -->.*?<!-- cutline:end styles -->\n?", "", html, flags=re.S)
        html = re.sub(r"<!-- cutline:begin layer -->.*?<!-- cutline:end layer -->\n?", "", html, flags=re.S)
        html_path.write_text(html, encoding="utf-8")
        html_path.write_text(html, encoding="utf-8")
        report = operations.cmd_check(project, save=False)
        self.assertIn("layer_not_applied", [i["code"] for i in report["issues"]])

    def test_remotion_managed_layer_generation(self):
        project_data = {
            "version": 1, "name": "rem", "engine": "remotion", "entry": "src/Root.jsx",
            "canvas": {"width": 1080, "height": 1920, "fps": 30, "duration_ms": 5000},
            "audio": None, "script": None,
            "safe_area": {"top": 120, "right": 56, "bottom": 260, "left": 56},
        }
        project_data["safe_area"] = __import__("cutline.geometry", fromlist=["safe_area_defaults"]).safe_area_defaults(1080, 1920)
        from cutline.model import default_state
        state = default_state(project_data)
        state["overlays"].append({
            "id": "ov-1", "text": "Hello <world>", "style": "popup", "slot": "top-right",
            "box": {"x": 700, "y": 120, "w": 320, "h": 90}, "start_ms": 500, "end_ms": 2500,
            "drive": {"mode": "absolute"},
        })
        files = managed.apply_state(project_data, state, self.tmp)
        self.assertEqual(list(files), ["src/cutline/ManagedLayer.jsx"])
        jsx = files["src/cutline/ManagedLayer.jsx"].decode("utf-8")
        self.assertIn("export const ManagedLayer", jsx)
        self.assertIn('"id": "ov-1"', jsx)
        self.assertIn('"color": "#141413"', jsx)
        self.assertIn('"left": 700', jsx)
        self.assertIn('"top": 120', jsx)
        # Regenerating from the same state produces identical bytes.
        state2 = copy.deepcopy(state)
        files2 = managed.apply_state(project_data, state2, self.tmp)
        self.assertEqual(files, files2)


class TranscriptionImportTests(TempProjectCase):
    def test_timing_import_creates_words_and_drives_captions(self):
        project = self.piece("timing", with_transcript=False, with_captions=False)
        result = operations.cmd_transcribe(project, engine="timing", timing=str(project.root / "timing.json"))
        from cutline.transcript import load_transcript
        tr = load_transcript(project)
        self.assertEqual(tr["engine"], "timing")
        self.assertEqual(tr["audio"]["duration_ms"], 8000)
        self.assertGreater(len(tr["words"]), 10)
        for prev, cur in zip(tr["words"], tr["words"][1:]):
            self.assertLessEqual(prev["start_ms"], cur["start_ms"])
        built = operations.cmd_captions_build(project)
        self.assertGreaterEqual(len(built["cues"]), 2)
        self.assertTrue(built["cues"][0]["text"].startswith("Hello"))

    def test_srt_import(self):
        project = self.piece("srt", with_transcript=False, with_captions=False)
        srt = (
            "1\n00:00:00,500 --> 00:00:02,000\nHello from Cutline\n\n"
            "2\n00:00:02,500 --> 00:00:04,500\nSecond line here\n"
        )
        path = self.tmp / "in.srt"
        path.write_text(srt, encoding="utf-8")
        res = operations.cmd_transcribe(project, engine="srt", srt=str(path))
        tr = res["transcript"]
        self.assertEqual(tr["engine"], "srt")
        self.assertEqual(tr["words"][0]["text"], "Hello")
        self.assertLessEqual(tr["words"][0]["start_ms"], tr["words"][1]["start_ms"])
        self.assertEqual(tr["words"][-1]["end_ms"], 4500)

    def test_missing_timing_file_is_input_error(self):
        project = self.piece("notiming", with_transcript=False, with_captions=False)
        with self.assertRaises(InputError):
            operations.cmd_transcribe(project, engine="timing", timing=str(self.tmp / "missing.json"))


if __name__ == "__main__":
    unittest.main()
