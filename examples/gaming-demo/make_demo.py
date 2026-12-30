#!/usr/bin/env python3
"""Build a complete BedWars-style gaming demo edit from synthetic footage.

Generates a blocky 9:16 "gameplay" clip and a 100 BPM beat track with numpy,
then drives Cutline's gaming pipeline end to end: new -> clips -> beat-synced
montage -> teal grade, fades, flash, zoom, shake, spotlight -> transient-aligned
SFX -> meme text -> checks -> contact sheet -> optional 60 fps render.

Usage:
    python examples/gaming-demo/make_demo.py            # build, check, contact sheet
    python examples/gaming-demo/make_demo.py --render   # also render the 60 fps MP4
    python examples/gaming-demo/make_demo.py --out DIR  # change output folder
"""

import argparse
import json
import shutil
import subprocess
import sys
import wave
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
BIN = ROOT / "bin" / ("cutline.cmd" if sys.platform.startswith("win") else "cutline")

SRC_W, SRC_H = 540, 960
SRC_FPS = 30
SRC_SECONDS = 10.0
OUT_W, OUT_H = 1080, 1920
BPM = 100
BEAT_MS = int(round(60000 / BPM))  # 600 ms


def _rect(frame, x, y, w, h, color):
    x, y, w, h = int(round(x)), int(round(y)), int(round(w)), int(round(h))
    x0, y0 = max(0, x), max(0, y)
    x1, y1 = min(frame.shape[1], x + w), min(frame.shape[0], y + h)
    if x1 > x0 and y1 > y0:
        frame[y0:y1, x0:x1] = color


def _character(frame, x, y, shirt, skin, facing=1, scale=1.0):
    """Tiny blocky player: legs, body, arms, head."""
    s = scale
    leg = (38, 44, 70)
    _rect(frame, x - 11 * s, y + 34 * s, 9 * s, 20 * s, leg)
    _rect(frame, x + 2 * s, y + 34 * s, 9 * s, 20 * s, leg)
    _rect(frame, x - 13 * s, y + 4 * s, 26 * s, 32 * s, shirt)
    _rect(frame, x - (21 * s if facing > 0 else -13 * s), y + 8 * s, 8 * s, 22 * s, skin)
    _rect(frame, x - 11 * s, y - 20 * s, 22 * s, 22 * s, skin)
    _rect(frame, x - 11 * s, y - 24 * s, 22 * s, 8 * s, (30, 26, 34))  # hair / cap


