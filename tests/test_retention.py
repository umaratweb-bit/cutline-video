"""Tests for the Kallaway retention skill: bundle loading, static cadence and
structure checks, still-frame QA, report merging, CLI/operation wiring and the
inspector API. Stdlib unittest + numpy only; HyperFrames stills are mocked."""

import json
import shutil
import threading
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

from helpers import TempProjectCase, make_piece, write_wav

from cutline import operations, retention, visual
from cutline.errors import InputError
from cutline.project import Project, create_project
from cutline.server import create_server, project_snapshot

REPO_SKILL = Path(__file__).resolve().parents[1] / "skills" / "cutline-retention"


def build_retention_html(*, duration_s=6.0, scenes=None, events=None, extra_css="", body_extra=""):
    """Build a minimal HyperFrames entry with marked primitives and GSAP events."""
    scenes = scenes or [
        {"id": "s1", "start": 0, "end": 3, "primitive": "kinetic-title", "selector": "#title"},
        {"id": "s2", "start": 3, "end": 6, "primitive": "grid-card", "selector": "#grid"},
    ]
    events = events if events is not None else [
        (round(i * 0.3, 2), "#title" if i % 2 == 0 else "#grid") for i in range(20)
    ]
    scene_html = []
    for scene in scenes:
        primitive = scene.get("primitive", "kinetic-title")
        scene_html.append(
            f'<section class="scene" id="{scene["id"]}" data-scene="{scene["id"]}" '
            f'data-start="{scene["start"]}" data-end="{scene["end"]}">'
            f'<h1 id="{scene.get("selector", "#title").lstrip("#")}" data-primitive="{primitive}">'
            f'{scene["id"].upper()}</h1></section>\n'
        )
    lines = ["window.__timelines = window.__timelines || {};", "const tl = gsap.timeline({ paused: true });"]
    for scene in scenes:
        lines.append(f'tl.set("#{scene["id"]}", {{ autoAlpha: 1 }}, {scene["start"]});')
        if scene["end"] < duration_s:
            lines.append(f'tl.set("#{scene["id"]}", {{ autoAlpha: 0 }}, {scene["end"]});')
    for pos, selector in events:
        lines.append(f'tl.fromTo("{selector}", {{ opacity: 0 }}, {{ opacity: 1, duration: 0.2 }}, {pos});')
    lines.append("window.__timelines.main = tl;")
    html = f"""<!doctype html>
<html><head><meta charset="utf-8" />
<style>
html,body{{margin:0;width:1920px;height:1080px;overflow:hidden;background:#0C0C10;color:#F7F7FA}}
.scene{{position:absolute;inset:0}}
h1{{font-size:120px;color:#F7F7FA}}
{extra_css}
</style></head>
<body>
<div id="root" data-composition-id="main" data-start="0" data-duration="{duration_s}" data-width="1920" data-height="1080" data-fps="30">
{"".join(scene_html)}
{body_extra}
<audio id="vo" src="./assets/vo.wav" data-start="0" data-duration="{duration_s}" data-track-index="0"></audio>
</div>
<script src="./vendor/gsap.min.js"></script>
<script>
{chr(10).join(lines)}
</script>
</body></html>
"""
    return html


def retention_piece(case, name="retention", html=None, duration_s=6.0):
    root = make_piece(case.tmp / name, with_sidecar=False, duration_attr=duration_s, audio=True, script=True)
    (root / "index.html").write_text(html or build_retention_html(duration_s=duration_s), encoding="utf-8")
    write_wav(root / "assets" / "vo.wav", seconds=duration_s)
    create_project(root, audio="assets/vo.wav", script=None)
    return Project(root)


def issue_codes(issues):
    return [i["code"] for i in issues]


