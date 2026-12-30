"""Shared fixtures for Cutline tests (stdlib unittest only)."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import wave
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from cutline.project import Project, create_project  # noqa: E402

PYTHON = sys.executable
BIN = ROOT / "bin" / "cutline"

INDEX_HTML = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8" />
<title>Test Piece</title>
<style>
html,body{margin:0;width:960px;height:540px;overflow:hidden;background:#f0eee6;color:#141413;font-family:sans-serif}
#root{position:relative;width:960px;height:540px;overflow:hidden}
.scene{position:absolute;inset:0;padding:60px}
h1{font-size:64px;margin:0}
#dot{position:absolute;left:100px;top:280px;width:60px;height:60px;background:#d97757;border-radius:50%}
audio{display:none}
</style>
</head>
<body>
<div id="root" data-composition-id="main" data-start="0" data-duration="8" data-width="960" data-height="540" data-fps="30">
  <section class="scene" data-scene="one" data-start="0" data-end="4" data-label="Opening">
    <h1>Hello from Cutline.</h1>
  </section>
  <section class="scene" data-scene="two" data-start="4" data-end="8" data-label="Closing">
    <h1>That was the second scene.</h1>
  </section>
  <div id="dot"></div>
  <audio id="vo" src="./assets/vo.wav" data-start="0" data-duration="8" data-track-index="0"></audio>
</div>
<script src="./vendor/gsap.min.js"></script>
<script>
window.__timelines = window.__timelines || {};
const tl = gsap.timeline({ paused: true });
tl.fromTo("#dot", { x: 0 }, { x: 520, duration: 8, ease: "none" }, 0);
window.__timelines.main = tl;
</script>
</body>
</html>
"""

TIMING_JSON = {
    "audio_duration": 8.0,
    "paragraphs": [
        {"start": 0.3, "end": 3.7, "text": "Hello from Cutline, this is the opening scene."},
        {"start": 4.2, "end": 7.7, "text": "That was the second scene and we are done."},
    ],
}

SCRIPT_TXT = "Hello from Cutline, this is the opening scene. That was the second scene and we are done.\n"

# Minimal GSAP-compatible timeline used only when no real gsap.min.js is available
# locally. Supports timeline({paused}), fromTo/to/set, pause, seek, time.
GSAP_SHIM = r"""
(function () {
  function parse(targets) {
    if (typeof targets === 'string') return Array.prototype.slice.call(document.querySelectorAll(targets));
    if (Array.isArray(targets)) return targets;
    return targets ? [targets] : [];
  }
  function applyTween(tw, progress) {
    parse(tw.targets).forEach(function (el) {
      var val = tw.from + (tw.to - tw.from) * progress;
      if (tw.prop === 'x') el.style.transform = 'translateX(' + val + 'px)';
      else if (tw.prop === 'opacity') el.style.opacity = String(val);
    });
  }
  function Timeline(opts) {
    this._tweens = [];
    this._time = 0;
    this._paused = !!(opts && opts.paused);
  }
  Timeline.prototype.fromTo = function (targets, from, to, pos) {
    var key = Object.keys(to).filter(function (k) { return k !== 'duration' && k !== 'ease'; })[0] || 'opacity';
    this._tweens.push({ targets: targets, from: Number(from[key]) || 0, to: Number(to[key]) || 0,
      start: Number(pos) || 0, duration: Number(to.duration) || 0, prop: key, ease: to.ease });
    return this;
  };
  Timeline.prototype.to = function (targets, to, pos) {
    return this.fromTo(targets, {}, to, pos);
  };
  Timeline.prototype.set = function (targets, vars, pos) {
    return this.fromTo(targets, vars, vars, pos);
  };
  Timeline.prototype.pause = function () { this._paused = true; return this; };
  Timeline.prototype.play = function () { this._paused = false; return this; };
  Timeline.prototype.time = function () { return this._time; };
  Timeline.prototype.seek = function (t) {
    this._time = Number(t) || 0;
    this._tweens.forEach(function (tw) {
      var p = tw.duration > 0 ? Math.max(0, Math.min(1, (this._time - tw.start) / tw.duration)) : 1;
      applyTween(tw, p);
    }, this);
    return this;
  };
  window.gsap = { timeline: function (opts) { return new Timeline(opts); } };
})();
"""


def _gsap_source():
    content_root = ROOT.parents[1]
    candidates = [
        ROOT / "assets" / "vendor" / "gsap.min.js",
        content_root / "pipeline/engines/experiments/hyperframes/vendor/gsap.min.js",
        content_root / "pipeline/engines/experiments/looks/d/vendor/gsap.min.js",
    ]
    for path in candidates:
        if path.is_file():
            return path.read_text(encoding="utf-8")
    return GSAP_SHIM


def write_wav(path, seconds=8.0, rate=16000):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    frames = int(seconds * rate)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(rate)
        wf.writeframes(b"\x00\x00" * frames)


def make_piece(root, *, with_sidecar=True, duration_attr=None, audio=True, script=True):
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    html = INDEX_HTML
    if duration_attr is not None:
        html = html.replace('data-duration="8"', f'data-duration="{duration_attr}"', 1)
    (root / "index.html").write_text(html, encoding="utf-8")
    (root / "vendor").mkdir(exist_ok=True)
    # Real local GSAP when present (so browser tests exercise a real paused
    # timeline); a small API-compatible shim keeps the suite portable.
    (root / "vendor" / "gsap.min.js").write_text(_gsap_source(), encoding="utf-8")
    if audio:
        write_wav(root / "assets" / "vo.wav", seconds=8.0)
    (root / "timing.json").write_text(json.dumps(TIMING_JSON), encoding="utf-8")
    if script:
        (root / "script.txt").write_text(SCRIPT_TXT, encoding="utf-8")
    if with_sidecar:
        create_project(root, audio="assets/vo.wav" if audio else None, script="script.txt" if script else None)
    return root


def add_timing_transcript(project):
    from cutline import operations
    return operations.cmd_transcribe(project, engine="timing", timing=str(project.root / "timing.json"))


def build_basic_project(root, *, with_transcript=True, with_captions=True):
    make_piece(root)
    project = Project(root)
    if with_transcript:
        add_timing_transcript(project)
    if with_captions:
        from cutline import operations
        operations.cmd_captions_build(project)
    return project


def run_cli(*args, cwd=None, env=None):
    """Run the CLI as a subprocess, returning (returncode, parsed_json_or_None, stdout, stderr)."""
    full_env = os.environ.copy()
    if env:
        full_env.update(env)
    proc = subprocess.run(
        [str(BIN), *[str(a) for a in args]],
        cwd=str(cwd or ROOT), env=full_env, text=True, capture_output=True, timeout=120,
    )
    parsed = None
    if "--json" in [str(a) for a in args]:
        out = proc.stdout.strip()
        if out:
            try:
                parsed = json.loads(out)
            except json.JSONDecodeError:
                parsed = None
    return proc.returncode, parsed, proc.stdout, proc.stderr


class TempProjectCase(unittest.TestCase):
    """Base class creating a fresh temp directory per test."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="cutline-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def piece(self, name="piece", **kwargs):
        return build_basic_project(self.tmp / name, **kwargs)