def write_raw_video(path):
    """Render a 10 s synthetic gameplay clip: two players on a floating island,
    one says 'let's push' then jumps off and falls into the void."""
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise SystemExit("ffmpeg not found on PATH")
    cmd = [
        ffmpeg, "-y", "-v", "error",
        "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{SRC_W}x{SRC_H}", "-r", str(SRC_FPS), "-i", "-",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "veryfast", "-crf", "22",
        "-movflags", "+faststart", str(path),
    ]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE)
    yy = np.linspace(0, 1, SRC_H, dtype=np.float32)[:, None, None]
    top = np.array([12, 30, 46], dtype=np.float32)
    bottom = np.array([58, 138, 156], dtype=np.float32)
    sky = (top + (bottom - top) * np.clip(yy / 0.72, 0, 1)).astype(np.uint8)
    sky = np.repeat(sky, SRC_W, axis=1)

    frames = int(SRC_SECONDS * SRC_FPS)
    for f in range(frames):
        t = f / SRC_FPS
        frame = sky.copy()
        sway = 7.0 * np.sin(t * 1.3)

        # drifting "cloud" slabs for background motion
        for i in range(4):
            cx = (t * (14 + 5 * i) + i * 151) % (SRC_W + 120) - 60
            cy = 96 + i * 58 + 4 * np.sin(t * 0.9 + i)
            _rect(frame, cx, cy, 92, 18, (86, 158, 172))
            _rect(frame, cx + 18, cy - 8, 46, 12, (104, 176, 188))

        # floating island: grass top, dirt, stone
        ix, iy, tile = 32 + sway, 620, 28
        cols = 17
        _rect(frame, ix, iy + tile * 3, cols * tile, tile * 3, (70, 72, 84))      # stone
        _rect(frame, ix + 14, iy + tile * 3, (cols - 1) * tile, tile, (58, 60, 72))
        _rect(frame, ix, iy + tile, cols * tile, tile * 2, (108, 72, 46))         # dirt
        for c in range(cols):
            shade = 92 + ((c * 37) % 23)
            _rect(frame, ix + c * tile, iy, tile, tile, (shade, 166, 78))         # grass
            _rect(frame, ix + c * tile, iy + tile - 4, tile, 4, (74, 130, 62))
        # void rim glow under the island
        glow = int(18 + 8 * np.sin(t * 3.0))
        _rect(frame, ix + 30, iy + tile * 6, (cols - 2) * tile, 8, (20, 40 + glow, 56))

        # Shadow (blue) stands near the chests on the left; looks up after 3.2 s
        s_bob = 2.0 * np.sin(t * 3.2)
        _rect(frame, ix + 38, iy - 30, 26, 30, (120, 82, 48))                     # chest
        _character(frame, ix + 96, iy - 34 + s_bob, (54, 104, 220), (232, 190, 150), facing=1)

        # Clyde (red): idle -> walk to edge -> jump -> fall into the void
        if t < 2.4:
            cx, cy, scale = ix + 246, iy - 34 + 2.0 * np.sin(t * 3.0 + 1.0), 1.0
        elif t < 3.2:
            u = (t - 2.4) / 0.8
            cx, cy, scale = ix + 246 + 108 * u, iy - 34 - 5 * abs(np.sin(u * np.pi * 4)), 1.0
            cy += 2.0 * np.sin(t * 3.0)
        elif t < 3.8:
            u = (t - 3.2) / 0.6
            cx = ix + 354 + 34 * u
            cy = iy - 34 - 78 * np.sin(u * np.pi)
            scale = 1.0
        else:
            u = max(0.0, (t - 3.8) / 3.4)
            cx = ix + 388 + 16 * u
            cy = iy - 34 + 520 * (u ** 1.7)
            scale = max(0.35, 1.0 - 0.55 * u)
        if cy < SRC_H + 80:
            _character(frame, cx, cy, (226, 74, 62), (236, 198, 160), facing=1, scale=scale)
            if 3.8 <= t < 7.2:  # falling speed lines
                for k in range(3):
                    ly = cy - 40 - k * 26
                    _rect(frame, cx - 10 + k * 9, ly, 3, 16, (170, 224, 232))

        # subtle vignette-like dark corners so the teal grade has depth
        frame[:70, :] = (frame[:70, :].astype(np.float32) * 0.72).astype(np.uint8)
        frame[-90:, :] = (frame[-90:, :].astype(np.float32) * 0.62).astype(np.uint8)
        proc.stdin.write(frame.tobytes())
    proc.stdin.close()
    if proc.wait() != 0:
        raise SystemExit("ffmpeg failed writing the demo gameplay video")