class RetentionBundleTests(TempProjectCase):
    def test_frontmatter_and_bundle_loading(self):
        meta = retention.parse_frontmatter(REPO_SKILL.joinpath("SKILL.md").read_text(encoding="utf-8"))
        self.assertEqual(meta["name"], "cutline-retention")
        self.assertEqual(meta["micro_event_gap_max_ms"], 500)
        self.assertEqual(meta["micro_event_gap_min_ms"], 150)
        self.assertEqual(meta["scene_hold_min_ms"], 1500)
        self.assertEqual(meta["macro_reset_max_ms"], 4000)
        self.assertAlmostEqual(meta["structural_anchor_ratio_min"], 0.6)

        project = retention_piece(self)
        bundle = retention.load_bundle(project)
        self.assertEqual(set(bundle), {"skill_dir", "skill_text", "tokens", "rules", "meta"})
        self.assertEqual(bundle["rules"]["micro_event_gap_max_ms"], 500)
        self.assertEqual(bundle["rules"]["palette_match_distance"], 40)
        self.assertEqual(bundle["rules"]["transition_max_ms"], 400)
        self.assertIn("palette", bundle["rules"])
        self.assertIn("caption_slot", bundle["rules"])

    def test_project_local_skill_dir_takes_precedence(self):
        project = retention_piece(self)
        local = project.root / "skills" / "cutline-retention"
        local.mkdir(parents=True)
        (local / "SKILL.md").write_text(REPO_SKILL.joinpath("SKILL.md").read_text(encoding="utf-8"), encoding="utf-8")
        (local / "tokens.json").write_text(REPO_SKILL.joinpath("tokens.json").read_text(encoding="utf-8"), encoding="utf-8")
        self.assertEqual(retention.locate_skill_dir(project), local)
        bundle = retention.load_bundle(project)
        self.assertEqual(bundle["skill_dir"], str(local))

    def test_missing_skill_raises_input_error(self):
        project = retention_piece(self)
        with mock.patch.object(retention, "_skill_candidates", return_value=[self.tmp / "nope"]):
            with self.assertRaises(InputError):
                retention.load_bundle(project)

    def test_init_enable_and_disable_records_revisions(self):
        project = retention_piece(self)
        self.assertFalse(retention.is_active(project))
        before = project.load_state()["revision"]
        result = operations.cmd_retention_init(project, enabled=True)
        self.assertTrue(result["active"])
        self.assertTrue(result["revision"])
        self.assertNotEqual(result["revision"], before)
        self.assertTrue(retention.is_active(project))
        self.assertTrue(project.load_state()["retention_skill"])
        status = operations.cmd_retention_status(project)
        self.assertTrue(status["active"])
        self.assertEqual(status["skill_dir"], result["skill_dir"])
        self.assertEqual(status["rules"]["micro_event_gap_max_ms"], 500)

        disabled = operations.cmd_retention_init(project, enabled=False)
        self.assertFalse(disabled["active"])
        self.assertNotIn("retention_skill", project.load_state())
        self.assertFalse(retention.is_active(project))


