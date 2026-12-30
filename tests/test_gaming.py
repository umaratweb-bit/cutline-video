"""Tests for the Cutline gaming pipeline (plan -> build -> check -> sync)."""

import json
import subprocess
import tempfile
import unittest
import wave
from pathlib import Path

import numpy as np

from tests.helpers import ROOT  # noqa: F401  (adds repo root to sys.path)

from cutline import gaming
from cutline import visual
from cutline.errors import CutlineError
from cutline.project import Project


def _ffmpeg(*args):
    proc = subprocess.run(["ffmpeg", "-y", "-v", "error", *args], capture_output=True, text=True)
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr[-500:])
    return proc


def _make_video(path, seconds=3.0, size="270x480", fps=30):
    _ffmpeg(
        "-f", "lavfi", "-i", f"testsrc2=size={size}:rate={fps}:duration={seconds}",
        "-f", "lavfi", "-i", f"sine=frequency=440:duration={seconds}",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "ultrafast", "-crf", "30",
        "-c:a", "aac", "-shortest", str(path),
    )
    return path


def _make_beat_track(path, bpm=100, seconds=4.0, sr=44100):
    beat = 60.0 / bpm
    n = int(sr * seconds)
    x = np.zeros(n)
    rng = np.random.default_rng(7)
    for k in range(int(seconds / beat) + 1):
        tt = np.arange(int(sr * 0.22)) / sr
        kick = np.sin(2 * np.pi * (55 + 70 * np.exp(-tt * 30)) * tt) * np.exp(-tt * 14)
        i = int(k * beat * sr)
        j = min(n, i + len(kick))
        x[i:j] += kick[: j - i] * 0.9
        if k % 2 == 1:
            tt2 = np.arange(int(sr * 0.12)) / sr
            snare = rng.normal(0, 1, len(tt2)) * np.exp(-tt2 * 35) * 0.35
            i2 = int((k * beat + 0.002) * sr)
            j2 = min(n, i2 + len(snare))
            x[i2:j2] += snare[: j2 - i2]
    x = np.tanh(x * 1.2) * 0.85
    pcm = (np.clip(np.stack([x, x], axis=1), -1, 1) * 32767).astype(np.int16)
    wav = Path(str(path) + ".wav")
    with wave.open(str(wav), "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(pcm.tobytes())
    _ffmpeg("-i", str(wav), "-c:a", "libmp3lame", "-b:a", "160k", str(path))
    wav.unlink()
    return path


class GamingFixture(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory(prefix="cutline-gaming-test-")
        cls.tmp = Path(cls._tmp.name)
        cls.video = _make_video(cls.tmp / "raw.mp4")
        cls.music = _make_beat_track(cls.tmp / "beat100.mp3")

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def _new_piece(self, name, **kwargs):
        dest = self.tmp / name
        gaming.new_piece(dest, str(self.video), music=str(self.music), **kwargs)
        return Project(dest)


class TestTokensAndPack(GamingFixture):
    def test_tokens_match_code(self):
        tokens = json.loads((ROOT / "skills" / "cutline-gaming" / "tokens.json").read_text(encoding="utf-8"))
        self.assertEqual(set(tokens["grades"]), set(gaming.GRADE_PRESETS))
        self.assertEqual(set(tokens["fx"]), set(gaming.FX_TYPES))
        self.assertEqual(set(tokens["text_styles"]), set(gaming.TEXT_STYLES))
        self.assertEqual(tokens["timing"]["sfx_lag_frames"], 1)
        self.assertEqual(tokens["timing"]["glitchbars_ms"], gaming.FX_DEFAULTS["glitchbars"]["duration_ms"])

    def test_sfx_pack_files_exist(self):
        pack = gaming.load_sfx_pack()
        names = {s["name"] for s in pack["sounds"]}
        for expected in ("vine-boom", "impact", "whoosh", "record-scratch", "sad-trombone", "riser", "glitch"):
            self.assertIn(expected, names)
        for sound in pack["sounds"]:
            self.assertTrue((gaming.sfx_pack_dir() / sound["file"]).is_file(), sound["file"])
        self.assertEqual(gaming.resolve_sfx_name("boom"), "vine-boom")
        self.assertEqual(gaming.resolve_sfx_name("Bruh.mp3"), "bruh")

    def test_skill_files_present(self):
        skill = gaming.skill_dir()
        for rel in ("SKILL.md", "tokens.json", "rubric.md",
                    "references/bedwars-montage.md", "references/bloxd-cinematic.md",
                    "references/pov-meme.md", "references/gaming-edit-grammar.md",
                    "references/lighting-recipes.md", "references/sfx-library.md"):
            self.assertTrue((skill / rel).is_file(), rel)


class TestSfxAlignment(GamingFixture):
    def test_onset_detection_and_trim(self):
        # 150 ms silence then a tone burst -> onset near 150 ms
        sr = 44100
        silence = np.zeros(int(sr * 0.15))
        t = np.arange(int(sr * 0.4)) / sr
        tone = np.sin(2 * np.pi * 440 * t) * np.exp(-t * 4) * 0.8
        pcm = (np.clip(np.concatenate([silence, tone]), -1, 1) * 32767).astype(np.int16)
        wav = self.tmp / "delayed.wav"
        with wave.open(str(wav), "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(sr)
            w.writeframes(pcm.tobytes())
        onset, peak = gaming.sfx_onset_ms(wav)
        self.assertGreaterEqual(onset, 130)
        self.assertLessEqual(onset, 175)
        self.assertGreaterEqual(peak, onset)

        project = self._new_piece("sfx_piece", template="bedwars")
        gaming.add_clip(project, src_in="0", src_out="1.0", label="setup")
        res = gaming.add_sfx(project, file=str(wav), slug="delayed", anchor={"src_ms": 600}, offset_ms=17)
        sfx = res["sfx"]
        self.assertGreaterEqual(sfx["onset_ms"], 130)
        self.assertLessEqual(sfx["aligned_onset_ms"], 25)
        resolved = gaming.resolve_timeline(gaming.load_plan(project))
        item = resolved["sfx"][0]
        # transient = start + aligned_onset must equal target + offset
        self.assertEqual(item["start_ms"] + sfx["aligned_onset_ms"], item["target_ms"] + 17)
        checks = [c for c in gaming.sync_checks(project) if c["code"] == "sfx_sync"]
        self.assertEqual(checks[0]["delta_ms"], 0)

    def test_builtin_sfx_and_tamper_detection(self):
        project = self._new_piece("tamper_piece", template="bedwars")
        gaming.add_clip(project, src_in="0", src_out="1.0", label="setup")
        res = gaming.add_sfx(project, name="boom", anchor={"src_ms": 600})
        self.assertEqual(res["sfx"]["name"], "vine-boom")
        self.assertEqual(gaming.check_issues(project), [])
        # Tamper with the scheduled start in HTML -> sync check must catch it
        html = (project.root / "index.html").read_text(encoding="utf-8")
        sid = res["sfx"]["id"]
        start = f'id="sfx-{sid}" class="clip" src="assets/sfx/vine-boom-hit.mp3" data-start="'
        idx = html.index(start) + len(start)
        end = html.index('"', idx)
        old = html[idx:end]
        bad = f"{float(old) + 0.2:.4f}"
        (project.root / "index.html").write_text(html[:idx] + bad + html[end:], encoding="utf-8")
        codes = {i["code"] for i in gaming.check_issues(project)}
        self.assertIn("gaming_sfx_unsynced", codes)


class TestTimelineAndBeat(GamingFixture):
    def test_anchor_resolution_and_speed(self):
        clips = [
            {"id": "c1", "src_in_ms": 0, "src_out_ms": 1000, "speed": 1.0},
            {"id": "c2", "src_in_ms": 2000, "src_out_ms": 3000, "speed": 2.0},
        ]
        plan = {"clips": clips, "fx": [
            {"id": "fx1", "type": "flash", "anchor": {"src_ms": 2500}, "duration_ms": 300, "params": {}},
            {"id": "fx2", "type": "dip", "anchor": {"clip_id": "c2"}, "duration_ms": "clip", "params": {}},
        ], "sfx": [], "text": [], "music": None}
        res = gaming.resolve_timeline(plan)
        self.assertEqual(res["total_ms"], 1500)
        self.assertEqual(res["clips"][1]["start_ms"], 1000)
        self.assertEqual(res["fx"][0]["start_ms"], 1250)  # 1000 + (2500-2000)/2
        self.assertEqual(res["fx"][1]["end_ms"], 1500)
        with self.assertRaises(CutlineError):
            gaming.resolve_timeline({"clips": clips, "fx": [
                {"id": "bad", "type": "flash", "anchor": {"src_ms": 1500}, "duration_ms": 100, "params": {}}]})

    def test_beat_grid_phase_and_snap(self):
        project = self._new_piece("beat_piece", template="bedwars")
        doc = gaming.load_music_beats(project)
        self.assertIsNotNone(doc)
        self.assertAlmostEqual(doc["tempo_bpm"], 100.0, delta=2.0)
        grid = doc["grid_ms"]
        self.assertGreaterEqual(len(grid), 5)
        # kicks are on 0, 600, 1200 ... so the first beat must sit near 0/600, not at an off-beat hat
        self.assertLessEqual(min(grid[0], abs(grid[0] - 600)), 40)
        gaming.remove_clip(project, "c1", build=False)
        gaming.add_clip(project, src_in="0", src_out="2.0", label="setup", build=False)
        gaming.add_clip(project, src_in="0.2", src_out="0.9", fit_beats=1, label="beat shot", build=False)
        # setup ends at 2.0 s; the nearest beat is 1.8 s, so the cut moves back 200 ms
        res = gaming.snap_clip(project, "c1")
        self.assertEqual(res["delta_ms"], -200)
        self.assertEqual(res["to_ms"], 1800)
        summary = gaming.plan_summary(project)
        self.assertEqual(summary["clips"][0]["duration_ms"], 1800)
        self.assertEqual(summary["clips"][1]["start_ms"] % 600, 0)
        rhythm = gaming.rhythm_info(project)
        self.assertTrue(all(abs(c["delta_ms"]) <= 5 for c in rhythm["cuts"]))
        # snapping again when the cut is already on a beat is a no-op
        again = gaming.snap_clip(project, "c1")
        self.assertEqual(again["delta_ms"], 0)

    def test_template_defaults(self):
        project = self._new_piece("tpl_piece", template="bedwars", aspect="3:4")
        plan = gaming.load_plan(project)
        self.assertEqual(plan["canvas"]["width"], 1080)
        self.assertEqual(plan["canvas"]["height"], 1440)
        self.assertFalse(plan["clips"][0]["audio"])  # bedwars template mutes game audio
        self.assertEqual(plan["clips"][0]["grade"]["preset"], "teal")
        gaming.add_clip(project, src_in="1.0", src_out="1.6", label="montage")
        plan = gaming.load_plan(project)
        self.assertEqual(plan["clips"][1]["fade_out"]["to"], 0.96)
        self.assertNotIn("fade_out", plan["clips"][0])


class TestBuildFlow(GamingFixture):
    def test_new_edit_build_check(self):
        project = self._new_piece("flow_piece", template="bedwars", fps=30)
        gaming.remove_clip(project, "c1")
        gaming.add_clip(project, src_in="0", src_out="1.0", label="setup")
        gaming.add_clip(project, src_in="1.0", src_out="1.5", fit_beats=1, blur_in_ms=120, label="jump")
        gaming.add_clip(project, src_in="1.6", src_out="2.2", fit_beats=1, label="fall")
        gaming.add_clip(project, src_in="2.3", src_out="2.9", fit_beats=1, label="void", grade="dark")
        gaming.snap_clip(project, "c1")
        gaming.add_fx(project, "flash", anchor={"clip_id": "c2"}, params={"opacity": 0.8})
        gaming.add_fx(project, "zoom", anchor={"clip_id": "c2"}, params={"scale": 1.1, "mode": "hold"})
        gaming.add_fx(project, "spotlight", anchor={"clip_id": "c3"}, duration_ms=600, params={"x": 50, "y": 40})
        gaming.add_fx(project, "tint", anchor={"clip_id": "c3"}, duration_ms=600, params={"color": "#ff2b2b", "opacity": 0.3})
        gaming.add_fx(project, "vignette", anchor={"timeline_ms": 0}, params={"strength": 0.3})
        gaming.add_sfx(project, name="boom", anchor={"clip_id": "c2"})
        gaming.add_sfx(project, name="bruh", file=str(gaming.sfx_pack_dir() / "sad-trombone.mp3"), anchor={"src_ms": 2.3}, offset_ms=20)
        gaming.add_text(project, text="BRUH", style="meme", anchor={"src_ms": 2.3}, duration_ms=580)
        gaming.add_text(project, text="Shadow: I'm stacked, let's push", style="label",
                        anchor={"src_ms": 0.1}, duration_ms=800, params={"position": "bottom-left"})
        gaming.add_text(project, text="POV: That one teammate", style="pov")
        gaming.add_duck(project, anchor={"src_ms": 0.0}, amount=0.3, hold_ms=900)

        issues = gaming.check_issues(project)
        self.assertEqual([i for i in issues if i["severity"] in ("error", "warning")], [])
        summary = gaming.plan_summary(project)
        self.assertEqual(len(summary["clips"]), 4)
        self.assertEqual(len(summary["fx"]), 5)
        self.assertEqual(len(summary["sfx"]), 2)
        self.assertEqual(len(summary["text"]), 3)
        self.assertEqual(summary["music"]["ducks"][0]["at_ms"], 0)

        html = (project.root / "index.html").read_text(encoding="utf-8")
        self.assertIn('data-composition-id="main"', html)
        self.assertIn("data-color-grading=", html)
        self.assertIn("--hf-color-grading-blur", html)
        self.assertIn('id="music"', html)
        self.assertIn("data-automation=", html)
        self.assertIn("BRUH", html)
        self.assertIn("POV: That one", html)

        # visual cut window in gaming mode must not flag an intentional hard cut
        frames = []
        for i, (t, luma) in enumerate([(1560, 20), (1590, 90), (1620, 120), (1650, 120)]):
            arr = np.full((96, 54, 3), luma, dtype=np.uint8)
            arr[10:30, 10:30] = min(255, luma + 60)
            frames.append({"time_ms": t, "rgb": arr, "stats": visual.frame_stats(arr)})
        issues_normal, _ = visual.analyze_cut_window(frames, 1600, fps=30, gaming=False)
        issues_gaming, _ = visual.analyze_cut_window(frames, 1600, fps=30, gaming=True)
        self.assertTrue(any(i["code"] == "abrupt_transition" for i in issues_normal))
        self.assertFalse(any(i["code"] == "abrupt_transition" for i in issues_gaming))

        # stale build detection: lengthen the last shot (3000 -> 3300 ms) without rebuilding
        plan = gaming.load_plan(project)
        last = plan["clips"][-1]
        last["dur_ms"] = 900
        last["speed"] = round((last["src_out_ms"] - last["src_in_ms"]) / 900.0, 6)
        gaming.commit(project, "test plan tweak", file_mutator=lambda _p: {".cutline/gaming.json": gaming._plan_bytes(plan)}, apply=False)
        codes = {i["code"] for i in gaming.check_issues(project)}
        self.assertIn("gaming_build_stale", codes)
        gaming.build_piece(project)
        self.assertEqual([i for i in gaming.check_issues(project) if i["severity"] in ("error", "warning")], [])

    def test_text_styles_render(self):
        project = self._new_piece("text_piece", template="pov")
        gaming.add_clip(project, src_in="1.0", src_out="2.0", label="second")
        gaming.add_text(project, text="CROSS MY HEART", style="glitch", anchor={"timeline_ms": 0}, duration_ms=900, params={"word_ms": 300})
        gaming.add_text(project, text="POV: That one Bloxd.io teammate", style="pov", duration_ms=2500, params={"max_chars": 17})
        gaming.add_text(project, text="BRUH", style="meme", anchor={"timeline_ms": 1000}, duration_ms=900)
        gaming.add_text(project, text="watch this", style="subtitle", anchor={"timeline_ms": 1000}, duration_ms=900)
        issues = [i for i in gaming.check_issues(project) if i["severity"] in ("error", "warning")]
        self.assertEqual(issues, [])
        html = (project.root / "index.html").read_text(encoding="utf-8")
        self.assertEqual(html.count('class="gw"'), 3)  # CROSS / MY / HEART one word at a time
        self.assertIn('<span class="line">POV: That one</span>', html)
        self.assertIn("txt-t1-w0", html)


if __name__ == "__main__":
    unittest.main()