def write_beat_track(path, seconds=8.0, sr=44100):
    """100 BPM kick/snare track (clear onset every 600 ms), encoded to MP3."""
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise SystemExit("ffmpeg not found on PATH")
    beat = 60.0 / BPM
    n = int(sr * seconds)
    x = np.zeros(n)
    rng = np.random.default_rng(7)

    def add(sig, at):
        i = int(at * sr)
        if i >= n:
            return
        j = min(n, i + len(sig))
        x[i:j] += sig[: j - i]

    for k in range(int(seconds / beat) + 1):
        tt = np.arange(int(sr * 0.22)) / sr
        kick = np.sin(2 * np.pi * (55 + 70 * np.exp(-tt * 30)) * tt) * np.exp(-tt * 14)
        add(kick * 0.9, k * beat)
        if k % 2 == 1:
            tt = np.arange(int(sr * 0.12)) / sr
            snare = rng.normal(0, 1, len(tt)) * np.exp(-tt * 35) * 0.35
            add(snare, k * beat + 0.002)

    x = np.tanh(x * 1.2) * 0.85
    pcm = (np.clip(np.stack([x, x], axis=1), -1, 1) * 32767).astype(np.int16)
    wav = path.with_suffix(".wav")
    with wave.open(str(wav), "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(pcm.tobytes())
    proc = subprocess.run(
        [ffmpeg, "-y", "-v", "error", "-i", str(wav), "-c:a", "libmp3lame", "-b:a", "192k", str(path)],
        capture_output=True, text=True,
    )
    wav.unlink(missing_ok=True)
    if proc.returncode != 0:
        raise SystemExit(f"ffmpeg failed writing the beat track: {proc.stderr[-300:]}")


def cli(*args, expect="ok"):
    """Run a Cutline command. expect='ok' raises on non-zero exit; 'any' returns (code, data)."""
    cmd = [str(BIN), *[str(a) for a in args]]
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if expect == "ok" and proc.returncode != 0:
        sys.stderr.write(proc.stderr or "")
        sys.stderr.write((proc.stdout or "")[-1200:])
        raise SystemExit(f"cutline failed (exit {proc.returncode}): {' '.join(str(a) for a in args[:4])}")
    data = None
    if "--json" in args and proc.stdout.strip():
        try:
            payload = json.loads(proc.stdout)
            data = payload.get("data") if isinstance(payload, dict) else payload
        except json.JSONDecodeError:
            data = None
    return proc.returncode, data


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", default=str(HERE / "out"), help="Output folder (default: examples/gaming-demo/out)")
    ap.add_argument("--render", action="store_true", help="Render the final MP4 with HyperFrames (needs Chromium)")
    ap.add_argument("--keep-assets", action="store_true", help="Reuse existing raw video + beat track in --out/assets")
    args = ap.parse_args()

    out = Path(args.out).expanduser().resolve()
    assets = out / "assets"
    piece = out / "piece"
    final = out / "gaming-demo.mp4"
    assets.mkdir(parents=True, exist_ok=True)
    raw = assets / "demo_gameplay.mp4"
    music = assets / "beat100.mp3"

    if not (args.keep_assets and raw.is_file()):
        print("[1/4] Generating synthetic gameplay footage + 100 BPM track ...")
        write_raw_video(raw)
        write_beat_track(music)
    if piece.exists():
        shutil.rmtree(piece)

    def pcli(*cargs, **kw):
        """Run a command against the demo piece."""
        return cli("-p", piece, *cargs, **kw)

    print("[2/4] Building the BedWars-style edit ...")
    cli("gaming", "new", piece, "--video", raw, "--music", music,
        "--template", "bedwars", "--fps", 60, "--name", "gaming-demo")
    pcli("gaming", "music", "set", "--file", music, "--gain", 0.85, "--fade-out-ms", 400)
    _, rhythm = pcli("gaming", "rhythm", "--json")
    tempo = (rhythm or {}).get("tempo_bpm")
    if tempo is None or abs(float(tempo) - BPM) > 2:
        raise SystemExit(f"beat analysis found {tempo} BPM, expected {BPM}. Use --fit-ms instead of --fit-beats.")
    pcli("gaming", "clip", "remove", "c1")
    pcli("gaming", "clip", "add", "--in", "0", "--out", "2.4", "--label", "stacked at base")
    pcli("gaming", "clip", "snap", "c1")  # 2400 ms -> on the beat at 100 BPM
    pcli("gaming", "clip", "add", "--in", "3.0", "--out", "3.6", "--fit-beats", 1, "--blur-in-ms", 160,
         "--label", "Clyde jumps")
    pcli("gaming", "clip", "add", "--in", "4.2", "--out", "4.8", "--fit-beats", 1, "--blur-in-ms", 120,
         "--label", "over the edge")
    pcli("gaming", "clip", "add", "--in", "5.4", "--out", "6.0", "--fit-beats", 1, "--label", "tiny fall")
    pcli("gaming", "clip", "add", "--in", "6.6", "--out", "7.2", "--fit-beats", 1, "--label", "void")
    pcli("gaming", "look", "set", "all", "--preset", "teal", "--intensity", 1.0)
    pcli("gaming", "fx", "add", "vignette", "--at", "0", "--strength", 0.3)
    pcli("gaming", "fx", "add", "flash", "--at-clip", "c2", "--opacity", 0.85, "--decay-ms", 300)
    pcli("gaming", "fx", "add", "zoom", "--clip", "c2", "--scale", 1.12, "--mode", "punch")
    pcli("gaming", "fx", "add", "shake", "--at-clip", "c4", "--amp", 14, "--duration-ms", 260)
    pcli("gaming", "fx", "add", "spotlight", "--at-clip", "c5", "--duration-ms", 600,
         "--x", 50, "--y", 42, "--radius", 22, "--darkness", 0.75)
    pcli("gaming", "fx", "add", "pulse", "--at", "0", "--duration-ms", "4800", "--opacity", 0.10)
    pcli("gaming", "sfx", "add", "--name", "boom-short", "--at-clip", "c2", "--volume", 0.9)
    pcli("gaming", "sfx", "add", "--name", "boom-short", "--at-clip", "c3", "--volume", 0.9)
    pcli("gaming", "sfx", "add", "--name", "boom-short", "--at-clip", "c4", "--volume", 0.9)
    pcli("gaming", "sfx", "add", "--name", "boom", "--at-clip", "c5", "--volume", 0.85, "--duration-ms", 560)
    pcli("gaming", "text", "add", "--text", "BRUH", "--style", "meme", "--at-clip", "c5", "--duration-ms", 560)
    pcli("gaming", "brief",
         "--set", "story=Shadow says 'I'm stacked, let's push'; Clyde jumps off and dies instantly.",
         "--set", "cast=Shadow:me,Clyde:friend",
         "--set", "notes=BedWars-style teal fade-to-black montage at 100 BPM with boom-short on each cut and BRUH on the fall.")

    print("[3/4] Running gates and contact sheet ...")
    _, plan_data = pcli("gaming", "plan", "--json")
    total_ms = plan_data["total_ms"] if plan_data else None
    _, check_data = pcli("gaming", "check", "--json")
    pcli("sync", "check", "--json")
    pcli("visual", "check", "--json")
    _, handoff_data = pcli("handoff", "--json")
    _, sheet_data = pcli("gaming", "contact-sheet", "--fps", 2, "--json")
    print(f"      plan: {total_ms} ms, {handoff_data.get('gates') if handoff_data else ''}")
    print(f"      issues: {check_data.get('summary') if check_data else 'n/a'}")
    if sheet_data:
        print(f"      contact sheet: {sheet_data.get('path')}")

    report = None
    if args.render:
        print("[4/4] Rendering the 60 fps MP4 (handoff gate -> HyperFrames -> loudness) ...")
        _, report = pcli("gaming", "render", "-o", final, "--json")
        print(f"      rendered: {final}")
        print(f"      canvas: {report.get('canvas')}  duration_ms: {report.get('duration_ms')}  "
              f"size: {report.get('size_bytes')} bytes")
        print(f"      audio: before {report.get('audio_before')} -> after {report.get('audio_after')}")
    else:
        print("[4/4] Skipped render (pass --render to render the MP4).")

    print("Done.")
    print(json.dumps({
        "piece": str(piece),
        "total_ms": total_ms,
        "contact_sheet": (sheet_data or {}).get("path"),
        "render": ({k: report.get(k) for k in ("output", "duration_ms", "canvas", "size_bytes", "audio_after")}
                   if report else None),
    }, indent=2))


if __name__ == "__main__":
    main()