class RetentionStaticTests(TempProjectCase):
    def test_clean_piece_passes_static_checks(self):
        project = retention_piece(self)
        issues = retention.static_checks(project)
        self.assertEqual(issues, [])
        _issues, events, metrics = retention._static_details(project, retention.load_bundle(project))
        self.assertEqual(metrics["total_events"], 23)
        self.assertEqual(metrics["structural_events"], 20)
        self.assertGreaterEqual(metrics["structural_ratio"], 0.6)
        self.assertEqual(metrics["marked_scenes"], 2)
        structural = [e for e in events if e["structural"]]
        self.assertTrue(all(e["primitive"] in retention.VALID_PRIMITIVES for e in structural))
        self.assertTrue(all(e["start_ms"] is not None for e in events))

    def test_static_checks_flag_each_rule(self):
        # Unmarked second scene, short/long scenes, dead air, too-fast events,
        # low structural ratio, off-palette hexes.
        scenes = [
            {"id": "s1", "start": 0, "end": 1.2, "primitive": "kinetic-title", "selector": "#title"},
            {"id": "s2", "start": 1.2, "end": 5.5, "primitive": "", "selector": "#plain"},
        ]
        events = [
            (0.0, "#title"), (0.1, "#title"), (0.2, "#title"),  # micro_too_fast
            (1.2, "#title"),  # gap 1.0s dead air
            (5.0, "#plain"), (5.2, "#plain"),  # gap 3.8s dead air, non-structural
        ]
        html = build_retention_html(
            duration_s=6.0, scenes=scenes, events=events,
            extra_css=".x{color:#123456;background:#ABCDEF}", body_extra='<div class="x">x</div>',
        )
        project = retention_piece(self, html=html, duration_s=6.0)
        # Add a slow declared transition and force a skill/tokens mismatch via bundle.
        state_path = project.meta / "state.json"
        state = json.loads(state_path.read_text(encoding="utf-8"))
        state["transitions"] = [{"id": "tr-1", "from_scene": "s1", "scene": "s2", "kind": "fade",
                                 "at_ms": 1200, "duration_ms": 900}]
        state_path.write_text(json.dumps(state), encoding="utf-8")
        bundle = retention.load_bundle(project)
        bundle["meta"]["micro_event_gap_max_ms"] = 999

        issues = retention.static_checks(project, bundle)
        codes = set(issue_codes(issues))
        for code in ("structure_unmarked", "dead_air", "micro_too_fast", "scene_too_short",
                     "macro_reset_long", "structural_ratio_low", "off_palette",
                     "slow_transition", "skill_mismatch"):
            self.assertIn(code, codes, f"missing {code}: {issue_codes(issues)}")
        by_code = {i["code"]: i for i in issues}
        self.assertEqual(by_code["structure_unmarked"]["severity"], "error")
        self.assertEqual(by_code["macro_reset_long"]["severity"], "info")
        self.assertEqual(by_code["off_palette"]["severity"], "warning")
        self.assertEqual(by_code["slow_transition"]["severity"], "warning")
        self.assertEqual(by_code["micro_too_fast"]["severity"], "warning")
        self.assertEqual(by_code["skill_mismatch"]["severity"], "warning")
        self.assertIn("#123456", by_code["off_palette"]["items"])
        self.assertGreaterEqual(by_code["structural_ratio_low"]["metrics"]["total"], 1)

    def test_merge_issues_dedupes_sorts_and_recomputes_summary(self):
        base = {
            "ok": True, "strict": False,
            "summary": {"error": 0, "warning": 0, "info": 0, "total": 0},
            "issues": [],
        }
        extra = [
            {"id": "a", "code": "dead_air", "severity": "error", "message": "late", "time_ms": 2000},
            {"id": "b", "code": "off_palette", "severity": "warning", "message": "warn", "time_ms": 500},
            {"id": "a", "code": "dead_air", "severity": "error", "message": "dup", "time_ms": 100},
            {"id": "c", "code": "macro_reset_long", "severity": "info", "message": "info", "time_ms": None},
        ]
        merged = retention.merge_issues(base, extra, meta={"retention": {"active": True}})
        self.assertEqual([i["id"] for i in merged["issues"]], ["b", "a", "c"])
        self.assertEqual(merged["summary"], {"error": 1, "warning": 1, "info": 1, "total": 3})
        self.assertFalse(merged["ok"])
        self.assertTrue(merged["retention"]["active"])
        # Strict mode fails on warnings too.
        strict = retention.merge_issues({"ok": True, "strict": True, "issues": []}, [extra[1]])
        self.assertFalse(strict["ok"])


