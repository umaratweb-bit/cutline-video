"""End-to-end CLI tests (subprocess, JSON envelope contract, exit codes)."""

import json
import unittest

from helpers import TempProjectCase, make_piece, run_cli


class CliTests(TempProjectCase):
    def setUp(self):
        super().setUp()
        self.root = make_piece(self.tmp / "cli-piece", with_sidecar=False)

    def test_doctor_json_envelope(self):
        code, data, out, err = run_cli("doctor", "--json")
        self.assertEqual(code, 0)
        self.assertTrue(data["ok"])
        self.assertEqual(data["command"], "doctor")
        self.assertEqual(data["warnings"], [])
        self.assertIsNone(data["error"])
        names = {c["name"]: c for c in data["data"]["checks"]}
        self.assertIn("python", names)
        self.assertIn("ffmpeg", names)
        self.assertTrue(names["ffmpeg"]["ok"])

    def test_full_agent_workflow(self):
        # Adopt
        code, data, _, _ = run_cli("adopt", self.root, "--audio", "assets/vo.wav", "--script", "script.txt", "--json")
        self.assertEqual(code, 0, data)
        self.assertTrue(data["ok"])
        self.assertEqual(data["command"], "adopt")
        self.assertEqual(data["data"]["project"]["engine"], "hyperframes")

        # Transcribe from legacy timing.json
        code, data, _, _ = run_cli("-p", self.root, "transcribe", "--engine", "timing", "--timing", self.root / "timing.json", "--json")
        self.assertEqual(code, 0)
        self.assertEqual(data["command"], "transcribe")
        words = data["data"]["transcript"]["words"]
        self.assertGreater(len(words), 8)
        self.assertEqual(data["data"]["transcript"]["engine"], "timing")

        # transcript show (window + full)
        code, data, _, _ = run_cli("--json", "transcript", "show", "-p", self.root, "--from", "1.0", "--to", "2.0")
        self.assertEqual(code, 0)
        self.assertTrue(all(1000 <= w["start_ms"] < 2000 for w in data["data"]["words"]))
        self.assertLessEqual(data["data"]["total_words"], len(words))

        # at with point
        code, data, _, _ = run_cli("at", "1.34", "--point", "480,430", "-p", self.root, "--json")
        self.assertEqual(code, 0)
        at = data["data"]
        self.assertEqual(at["at_ms"], 1340)
        self.assertEqual(at["frame"], 40)
        self.assertEqual(at["display"], "00:01.3")
        self.assertTrue(at["active"]["words"])
        self.assertEqual(at["active"]["scenes"][0]["id"], "one")
        self.assertTrue(at["refs"])

        # find phrase and selector
        code, data, _, _ = run_cli("find", "second", "scene", "-p", self.root, "--json")
        self.assertEqual(code, 0)
        self.assertEqual(data["data"]["type"], "phrase")
        self.assertTrue(data["data"]["phrase_matches"])
        code, data, _, _ = run_cli("find", "#dot", "-p", self.root, "--json")
        self.assertEqual(code, 0)
        self.assertIn(data["data"]["type"], ("code", "mixed"))
        self.assertTrue(data["data"]["code_matches"])

        # captions build
        code, data, _, _ = run_cli("captions", "build", "-p", self.root, "--json")
        self.assertEqual(code, 0)
        self.assertEqual(data["command"], "captions build")
        cues = data["data"]["cues"]
        self.assertGreaterEqual(len(cues), 2)
        for prev, cur in zip(cues, cues[1:]):
            self.assertLessEqual(prev["end_ms"], cur["start_ms"])
        # managed HTML has caption markup after build
        html = (self.root / "index.html").read_text(encoding="utf-8")
        self.assertIn("<!-- cutline:begin layer -->", html)
        self.assertIn("cl-caption", html)

        # captions list / update / export
        code, data, _, _ = run_cli("captions", "list", "--at", "1.3", "-p", self.root, "--json")
        self.assertEqual(code, 0)
        self.assertEqual(data["data"]["count"], 1)
        cue_id = data["data"]["cues"][0]["id"]
        code, data, _, _ = run_cli("captions", "update", cue_id, "--text", "Hello from Cutline, opening scene.", "-p", self.root, "--json")
        self.assertEqual(code, 0)
        self.assertEqual(data["data"]["cue"]["text"], "Hello from Cutline, opening scene.")
        self.assertTrue(data["data"]["cue"]["edited"])
        # overlapping caption timing is rejected with exit 2
        code, data, _, _ = run_cli("captions", "update", cue_id, "--end", "99", "-p", self.root, "--json")
        self.assertEqual(code, 2)
        self.assertFalse(data["ok"])
        self.assertEqual(data["error"]["code"], "state_error")
        out_srt = self.tmp / "caps.srt"
        code, data, _, _ = run_cli("captions", "export", "--format", "srt", "-o", out_srt, "-p", self.root, "--json")
        self.assertEqual(code, 0)
        self.assertTrue(out_srt.is_file())
        self.assertIn("-->", out_srt.read_text(encoding="utf-8"))

        # overlay find-space + add (word anchored) + collision
        code, data, _, _ = run_cli(
            "overlay", "find-space", "--text", "KEY POINT", "--style", "callout",
            "--from-word", "opening", "--hold", "1.5", "-p", self.root, "--json",
        )
        self.assertEqual(code, 0)
        cands = data["data"]["candidates"]
        self.assertEqual(len(cands), 7)
        available = [c["slot"] for c in cands if c["available"]]
        self.assertIn("top-right", available)
        code, data, _, _ = run_cli(
            "overlay", "add", "--text", "KEY POINT", "--style", "callout",
            "--from-word", "opening", "--hold", "1.2", "--slot", "top-right", "-p", self.root, "--json",
        )
        self.assertEqual(code, 0, data)
        ov = data["data"]["overlay"]
        self.assertEqual(ov["id"], "ov-1")
        self.assertEqual(ov["drive"]["mode"], "word")
        # collision (bottom-center overlaps captions) returns exit 2 with details
        code, data, _, _ = run_cli(
            "overlay", "add", "--text", "OVERLAP", "--slot", "bottom-center",
            "--start", "0.4", "--end", "1.5", "-p", self.root, "--json",
        )
        self.assertEqual(code, 2)
        self.assertEqual(data["error"]["code"], "conflict")
        self.assertTrue(data["error"]["details"]["collisions"])
        # force succeeds
        code, data, _, _ = run_cli(
            "overlay", "add", "--text", "OVERLAP", "--slot", "bottom-center",
            "--start", "0.4", "--end", "1.5", "--force", "-p", self.root, "--json",
        )
        self.assertEqual(code, 0)
        self.assertEqual(data["data"]["overlay"]["id"], "ov-2")

        # Forced overlap is reported by check as an error -> exit 1.
        code, data, _, _ = run_cli("check", "-p", self.root, "--json")
        self.assertEqual(code, 1)
        self.assertFalse(data["ok"])
        codes = [i["code"] for i in data["data"]["issues"]]
        self.assertIn("collision", codes)
        self.assertEqual(data["data"]["summary"]["error"], len([i for i in data["data"]["issues"] if i["severity"] == "error"]))

        # overlay update: snap to top-left, retext -> collision resolved
        code, data, _, _ = run_cli("overlay", "update", "ov-2", "--slot", "top-left", "--text", "NEW", "-p", self.root, "--json")
        self.assertEqual(code, 0)
        self.assertEqual(data["data"]["overlay"]["slot"], "top-left")
        self.assertEqual(data["data"]["overlay"]["box"]["x"], 64)
        code, data, _, _ = run_cli("check", "-p", self.root, "--json")
        self.assertEqual(code, 0, data)
        self.assertEqual(data["data"]["summary"]["error"], 0)
        # remove the overlay and re-check -> still clean, exit 0
        code, data, _, _ = run_cli("overlay", "remove", "ov-2", "-p", self.root, "--json")
        self.assertEqual(code, 0)
        code, data, _, _ = run_cli("check", "-p", self.root, "--json")
        self.assertEqual(code, 0, data)
        self.assertEqual(data["data"]["summary"]["error"], 0)

        # sync check / sync at
        code, data, _, _ = run_cli("sync", "check", "-p", self.root, "--json")
        self.assertEqual(code, 0)
        self.assertTrue(data["data"]["summary"]["ok"], data["data"]["summary"])
        code, data, _, _ = run_cli("sync", "at", "1.34", "-p", self.root, "--json")
        self.assertEqual(code, 0)
        self.assertEqual(data["data"]["at_ms"], 1340)
        self.assertIn("active", data["data"])
        self.assertIn("anchors", data["data"])

        # apply is idempotent when nothing changed
        code, data, _, _ = run_cli("apply", "-p", self.root, "--json")
        self.assertEqual(code, 0)
        self.assertEqual(data["data"]["files"], [])

        # history and undo
        code, data, _, _ = run_cli("history", "-p", self.root, "--json")
        self.assertEqual(code, 0)
        revs = data["data"]["revisions"]
        self.assertGreaterEqual(len(revs), 6)
        self.assertEqual(revs[0]["status"], "applied")
        code, data, _, _ = run_cli("undo", "-p", self.root, "--json")
        self.assertEqual(code, 0, data)
        self.assertTrue(data["data"]["undone"].startswith("r"))
        self.assertEqual(data["data"]["action"], "overlay remove ov-2")

        # handoff is read-only and prints render command (never renders)
        code, data, _, _ = run_cli("handoff", "-p", self.root, "--json")
        self.assertEqual(code, 0, data)
        h = data["data"]
        self.assertTrue(h["ready"])
        self.assertIn("hyperframes", h["shell"])
        self.assertIn("render", h["shell"])
        self.assertEqual(h["existing_videos"], [])
        # Warnings also block handoff: add a too-short overlay and re-run.
        code, data, _, _ = run_cli(
            "overlay", "add", "--text", "TOO BRIEF", "--slot", "top-left",
            "--start", "0.2", "--end", "0.4", "-p", self.root, "--json",
        )
        self.assertEqual(code, 0, data)
        code, data, _, _ = run_cli("handoff", "-p", self.root, "--json")
        self.assertEqual(code, 1, data)
        self.assertFalse(data["data"]["ready"])
        self.assertGreaterEqual(data["data"]["gates"]["warnings"], 1)
        self.assertFalse(data["data"]["gates"]["strict_ok"])
        self.assertIn("overlay_too_short", [i["code"] for i in data["data"]["issues"]])
        # Remove the warning source and handoff is ready again.
        code, data, _, _ = run_cli("overlay", "remove", "ov-3", "-p", self.root, "--json")
        self.assertEqual(code, 0, data)
        code, data, _, _ = run_cli("handoff", "-p", self.root, "--json")
        self.assertEqual(code, 0, data)
        self.assertTrue(data["data"]["ready"])
        # No mp4 was created anywhere in the piece.
        self.assertEqual(list(self.root.rglob("*.mp4")), [])

        # frame rejects video extensions before invoking any tool
        code, data, _, _ = run_cli("frame", "1.0", "-o", self.tmp / "x.mp4", "-p", self.root, "--json")
        self.assertEqual(code, 2)
        self.assertEqual(data["error"]["code"], "input_error")
        self.assertFalse((self.tmp / "x.mp4").exists())

    def test_notes_cli_lifecycle(self):
        code, data, _, _ = run_cli("adopt", self.root, "--audio", "assets/vo.wav", "--script", "script.txt", "--json")
        self.assertEqual(code, 0)
        code, data, _, _ = run_cli("-p", self.root, "transcribe", "--engine", "timing", "--timing", self.root / "timing.json", "--json")
        self.assertEqual(code, 0)
        code, data, _, _ = run_cli("-p", self.root, "captions", "build", "--json")
        self.assertEqual(code, 0)
        # Create annotations through the library (the CLI exposes review management).
        from cutline import annotations as ann_mod
        from cutline.project import Project
        project = Project(self.root)
        a1 = ann_mod.create_annotation(project, {
            "time_ms": 1250, "shape": {"kind": "ellipse", "cx": 480, "cy": 270, "rx": 120, "ry": 80}, "note": "Title overlaps pill",
        })["annotation"]
        a2 = ann_mod.create_annotation(project, {
            "time_ms": 4200, "shape": {"kind": "rect", "x": 100, "y": 100, "w": 200, "h": 80}, "note": "Second note",
        })["annotation"]
        code, data, _, _ = run_cli("notes", "list", "-p", self.root, "--json")
        self.assertEqual(code, 0)
        self.assertEqual(data["data"]["total"], 2)
        self.assertEqual(data["data"]["open"], 2)
        code, data, _, _ = run_cli("notes", "show", a1["id"], "-p", self.root, "--json")
        self.assertEqual(code, 0)
        self.assertEqual(data["data"]["annotation"]["time_ms"], 1250)
        self.assertEqual(data["data"]["annotation"]["shape"]["kind"], "ellipse")
        code, data, _, _ = run_cli("notes", "resolve", a1["id"], "--note", "Fixed in Layers", "-p", self.root, "--json")
        self.assertEqual(code, 0)
        self.assertEqual(data["data"]["annotation"]["status"], "resolved")
        code, data, _, _ = run_cli("notes", "list", "--open", "-p", self.root, "--json")
        self.assertEqual(code, 0)
        self.assertEqual([a["id"] for a in data["data"]["annotations"]], [a2["id"]])
        code, data, _, _ = run_cli("notes", "reopen", a1["id"], "-p", self.root, "--json")
        self.assertEqual(code, 0)
        self.assertEqual(data["data"]["annotation"]["status"], "open")
        code, data, _, _ = run_cli("notes", "export", "--format", "md", "-p", self.root, "--json")
        self.assertEqual(code, 0)
        md = data["data"]["content"]
        self.assertIn("ellipse cx=480 cy=270 rx=120 ry=80", md)
        self.assertIn("Fixed in Layers", md)
        code, data, _, _ = run_cli("notes", "delete", a2["id"], "-p", self.root, "--json")
        self.assertEqual(code, 0)
        self.assertEqual(data["data"]["removed"]["id"], a2["id"])
        code, data, _, _ = run_cli("notes", "show", a2["id"], "-p", self.root, "--json")
        self.assertEqual(code, 2)
        self.assertEqual(data["error"]["code"], "annotation_not_found")

    def test_error_envelopes_and_exit_codes(self):
        # No project -> exit 2 with JSON envelope.
        code, data, out, err = run_cli("check", "--json", cwd=self.tmp)
        self.assertEqual(code, 2)
        self.assertFalse(data["ok"])
        self.assertIsNone(data["data"])
        self.assertIn("message", data["error"])
        self.assertIn("cutline:", err)
        # Invalid argument -> argparse exit 2.
        code, data, out, err = run_cli("overlay", "add", "--json")
        self.assertEqual(code, 2)
        # Missing overlay -> not_found exit 2.
        code, data, _, _ = run_cli("adopt", self.root, "--audio", "assets/vo.wav", "--json")
        self.assertEqual(code, 0)
        code, data, _, _ = run_cli("overlay", "remove", "ov-404", "-p", self.root, "--json")
        self.assertEqual(code, 2)
        self.assertEqual(data["error"]["code"], "overlay_not_found")
        # Global --json before and after subcommand both work.
        code, data, _, _ = run_cli("--json", "-p", self.root, "history")
        self.assertEqual(code, 0)
        self.assertEqual(data["command"], "history")
        # Human output mode still works.
        code, out, _, err = run_cli.__wrapped__("history", "-p", self.root) if hasattr(run_cli, "__wrapped__") else (0, "", "", "")
        proc = __import__("subprocess").run(
            [str(__import__("helpers").BIN), "-p", str(self.root), "history"], text=True, capture_output=True,
        )
        self.assertEqual(proc.returncode, 0)
        self.assertIn("revision", proc.stdout.lower())


if __name__ == "__main__":
    unittest.main()
