"""HTTP inspector API tests against a real loopback server on an ephemeral port."""

import http.client
import json
import threading
import unittest
from unittest import mock

from helpers import TempProjectCase

from cutline import operations
from cutline.server import create_server, project_snapshot

PNG_1X1 = bytes.fromhex(
    "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c489"
    "0000000d49444154789c6360000002000154a24f5d0000000049454e44ae426082"
)


class ServerTests(TempProjectCase):
    def setUp(self):
        super().setUp()
        self.project = self.piece("server")
        self.server = create_server(self.project, port=0)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.port = self.server.server_address[1]
        self.addCleanup(self._stop)

    def _stop(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)

    def request(self, method, path, body=None, headers=None, raw_body=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
        hdrs = dict(headers or {})
        payload = None
        if raw_body is not None:
            payload = raw_body
            hdrs.setdefault("Content-Type", "application/json")
        elif body is not None:
            payload = json.dumps(body).encode("utf-8")
            hdrs.setdefault("Content-Type", "application/json")
        try:
            conn.request(method, path, body=payload, headers=hdrs)
            resp = conn.getresponse()
            data = resp.read()
            return resp.status, dict(resp.getheaders()), data
        finally:
            conn.close()

    def api(self, method, path, body=None, expect_json=True, **kwargs):
        status, headers, data = self.request(method, path, body=body, **kwargs)
        if expect_json:
            return status, json.loads(data.decode("utf-8")), headers
        return status, data, headers

    # -- static + read endpoints -----------------------------------------
    def test_static_app_and_piece_serving_with_sidecar_protection(self):
        status, headers, body = self.request("GET", "/")
        self.assertEqual(status, 200)
        self.assertIn(b"Cutline", body)
        self.assertIn("text/html", headers["Content-Type"])
        self.assertEqual(headers["X-Content-Type-Options"], "nosniff")
        self.assertEqual(headers["Referrer-Policy"], "no-referrer")
        for asset in ("app.js", "timeline.js", "annotate.js", "geometry.js", "styles.css"):
            status, data, _ = self.api("GET", f"/static/{asset}", expect_json=False)
            self.assertEqual(status, 200, asset)
            self.assertTrue(len(data) > 100, asset)
        # Piece entry is served from /piece/.
        status, data, _ = self.api("GET", "/piece/", expect_json=False)
        self.assertEqual(status, 200)
        self.assertIn(b"data-composition-id", data)
        # Sidecar is never exposed through static or source routes.
        status, data, _ = self.api("GET", "/piece/.cutline/project.json")
        self.assertEqual(status, 404)
        self.assertFalse(data["ok"])
        status, data, _ = self.api("GET", "/piece/.cutline/state.json")
        self.assertEqual(status, 404)
        status, data, _ = self.api("GET", "/api/source?file=.cutline/project.json")
        self.assertEqual(status, 404)
        # Raw traversal attempts are rejected.
        status, data, _ = self.api("GET", "/piece/../../etc/passwd")
        self.assertEqual(status, 404)
        status, data, _ = self.api("GET", "/static/../server.py")
        self.assertEqual(status, 404)
        # Audio supports Range requests.
        status, headers, data = self.request("GET", "/piece/assets/vo.wav", headers={"Range": "bytes=0-3"})
        self.assertEqual(status, 206)
        self.assertEqual(len(data), 4)
        self.assertEqual(headers["Content-Range"], "bytes 0-3/256044")
        status, headers, data = self.request("HEAD", "/piece/assets/vo.wav")
        self.assertEqual(status, 200)
        self.assertEqual(headers["Content-Length"], "256044")
        self.assertEqual(data, b"")

    def test_health_project_source_and_context(self):
        status, data, _ = self.api("GET", "/api/health")
        self.assertEqual(status, 200)
        self.assertTrue(data["ok"])
        self.assertEqual(data["command"], "health")
        self.assertEqual(data["data"]["project"], "server")
        status, data, _ = self.api("GET", "/api/project")
        self.assertEqual(status, 200)
        snap = data["data"]
        for key in ("project", "state", "annotations", "transcript", "index", "issues", "revisions", "server"):
            self.assertIn(key, snap)
        self.assertEqual(snap["project"]["engine"], "hyperframes")
        self.assertEqual(len(snap["state"]["captions"]["cues"]), 2)
        # Source excerpt points at the real line.
        status, data, _ = self.api("GET", "/api/source?file=index.html&line=27&context=1")
        self.assertEqual(status, 200)
        src = data["data"]
        self.assertEqual(src["file"], "index.html")
        focused = next(line for line in src["lines"] if line["n"] == 27)
        self.assertIn('data-scene="one"', focused["text"])
        status, data, _ = self.api("GET", "/api/source?file=index.html&line=abc")
        self.assertEqual(status, 400)
        self.assertEqual(data["error"]["code"], "input_error")
        # Context at 1.34s with a point inside the active caption.
        status, snap_data, _ = self.api("GET", "/api/project")
        cap = snap_data["data"]["state"]["captions"]["cues"][0]
        cx = cap["box"]["x"] + cap["box"]["w"] / 2 if "box" in cap else 480
        status, data, _ = self.api("GET", f"/api/context?time=1.34&x={cx}&y=404")
        self.assertEqual(status, 200)
        ctx = data["data"]
        self.assertEqual(ctx["at_ms"], 1340)
        self.assertEqual(ctx["frame"], 40)
        self.assertTrue(ctx["active"]["captions"])
        self.assertTrue(any(h["kind"] == "caption" for h in ctx["point"]["hits"]))
        # Integer time_ms is unambiguous and matches the seconds query exactly.
        status, data_ms, _ = self.api("GET", f"/api/context?time_ms=1340&x={cx}&y=404")
        self.assertEqual(status, 200)
        self.assertEqual(data_ms["data"], ctx)
        # Bad context params.
        status, data, _ = self.api("GET", "/api/context")
        self.assertEqual(status, 400)
        status, data, _ = self.api("GET", "/api/context?time=abc")
        self.assertEqual(status, 400)
        status, data, _ = self.api("GET", "/api/context?time_ms=1.5")
        self.assertEqual(status, 400)
        status, data, _ = self.api("GET", "/api/context?time=1&x=no&y=2")
        self.assertEqual(status, 400)
        status, data, _ = self.api("GET", "/api/context?time=1&x=99999&y=2")
        self.assertEqual(status, 400)

    # -- annotations ------------------------------------------------------
    def test_annotation_create_patch_delete_roundtrip(self):
        status, data, _ = self.api("POST", "/api/annotations", {
            "time_ms": 1250,
            "shape": {"kind": "ellipse", "cx": 480, "cy": 270, "rx": 120, "ry": 80},
            "note": "Circle overlaps caption",
        })
        self.assertEqual(status, 201)
        self.assertEqual(data["command"], "note add")
        ann = data["data"]["annotation"]
        self.assertEqual(ann["id"], "n-001")
        self.assertEqual(ann["time_ms"], 1250)  # exact ms, no 0.1 s rounding
        self.assertEqual(ann["requested_time_ms"], 1250)
        self.assertEqual(ann["frame"], 38)  # nearest frame, half up
        self.assertEqual(ann["shape"]["kind"], "ellipse")
        self.assertEqual(ann["canvas"], {"width": 960, "height": 540, "fps": 30})
        self.assertEqual(ann["context"]["at_ms"], 1250)
        self.assertEqual(ann["context"]["frame"], 38)
        self.assertEqual(ann["context"]["scenes"][0]["id"], "one")
        self.assertIsNone(ann["resolved_at"])
        rev = data["data"]["revision"]
        self.assertTrue(rev.startswith("r"))
        # Invalid annotation payloads are 400.
        status, data, _ = self.api("POST", "/api/annotations", {"time_ms": 100, "shape": {"kind": "rect", "x": 0, "y": 0, "w": 0, "h": 5}})
        self.assertEqual(status, 400)
        self.assertEqual(data["error"]["code"], "input_error")
        status, data, _ = self.api("POST", "/api/annotations", {"shape": {"kind": "rect", "x": 0, "y": 0, "w": 5, "h": 5}})
        self.assertEqual(status, 400)
        # Resolve with note.
        status, data, _ = self.api("PATCH", "/api/annotations/n-001", {"status": "resolved", "note": "Fixed"})
        self.assertEqual(status, 200)
        self.assertEqual(data["data"]["annotation"]["status"], "resolved")
        self.assertIsNotNone(data["data"]["annotation"]["resolved_at"])
        self.assertEqual(data["data"]["annotation"]["note"], "Fixed")
        # Invalid status / missing annotation.
        status, data, _ = self.api("PATCH", "/api/annotations/n-001", {"status": "bogus"})
        self.assertEqual(status, 400)
        status, data, _ = self.api("PATCH", "/api/annotations/n-404", {"status": "resolved"})
        self.assertEqual(status, 404)
        # No-op update is not a new revision.
        status, data, _ = self.api("PATCH", "/api/annotations/n-001", {"status": "resolved"})
        self.assertEqual(status, 200)
        self.assertIsNone(data["data"]["revision"])
        # Markdown export includes shape + note and both formats work.
        status, data, _ = self.api("GET", "/api/notes/export?format=md")
        self.assertEqual(status, 200)
        self.assertIn("ellipse cx=480 cy=270 rx=120 ry=80", data["data"]["content"])
        self.assertIn("Fixed", data["data"]["content"])
        self.assertEqual(data["data"]["filename"], "review-notes.md")
        status, data, _ = self.api("GET", "/api/notes/export?format=json")
        self.assertEqual(status, 200)
        exported = json.loads(data["data"]["content"])
        self.assertEqual(exported["annotations"][0]["id"], "n-001")
        status, data, _ = self.api("GET", "/api/notes/export?format=xml")
        self.assertEqual(status, 400)
        # Delete then 404.
        status, data, _ = self.api("DELETE", "/api/annotations/n-001")
        self.assertEqual(status, 200)
        self.assertEqual(data["data"]["removed"]["id"], "n-001")
        status, data, _ = self.api("DELETE", "/api/annotations/n-001")
        self.assertEqual(status, 404)
        self.assertEqual(data["error"]["code"], "annotation_not_found")

    # -- captions + overlays ---------------------------------------------
    def test_caption_update_overlap_and_delete(self):
        status, data, _ = self.api("PATCH", "/api/captions/c1", {"text": "Hello from Cutline, opening.", "end": "3.4"})
        self.assertEqual(status, 200)
        cue = data["data"]["cue"]
        self.assertEqual(cue["text"], "Hello from Cutline, opening.")
        self.assertEqual(cue["end_ms"], 3400)
        self.assertTrue(cue["edited"])
        html = (self.project.root / "index.html").read_text(encoding="utf-8")
        self.assertIn("Hello from Cutline, opening.", html.replace("<br>", " "))
        # Overlap with c2 (starts at 4.2s unless timing shifts; use 99s to be certain).
        status, data, _ = self.api("PATCH", "/api/captions/c1", {"end": "99"})
        self.assertEqual(status, 400)
        self.assertEqual(data["error"]["code"], "state_error")
        self.assertEqual(self.project.load_state()["captions"]["cues"][0]["end_ms"], 3400)
        # Missing caption.
        status, data, _ = self.api("PATCH", "/api/captions/c9", {"text": "x"})
        self.assertEqual(status, 404)
        self.assertEqual(data["error"]["code"], "caption_not_found")
        status, data, _ = self.api("DELETE", "/api/captions/c2")
        self.assertEqual(status, 200)
        self.assertEqual(data["data"]["removed"], "c2")
        self.assertEqual(len(self.project.load_state()["captions"]["cues"]), 1)

    def test_overlay_add_collision_force_patch_and_delete(self):
        # Word-anchored overlay placed clear of captions.
        status, data, _ = self.api("POST", "/api/overlays", {
            "text": "KEY POINT", "style": "callout", "slot": "top-right",
            "from_word": "opening", "hold": "1.2",
        })
        self.assertEqual(status, 201, data)
        self.assertEqual(data["command"], "overlay add")
        ov = data["data"]["overlay"]
        self.assertEqual(ov["id"], "ov-1")
        self.assertEqual(ov["drive"]["mode"], "word")
        self.assertEqual(ov["start_ms"], ov["drive"]["word_start_ms"])
        self.assertEqual(ov["end_ms"] - ov["start_ms"], 1200)
        # Context API reports the active overlay and hit-tests its box center.
        mid = (ov["start_ms"] + ov["end_ms"]) // 2
        ocx = ov["box"]["x"] + ov["box"]["w"] / 2
        ocy = ov["box"]["y"] + ov["box"]["h"] / 2
        status, data, _ = self.api("GET", f"/api/context?time_ms={mid}&x={ocx}&y={ocy}")
        self.assertEqual(status, 200)
        self.assertTrue(any(o["id"] == "ov-1" for o in data["data"]["active"]["overlays"]))
        self.assertTrue(any(h["kind"] == "overlay" and h["id"] == "ov-1" for h in data["data"]["point"]["hits"]))
        # Unforced collision over captions -> 409 with details.
        status, data, _ = self.api("POST", "/api/overlays", {
            "text": "OVERLAP", "slot": "bottom-center", "start_ms": 500, "end_ms": 1500,
        })
        self.assertEqual(status, 409)
        self.assertEqual(data["error"]["code"], "conflict")
        self.assertTrue(data["error"]["details"]["collisions"])
        # Forced add succeeds as ov-2.
        status, data, _ = self.api("POST", "/api/overlays", {
            "text": "OVERLAP", "slot": "bottom-center", "start_ms": 500, "end_ms": 1500, "force": True,
        })
        self.assertEqual(status, 201)
        self.assertEqual(data["data"]["overlay"]["id"], "ov-2")
        # PATCH into a colliding box -> 409; with force -> 200.
        status, data, _ = self.api("PATCH", "/api/overlays/ov-2", {
            "start_ms": 500, "end_ms": 1500, "box": {"x": 300, "y": 380, "w": 360, "h": 90},
        })
        # box 380..470 is inside the caption band (caption box top ~336) -> collision
        self.assertEqual(status, 409, data)
        self.assertEqual(data["error"]["code"], "conflict")
        status, data, _ = self.api("PATCH", "/api/overlays/ov-2", {
            "box": {"x": 300, "y": 380, "w": 360, "h": 90}, "force": True,
        })
        self.assertEqual(status, 200)
        self.assertEqual(data["data"]["overlay"]["box"], {"x": 300, "y": 380, "w": 360, "h": 90})
        self.assertIsNone(data["data"]["overlay"]["slot"])
        # Re-slot to top-left; retext and retime by seconds.
        status, data, _ = self.api("PATCH", "/api/overlays/ov-2", {"slot": "top-left", "text": "NEW"})
        self.assertEqual(status, 200)
        self.assertEqual(data["data"]["overlay"]["box"]["x"], 64)
        self.assertEqual(data["data"]["overlay"]["text"], "NEW")
        # Validation errors.
        status, data, _ = self.api("POST", "/api/overlays", {"text": "bad", "slot": "nowhere", "start_ms": 100, "end_ms": 200})
        self.assertEqual(status, 400)
        status, data, _ = self.api("POST", "/api/overlays", {"text": "bad"})
        self.assertEqual(status, 400)
        status, data, _ = self.api("PATCH", "/api/overlays/ov-1", {"slot": "nowhere"})
        self.assertEqual(status, 400)
        status, data, _ = self.api("PATCH", "/api/overlays/ov-99", {"text": "x"})
        self.assertEqual(status, 404)
        self.assertEqual(data["error"]["code"], "overlay_not_found")
        # Delete.
        status, data, _ = self.api("DELETE", "/api/overlays/ov-2")
        self.assertEqual(status, 200)
        self.assertEqual(data["data"]["removed"], "ov-2")
        status, data, _ = self.api("DELETE", "/api/overlays/ov-2")
        self.assertEqual(status, 404)

    # -- checks, apply, undo, still ---------------------------------------
    def test_check_apply_undo_and_still_route(self):
        status, data, _ = self.api("POST", "/api/check", {})
        self.assertEqual(status, 200)
        self.assertEqual(data["command"], "check")
        self.assertEqual(data["data"]["summary"]["error"], 0)
        # Apply is idempotent when nothing changed.
        status, data, _ = self.api("POST", "/api/apply", {})
        self.assertEqual(status, 200)
        self.assertEqual(data["data"]["files"], [])
        # Edit caption, then undo through the API restores the old text.
        status, data, _ = self.api("PATCH", "/api/captions/c1", {"text": "Temporary edit"})
        self.assertEqual(status, 200)
        status, data, _ = self.api("POST", "/api/undo", {})
        self.assertEqual(status, 200)
        self.assertEqual(data["command"], "undo")
        self.assertTrue(data["data"]["undone"].startswith("r"))
        self.assertNotEqual(data["data"]["state"]["captions"]["cues"][0]["text"], "Temporary edit")
        # Still route delegates to cmd_frame; mock it to keep the test tool-free.
        captured = {}

        def fake_frame(project, time_ms, out_path, zoom=None):
            captured["time_ms"] = time_ms
            captured["zoom"] = zoom
            from pathlib import Path
            Path(out_path).parent.mkdir(parents=True, exist_ok=True)
            with open(out_path, "wb") as fh:
                fh.write(PNG_1X1)
            return {"time_ms": int(time_ms), "path": str(out_path), "width": 1, "height": 1}

        with mock.patch.object(operations, "cmd_frame", side_effect=fake_frame):
            status, data, _ = self.api("POST", "/api/still", {"time": "1.25", "zoom": 2})
        self.assertEqual(status, 200, data)
        self.assertEqual(captured["time_ms"], 1250)
        self.assertEqual(captured["zoom"], 2)
        self.assertTrue(data["data"]["data_url"].startswith("data:image/png;base64,"))
        self.assertIn("cache/stills", data["data"]["path"].replace("\\", "/"))
        status, data, _ = self.api("POST", "/api/still", {})
        self.assertEqual(status, 400)
        # Unknown routes and bad bodies produce JSON envelopes, not HTML.
        status, data, _ = self.api("GET", "/api/nope")
        self.assertEqual(status, 404)
        self.assertFalse(data["ok"])
        self.assertEqual(data["error"]["code"], "not_found")
        status, data, _ = self.api("POST", "/api/nope", {})
        self.assertEqual(status, 404)
        status, data, _ = self.api("PATCH", "/api/nope", {})
        self.assertEqual(status, 404)
        status, data, _ = self.api("DELETE", "/api/nope")
        self.assertEqual(status, 404)
        status, data, _ = self.api("POST", "/api/annotations", raw_body=b"{not json")
        self.assertEqual(status, 400)
        self.assertEqual(data["error"]["code"], "input_error")
        status, data, _ = self.api("POST", "/api/annotations", raw_body=b"[]")
        self.assertEqual(status, 400)

    def test_project_snapshot_shape(self):
        from cutline import __version__
        snap = project_snapshot(self.project)
        self.assertEqual(snap["server"]["version"], __version__)
        self.assertEqual(snap["project"]["name"], "server")
        self.assertIn("words", snap["transcript"])
        self.assertGreater(len(snap["revisions"]), 0)
        self.assertEqual(snap["revisions"][-1]["action"], "captions build")


if __name__ == "__main__":
    unittest.main()