class RetentionFrameTests(TempProjectCase):
    def _dark_frames(self, times):
        rgb = np.full((90, 160, 3), 12.0, dtype=np.float32)
        elements = [
            {"kind": "text", "selector": "#bad1", "label": "LOW ONE", "box": [0.01, 0.01, 0.70, 0.08]},
            {"kind": "text", "selector": "#bad2", "label": "LOW TWO", "box": [0.40, 0.03, 1.05, 0.12]},
        ]
        return [{"time_ms": t, "rgb": rgb.copy(), "elements": elements} for t in times]

    def test_frame_checks_flag_dead_air_empty_contrast_margin_layout(self):
        project = retention_piece(self, duration_s=2.0)
        bundle = retention.load_bundle(project)
        data = project.load_project()
        state = project.load_state()
        with mock.patch.object(retention.visual, "capture_stills", side_effect=lambda p, times, **kw: self._dark_frames(times)):
            issues, metrics, checked, sample_times = retention._frame_checks(project, data, state, bundle)
        codes = set(issue_codes(issues))
        for code in ("dead_air_frames", "empty_background", "low_contrast", "safe_margin",
                     "text_overlap", "element_clipped"):
            self.assertIn(code, codes, f"missing {code}: {sorted(codes)}")
        self.assertTrue(all(i["source"] == "retention_frames" for i in issues))
        self.assertEqual(checked, len(sample_times))
        self.assertEqual(metrics["frames_checked"], len(sample_times))
        self.assertEqual(metrics["max_changed_gap_ms"], sample_times[-1])

    def test_frame_checks_pass_on_changing_content(self):
        project = retention_piece(self, duration_s=2.0)
        bundle = retention.load_bundle(project)
        data = project.load_project()
        state = project.load_state()
        times = list(range(0, 2000, 250))
        frames = []
        for i, t in enumerate(times):
            rgb = np.full((90, 160, 3), 12.0, dtype=np.float32)
            # Large white block moving every sample keeps frames changing.
            x = 10 + i * 8
            rgb[10:70, x:x + 40, :] = 247.0
            rgb[5:80, 150:158, :] = 248.0
            frames.append({"time_ms": t, "rgb": rgb, "elements": []})
        with mock.patch.object(retention.visual, "capture_stills", side_effect=lambda p, ts, **kw: frames):
            issues, metrics, checked, _ = retention._frame_checks(project, data, state, bundle)
        self.assertEqual(issues, [])
        self.assertEqual(metrics["changed_frames"], len(times))

    def test_run_retention_writes_report_and_saves_file(self):
        project = retention_piece(self)
        fake = self._dark_frames(list(range(0, 6000, 250)))
        with mock.patch.object(retention.visual, "capture_stills", side_effect=lambda p, times, **kw: [
            {"time_ms": t, "rgb": fake[i % len(fake)]["rgb"], "elements": fake[i % len(fake)]["elements"]}
            for i, t in enumerate(times)
        ]):
            report = retention.run_retention(project, save=True)
        self.assertIn("issues", report)
        self.assertIn("summary", report)
        self.assertIn("metrics", report)
        self.assertIn("events", report)
        self.assertEqual(report["frames_checked"], len(report["sample_times_ms"]))
        self.assertEqual(report["mode"], "full")
        saved = project.meta / "retention.json"
        self.assertTrue(saved.is_file())
        loaded = json.loads(saved.read_text(encoding="utf-8"))
        self.assertEqual(loaded["summary"]["total"], report["summary"]["total"])
        # Window mode only samples a 1 s window around at_ms.
        with mock.patch.object(retention.visual, "capture_stills", side_effect=lambda p, times, **kw: self._dark_frames(times)):
            window = retention.run_retention(project, at_ms=1500, save=False)
        self.assertEqual(window["mode"], "window")
        self.assertEqual(window["at_ms"], 1500)
        self.assertTrue(all(abs(t - 1500) <= 500 for t in window["sample_times_ms"]))


