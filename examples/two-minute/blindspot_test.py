#!/usr/bin/env python3
"""Blind-spot self-test on a temp copy of the 2-minute piece.

It never renders video and never edits the example piece: everything runs on a
fresh temporary copy that is deleted at the end.

Pass 1  Raw piece: the tool must find the real defects without hints.
Pass 2  Fix the piece with CLI commands, then inject four defect classes
        (1-frame black flash, out-of-sync voiceover anchor/caption, overlapping
        caption, abrupt cut) and confirm each one is found, fixed, and clean
        when re-inspected at the exact millisecond window.
Pass 3  Final gates: sync check, check, handoff (with visual gate), and an
        exact-millisecond human annotation round trip.

Run with:  python3 examples/two-minute/blindspot_test.py
"""

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
CUTLINE_ROOT = HERE.parents[1]
BIN = CUTLINE_ROOT / "bin" / "cutline"
SRC_PIECE = HERE / "piece"
ENV = {**os.environ, "CHROME_PATH": os.environ.get("CHROME_PATH", "/usr/bin/chromium")}

S2, S3, S4, S5 = 17974, 41524, 69466, 95106
PASSED = []


def check(name, cond, detail=""):
    if not cond:
        raise AssertionError(f"{name}: {detail}")
    PASSED.append(name)
    print(f"  [PASS] {name}" + (f" — {detail}" if detail else ""))


def run_cli(piece, *args, timeout=600):
    proc = subprocess.run(
        [str(BIN), *args, "--json"], cwd=str(piece), env=ENV, text=True, capture_output=True, timeout=timeout,
    )
    payload = {}
    out = proc.stdout.strip()
    if out:
        try:
            payload = json.loads(out)
        except json.JSONDecodeError:
            payload = {"_raw": out}
    return proc.returncode, payload, proc.stderr.strip()


def issues_of(payload):
    data = payload.get("data") or {}
    return data.get("issues") or []


def main():
    started = time.time()
    with tempfile.TemporaryDirectory(prefix="cutline-blindspot-") as td:
        piece = Path(td) / "piece"
        shutil.copytree(SRC_PIECE, piece, symlinks=True)
        # Start from a clean sidecar state for derived reports.
        for rel in (".cutline/visual.json", ".cutline/beats.json", ".cutline/issues.json"):
            target = piece / rel
            if target.exists():
                target.unlink()
        shutil.rmtree(piece / ".hyperframes", ignore_errors=True)
        cache = piece / ".cutline" / "cache"
        if cache.is_dir():
            for child in cache.iterdir():
                if child.name != ".gitignore":
                    if child.is_dir():
                        shutil.rmtree(child, ignore_errors=True)
                    else:
                        child.unlink()
        annotations = piece / ".cutline" / "annotations.json"
        if annotations.exists():
            annotations.unlink()

        print("PASS 1 — Detect real defects in the raw 2-minute piece (no hints)")
        code, payload, err = run_cli(piece, "beats", "extract")
        check("beats extract works offline", code == 0 and payload["data"]["count"] > 0,
              f"{payload.get('data', {}).get('count')} onsets, {payload.get('data', {}).get('tempo_bpm')} bpm")
        code, payload, _ = run_cli(piece, "sync", "check")
        check("raw sync baseline is clean", code == 0 and payload["data"]["summary"]["ok"],
              str(payload["data"]["summary"]))

        code, payload, _ = run_cli(piece, "visual", "check")
        raw = payload["data"]
        raw_keys = {(i["code"], i.get("time_ms")) for i in raw["issues"]}
        check("visual check flags the raw piece", code == 1 and raw["ok"] is False,
              f"{len(raw['issues'])} issue(s) over {raw['frames_captured']} stills")
        for expected_code, expected_ms in (
            ("blank_frames", S2), ("abrupt_transition", S3), ("blank_frames", S4), ("blank_frames", S5),
        ):
            check(f"raw {expected_code} at {expected_ms} ms detected", (expected_code, expected_ms) in raw_keys,
                  str(sorted(raw_keys)))
        codes = {code_name for code_name, _ in raw_keys}
        check("no false-positive layout issues in the raw piece",
              "text_overlap" not in codes and "element_clipped" not in codes, str(sorted(codes)))
        s3_cut = next((c["at_ms"] for c in raw["cuts"] if c.get("incoming") == "s3"), S3)
        for cut in raw["cuts"]:
            check(f"cut {cut.get('outgoing')}->{cut.get('incoming')} inspected at {cut['at_ms']} ms",
                  cut.get("frames"), f"jump {cut.get('jump')}, flash {cut.get('flash_frames')}")

        print("PASS 1 — Fix the piece with millisecond commands")
        for scene in ("s2", "s3", "s4", "s5"):
            code, payload, err = run_cli(piece, "transition", "add", scene, "--kind", "fade", "--duration", "0.5")
            check(f"fade transition added at {scene}", code == 0, err)
        code, payload, err = run_cli(piece, "animate", "overlay:ov-3", "--preset", "fade-up", "--in-ms", "300", "--out-ms", "200")
        check("overlay ov-3 animated (fade-up 300/200 ms)", code == 0 and payload["data"]["animation"]["preset"] == "fade-up", err)
        code, payload, err = run_cli(piece, "visual", "check")
        clean = payload["data"]
        check("clean piece passes visual check", code == 0 and clean["ok"] and clean["summary"]["total"] == 0,
              f"{clean['frames_captured']} stills, {clean['summary']}")
        check("clean piece passes sync check", run_cli(piece, "sync", "check")[0] == 0)
        code, payload, _ = run_cli(piece, "at", "52.7")
        info = payload["data"]
        check("inspect answers what is on screen, what is said, and which code line",
              info.get("sentence") and info.get("nearest_beat") and info.get("refs"),
              f"sentence={bool(info.get('sentence'))} beat={bool(info.get('nearest_beat'))} refs={len(info.get('refs') or [])}")

        clean_html = (piece / "index.html").read_bytes()
        clean_state = (piece / ".cutline" / "state.json").read_bytes()
        clean_text = clean_html.decode("utf-8")

        print("PASS 2 — Inject defects and confirm the tool finds each one")

        # 1) One-frame black flash at the s2 -> s3 cut.
        flash_html = clean_text.replace(
            "</body>",
            '<div id="defect-flash" style="position:fixed;inset:0;background:#000;opacity:0;visibility:hidden;z-index:2147483600"></div>\n</body>',
            1,
        )
        anchor = "window.__timelines.main = tl;"
        flash_html = flash_html.replace(
            anchor,
            f'const DEFECT_FLASH_AT = {s3_cut / 1000:.3f};\n'
            f'tl.set("#defect-flash", {{ autoAlpha: 1 }}, DEFECT_FLASH_AT);\n'
            f'tl.set("#defect-flash", {{ autoAlpha: 0 }}, DEFECT_FLASH_AT + 0.025);\n{anchor}',
            1,
        )
        (piece / "index.html").write_bytes(flash_html.encode("utf-8"))
        code, payload, _ = run_cli(piece, "visual", "check", "--at", f"{s3_cut / 1000:.3f}")
        flashes = [i for i in issues_of(payload) if i["code"] == "flash_frame"]
        check("1-frame black flash detected at exact cut", code == 1 and any(i.get("time_ms") == s3_cut for i in flashes),
              str([(i["code"], i.get("time_ms"), i.get("metrics", {}).get("tone")) for i in issues_of(payload)]))
        (piece / "index.html").write_bytes(clean_html)
        code, payload, _ = run_cli(piece, "visual", "check", "--at", f"{s3_cut / 1000:.3f}")
        check("flash fixed: exact cut window passes again", code == 0 and not issues_of(payload), str(issues_of(payload)))

        # 2) Out-of-sync voiceover: overlay anchor drift +350 ms and a caption shifted +380 ms.
        state = json.loads(clean_state)
        ov3 = next(o for o in state["overlays"] if o["id"] == "ov-3")
        ov3["start_ms"] += 350
        ov3["end_ms"] += 350
        cues = state["captions"]["cues"]
        drifted_cue = None
        for i, cue in enumerate(cues):
            nxt = cues[i + 1]["start_ms"] if i + 1 < len(cues) else 119520
            if nxt - cue["end_ms"] >= 450:
                cue["start_ms"] += 380
                cue["end_ms"] += 380
                drifted_cue = cue["id"]
                break
        check("found a caption with room to drift", drifted_cue is not None, drifted_cue or "none")
        (piece / ".cutline" / "state.json").write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")
        code, payload, _ = run_cli(piece, "sync", "check")
        checks = payload["data"]["checks"]
        drift = [c for c in checks if not c["ok"] and c["code"] in ("anchor_drift", "caption_drift")]
        drift_codes = {c["code"] for c in drift}
        check("out-of-sync voiceover anchor and caption detected",
              code == 1 and {"anchor_drift", "caption_drift"} <= drift_codes, str(sorted(drift_codes)))
        anchor_drift = next(c for c in drift if c["code"] == "anchor_drift")
        check("anchor drift reports the exact millisecond delta",
              anchor_drift["delta_ms"] == 350 and anchor_drift["target_overlay"] == "ov-3",
              f"{anchor_drift['message']}")
        code, payload, _ = run_cli(piece, "check")
        check_issues = payload["data"]["issues"]
        check("check reports drift as errors", code == 1 and {"anchor_drift", "caption_drift"} <= {i["code"] for i in check_issues})
        (piece / ".cutline" / "state.json").write_bytes(clean_state)
        code, payload, _ = run_cli(piece, "sync", "check")
        check("drift fixed: sync check passes", code == 0, str(payload["data"]["summary"]))

        # 3) Overlapping caption: move managed captions to the top over the s4 heading.
        overlap_state = json.loads(clean_state)
        s4_cue = next(c for c in overlap_state["captions"]["cues"] if 69466 <= c["start_ms"] < 95106 and c["end_ms"] - c["start_ms"] >= 800)
        t_overlap = max(s4_cue["start_ms"] + 300, 69466 + 800)
        check("chosen overlap frame sits inside the caption and scene s4",
              s4_cue["start_ms"] <= t_overlap < s4_cue["end_ms"], f"{t_overlap} ms in {s4_cue['id']}")
        overlap_html = clean_text.replace(
            "</head>",
            '<style id="defect-caption">#cutline-layer .cl-caption{top:84px !important;}</style>\n</head>',
            1,
        )
        (piece / "index.html").write_bytes(overlap_html.encode("utf-8"))
        code, payload, _ = run_cli(piece, "visual", "check", "--at", f"{t_overlap / 1000:.3f}")
        overlaps = [i for i in issues_of(payload) if i["code"] == "text_overlap"
                    and any(str(s).startswith("#cutline-layer") for s in (i.get("items") or []))]
        check("overlapping caption detected on the real frame", code == 1 and overlaps,
              str([(i["code"], i.get("time_ms"), i.get("items"), i.get("box")) for i in issues_of(payload)]))
        (piece / "index.html").write_bytes(clean_html)
        code, payload, _ = run_cli(piece, "visual", "check", "--at", f"{t_overlap / 1000:.3f}")
        check("overlap fixed: exact frame window passes again", code == 0 and not issues_of(payload), str(issues_of(payload)))

        # 4) Abrupt transition: remove the fade at the s2 -> s3 cut.
        code, payload, _ = run_cli(piece, "transition", "list")
        tr_s3 = next(t["id"] for t in payload["data"]["transitions"] if t["at_ms"] == s3_cut)
        code, payload, err = run_cli(piece, "transition", "remove", tr_s3)
        check(f"removed transition {tr_s3} at s3 cut", code == 0, err)
        code, payload, _ = run_cli(piece, "visual", "check", "--at", f"{s3_cut / 1000:.3f}")
        abrupt = [i for i in issues_of(payload) if i["code"] == "abrupt_transition"]
        check("abrupt cut detected with no transition", code == 1 and any(i.get("time_ms") == s3_cut for i in abrupt),
              str([(i["code"], i.get("time_ms"), i.get("metrics")) for i in issues_of(payload)]))
        code, payload, err = run_cli(piece, "transition", "add", "s3", "--kind", "fade", "--duration", "0.5")
        check("fade added back at s3", code == 0, err)
        code, payload, _ = run_cli(piece, "visual", "check", "--at", f"{s3_cut / 1000:.3f}")
        check("abrupt cut fixed: exact cut window passes again", code == 0 and not issues_of(payload), str(issues_of(payload)))

        print("PASS 2 — Millisecond edit: snap the cut to the nearest spoken word")
        code, payload, err = run_cli(piece, "align", "scene:s3", "--to-nearest-word")
        aligned = payload["data"]
        check("cut aligned to nearest word", code == 0 and aligned["changed"] and aligned["to_ms"] != s3_cut,
              f"{aligned.get('from_ms')} -> {aligned.get('to_ms')} ms from '{aligned.get('resolved', {}).get('text')}', "
              f"{len(aligned.get('shifted_animations') or [])} animations shifted")
        new_cut = aligned["to_ms"]
        check("transition followed the moved cut",
              any(t["at_ms"] == new_cut and t["scene"] == "s3" for t in run_cli(piece, "transition", "list")[1]["data"]["transitions"]))
        code, payload, _ = run_cli(piece, "at", f"{new_cut / 1000:.3f}")
        check("inspect at new cut shows s3 and the active fade",
              payload["data"]["active"]["scenes"] and payload["data"]["active_transitions"],
              f"scenes={[s['id'] for s in payload['data']['active']['scenes']]} transition={payload['data']['active_transitions']}")
        code, payload, _ = run_cli(piece, "visual", "check", "--at", f"{new_cut / 1000:.3f}")
        check("moved cut stays visually clean", code == 0 and not issues_of(payload), str(issues_of(payload)))
        code, payload, _ = run_cli(piece, "sync", "check")
        check("moved cut stays in sync", code == 0, str(payload["data"]["summary"]))

        print("PASS 3 — Final gates and human annotation round trip")
        code, payload, _ = run_cli(piece, "check")
        check("final check passes with zero errors/warnings",
              code == 0 and payload["data"]["ok"] and payload["data"]["summary"]["error"] == 0
              and payload["data"]["summary"]["warning"] == 0, str(payload["data"]["summary"]))
        code, payload, _ = run_cli(piece, "handoff", timeout=900)
        handoff = payload["data"]
        check("handoff is READY and includes the visual gate",
              code == 0 and handoff["ready"] and handoff.get("visual", {}).get("summary", {}).get("total") == 0,
              f"stills={handoff.get('visual', {}).get('frames_captured')} issues={handoff.get('visual', {}).get('summary')}")

        # Human annotation path: exact milliseconds, context, markdown export.
        py = CUTLINE_ROOT / ".venv" / "bin" / "python"
        python = str(py) if py.is_file() else sys.executable
        code_str = r'''
import json, sys
sys.path.insert(0, sys.argv[2])
from cutline.project import Project
from cutline import annotations as ann_mod
p = Project.find(sys.argv[1])
res = ann_mod.create_annotation(p, {
    "time_ms": 52237,
    "shape": {"kind": "rect", "x": 118, "y": 100, "w": 240, "h": 60},
    "note": "Blind-spot: human marks the frame at exact ms",
})
a = res["annotation"]
assert a["time_ms"] == 52237 and a["requested_time_ms"] == 52237, a
assert a["frame"] == int((52237 * 30 / 1000) + 0.5), a["frame"]
assert a["context"]["at_ms"] == 52237, a["context"]
assert a["context"]["scenes"] and a["context"].get("sentence"), a["context"]
md = ann_mod.export_markdown(p, p.load_annotations())
assert "52237 ms" in md and "00:52.237" in md, md
print(json.dumps({"id": a["id"], "time_ms": a["time_ms"], "frame": a["frame"],
                  "sentence": a["context"]["sentence"], "point_hits": a["context"]["point_hits"]}))
'''
        proc = subprocess.run(
            [python, "-c", code_str, str(piece), str(CUTLINE_ROOT)],
            env={**ENV, "PYTHONPATH": str(CUTLINE_ROOT)}, text=True, capture_output=True, timeout=120,
        )
        check("human annotation keeps exact 52237 ms with context", proc.returncode == 0,
              (proc.stdout.strip() or proc.stderr.strip())[-300:])
        code, payload, _ = run_cli(piece, "notes", "list")
        saved = payload["data"]["annotations"]
        check("notes list exposes the exact annotation timestamp",
              code == 0 and saved and saved[0]["time_ms"] == 52237, str(saved[0]["time_ms"] if saved else None))
        code, payload, _ = run_cli(piece, "notes", "export", "--format", "md")
        md = payload["data"]["content"]
        check("markdown export shows exact milliseconds", "52237 ms" in md and "00:52.237" in md)

        print()
        print(f"BLIND-SPOT TEST PASSED — {len(PASSED)} checks in {time.time() - started:.1f}s")
        print("  Pass 1: raw defects found without hints (3 blank runs, 1 abrupt cut); fixed piece is clean.")
        print("  Pass 2: injected 1-frame flash, drift, overlapping caption, and abrupt cut were each found and re-checked.")
        print("  Pass 3: final check + handoff READY; annotation saved at exact 52237 ms.")
        return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except AssertionError as exc:
        print(f"\nBLIND-SPOT TEST FAILED: {exc}", file=sys.stderr)
        sys.exit(1)
    except subprocess.TimeoutExpired as exc:
        print(f"\nBLIND-SPOT TEST TIMEOUT: {exc}", file=sys.stderr)
        sys.exit(2)