class RetentionWiringTests(TempProjectCase):
    def test_operations_check_visual_handoff_and_status(self):
        project = retention_piece(self)
        operations.cmd_retention_init(project)
        # check includes static retention issues when active.
        report = operations.cmd_check(project, save=False)
        self.assertIn("retention", report)
        self.assertTrue(report["retention"]["active"])
        self.assertEqual(report["retention"]["mode"], "static")
        self.assertTrue(report["ok"])

        # visual check merges frame issues from run_retention.
        fake_visual = {
            "ok": True, "mode": "full", "at_ms": None, "frames_captured": 2,
            "summary": {"error": 0, "warning": 0, "info": 0, "total": 0}, "issues": [],
        }
        fake_ret = {
            "ok": False, "mode": "full", "at_ms": None, "frames_checked": 2,
            "skill_dir": "x", "summary": {"error": 1, "warning": 0, "info": 0, "total": 1},
            "issues": [{"id": "low_contrast:#x", "code": "low_contrast", "severity": "error",
                        "source": "retention_frames", "message": "bad contrast", "time_ms": 250}],
        }
        with mock.patch.object(operations.visual_mod, "run_visual", return_value=dict(fake_visual)), \
             mock.patch.object(operations.retention_mod, "run_retention", return_value=dict(fake_ret)):
            visual_report = operations.cmd_visual_check(project, save=False)
        self.assertEqual(issue_codes(visual_report["issues"]), ["low_contrast"])
        self.assertFalse(visual_report["ok"])
        self.assertEqual(visual_report["retention"]["frames_checked"], 2)

        # handoff includes the retention gate and blocks when retention is dirty.
        with mock.patch.object(operations.retention_mod, "run_retention", return_value=dict(fake_ret)):
            handoff = operations.cmd_handoff(project, visual=True)
        self.assertIn("retention_ok", handoff["gates"])
        self.assertFalse(handoff["gates"]["retention_ok"])
        self.assertFalse(handoff["ready"])
        self.assertTrue(handoff["retention"]["active"])

    def test_cli_retention_init_tokens_and_check_label(self):
        project = retention_piece(self)
        from helpers import run_cli
        code, payload, _out, _err = run_cli("retention", "init", "--json", cwd=project.root)
        self.assertEqual(code, 0)
        self.assertEqual(payload["command"], "retention init")
        self.assertTrue(payload["data"]["active"])
        code, payload, _out, _err = run_cli("retention", "tokens", "--json", cwd=project.root)
        self.assertEqual(code, 0)
        self.assertEqual(payload["command"], "retention tokens")
        self.assertEqual(payload["data"]["rules"]["micro_event_gap_max_ms"], 500)
        # Static check path needs no browser.
        code, payload, _out, _err = run_cli("check", "--json", cwd=project.root)
        self.assertEqual(code, 0)
        self.assertEqual(payload["command"], "check")
        self.assertTrue(payload["data"]["retention"]["active"])
        code, payload, _out, _err = run_cli("retention", "init", "--disable", "--json", cwd=project.root)
        self.assertEqual(code, 0)
        self.assertFalse(payload["data"]["active"])


class RetentionServerTests(TempProjectCase):
    def setUp(self):
        super().setUp()
        self.project = retention_piece(self, name="retention-server")
        self.server = create_server(self.project, port=0)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.port = self.server.server_address[1]
        self.addCleanup(self._stop)

    def _stop(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)

    def _request(self, method, path, body=None):
        import http.client
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=20)
        payload = json.dumps(body).encode("utf-8") if body is not None else None
        headers = {"Content-Type": "application/json"} if body is not None else {}
        try:
            conn.request(method, path, body=payload, headers=headers)
            resp = conn.getresponse()
            return resp.status, json.loads(resp.read().decode("utf-8"))
        finally:
            conn.close()

    def test_retention_get_post_and_snapshot(self):
        status, payload = self._request("GET", "/api/retention")
        self.assertEqual(status, 404)
        self.assertFalse(payload["ok"])
        self.assertIsNone(project_snapshot(self.project)["retention"])

        report = {"ok": True, "generated_at": "2026-01-01T00:00:00Z", "revision": 1,
                  "mode": "full", "at_ms": None, "frames_checked": 4,
                  "summary": {"error": 0, "warning": 0, "info": 0, "total": 0}, "issues": [], "metrics": {}}
        (self.project.meta / "retention.json").write_text(json.dumps(report), encoding="utf-8")
        status, payload = self._request("GET", "/api/retention")
        self.assertEqual(status, 200)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["data"]["frames_checked"], 4)
        snap = project_snapshot(self.project)
        self.assertTrue(snap["retention"]["ok"])
        self.assertEqual(snap["retention"]["summary"]["total"], 0)

        with mock.patch.object(operations, "cmd_retention_check", return_value=report):
            status, payload = self._request("POST", "/api/retention", {})
        self.assertEqual(status, 200)
        self.assertEqual(payload["command"], "retention check")


if __name__ == "__main__":
    unittest.main()
