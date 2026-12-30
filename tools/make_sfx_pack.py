#!/usr/bin/env python3
"""Generate the built-in Cutline gaming SFX pack (deterministic, offline).

Every sound is synthesized from scratch with numpy and encoded to MP3 with
ffmpeg, so the pack is license-clean and reproducible.

Usage:
    python tools/make_sfx_pack.py [--out skills/cutline-gaming/sfx]
"""

import argparse
import json
import subprocess
import sys
import tempfile
import wave
import zlib
from pathlib import Path

import numpy as np

SR = 44100
RNG_SEED = 20261230


def _t(dur):
    return np.arange(int(round(SR * dur))) / SR


def _env_exp(t, attack=0.004, decay=6.0):
    a = np.clip(t / max(attack, 1e-4), 0, 1)
    return a * np.exp(-t * decay)


def _sweep_sine(t, f0, f1, dur):
    # exponential frequency sweep
    k = np.log(max(f1, 1.0) / max(f0, 1.0))
    phase = 2 * np.pi * f0 * dur / k * (np.exp(k * t / dur) - 1)
    return np.sin(phase)


def _lowpass(x, cutoff_hz):
    # one-pole lowpass, vectorised via cumulative filter approximation
    a = np.exp(-2 * np.pi * cutoff_hz / SR)
    y = np.empty_like(x)
    acc = 0.0
    for i, v in enumerate(x):
        acc = (1 - a) * v + a * acc
        y[i] = acc
    return y


def _normalize(x, peak=0.92):
    m = float(np.max(np.abs(x))) or 1.0
    return x / m * peak


def _fade_edges(x, ms=4.0):
    n = int(SR * ms / 1000)
    if n * 2 >= len(x):
        return x
    x = x.copy()
    ramp = np.linspace(0, 1, n)
    x[:n] *= ramp
    x[-n:] *= ramp[::-1]
    return x


def _stereo(x, width=0.0, delay_ms=0.0):
    if width <= 0 and delay_ms <= 0:
        return np.stack([x, x], axis=1)
    d = int(SR * delay_ms / 1000)
    right = np.concatenate([np.zeros(d), x[: len(x) - d]]) if d else x
    left = x * (1 - width * 0.5)
    right = right * (1 - width * 0.5)
    return np.stack([left, right], axis=1)


def vine_boom(rng):
    dur = 1.35
    t = _t(dur)
    body = _sweep_sine(t, 150, 38, dur) * _env_exp(t, 0.006, 3.6)
    sub = np.sin(2 * np.pi * 42 * t) * _env_exp(t, 0.02, 2.2) * 0.8
    noise = rng.normal(0, 1, len(t)) * _env_exp(t, 0.002, 28) * 0.55
    click = np.sin(2 * np.pi * 1800 * t) * _env_exp(t, 0.0005, 90) * 0.35
    x = np.tanh(1.7 * (body + sub + noise + click))
    x = _lowpass(x, 9000)
    return _fade_edges(_normalize(x), 6)


def impact(rng):
    dur = 0.55
    t = _t(dur)
    thud = _sweep_sine(t, 210, 55, dur) * _env_exp(t, 0.003, 13)
    crack = rng.normal(0, 1, len(t)) * _env_exp(t, 0.001, 45) * 0.7
    ring = np.sin(2 * np.pi * 520 * t) * _env_exp(t, 0.001, 24) * 0.25
    x = np.tanh(1.5 * (thud + crack + ring))
    return _fade_edges(_normalize(x), 4)


def whoosh(rng):
    dur = 0.62
    t = _t(dur)
    noise = rng.normal(0, 1, len(t))
    # time-varying lowpass by crossfading two filtered versions
    dark = _lowpass(noise, 500)
    bright = noise - _lowpass(noise, 3500)
    u = t / dur
    shape = np.sin(np.pi * np.clip(u, 0, 1)) ** 1.6
    sweep = dark * (1 - u) + bright * u
    x = sweep * shape * 0.9
    return _fade_edges(_normalize(x, 0.8), 8)


def record_scratch(rng):
    dur = 0.5
    t = _t(dur)
    # pitch-wobbling saw + scratch noise
    f = 220 + 140 * np.sin(2 * np.pi * 9 * t) * np.exp(-t * 2.5) + 120 * np.exp(-t * 9)
    phase = 2 * np.pi * np.cumsum(f) / SR
    saw = 2 * ((phase / (2 * np.pi)) % 1.0) - 1
    noise = rng.normal(0, 1, len(t))
    env = np.clip(np.sin(np.pi * t / dur) * 1.4, 0, 1) * (0.55 + 0.45 * np.sin(2 * np.pi * 17 * t) ** 2)
    x = (saw * 0.65 + noise * 0.5) * env
    x = _lowpass(x, 5200)
    return _fade_edges(_normalize(x, 0.85), 5)


def _note(freq, dur, shape="saw"):
    t = _t(dur)
    vib = 1 + 0.012 * np.sin(2 * np.pi * 5.5 * t) * np.clip(t / 0.12, 0, 1)
    phase = 2 * np.pi * np.cumsum(freq * vib) / SR
    if shape == "saw":
        x = 2 * ((phase / (2 * np.pi)) % 1.0) - 1
    elif shape == "square":
        x = np.sign(np.sin(phase))
    else:
        x = np.sin(phase)
    env = np.clip(t / 0.02, 0, 1) * np.exp(-np.clip(t - dur * 0.55, 0, None) * 9)
    return x * env


def sad_trombone(rng):
    notes = [(233.1, 0.34), (220.0, 0.34), (207.7, 0.34), (185.0, 0.82)]
    chunks = []
    for i, (f, d) in enumerate(notes):
        n = _note(f, d, "saw")
        if i == 3:
            # long fall-off "wahhh" with pitch droop
            t = _t(d)
            droop = 1 - 0.11 * (t / d) ** 1.5
            phase = 2 * np.pi * np.cumsum(f * droop * (1 + 0.02 * np.sin(2 * np.pi * 5 * t))) / SR
            n = (2 * ((phase / (2 * np.pi)) % 1.0) - 1) * np.clip(t / 0.02, 0, 1) * np.exp(-np.clip(t - 0.45, 0, None) * 6)
        chunks.append(n)
    x = np.concatenate(chunks)
    x = _lowpass(x, 1800)
    x = _lowpass(x, 2400)
    return _fade_edges(_normalize(x, 0.85), 10)


def fail(rng):
    # short two-note "wah-wah" fail sting
    a = _note(196.0, 0.22, "square")
    b = _note(155.6, 0.5, "square")
    x = np.concatenate([a, b])
    x = _lowpass(_lowpass(x, 1100), 1600)
    return _fade_edges(_normalize(x, 0.8), 8)


def ding(rng):
    dur = 0.95
    t = _t(dur)
    partials = [(880, 0.55, 7.0), (1320, 0.3, 9.0), (1760, 0.22, 12.0), (2640, 0.12, 16.0)]
    x = sum(a * np.sin(2 * np.pi * f * t) * np.exp(-t * d) for f, a, d in partials)
    x *= np.clip(t / 0.002, 0, 1)
    return _fade_edges(_normalize(x, 0.7), 6)


def pop(rng):
    dur = 0.16
    t = _t(dur)
    f = 520 + 620 * (t / dur)
    x = _sweep_sine(t, 520, 1100, dur) * _env_exp(t, 0.002, 26)
    x += rng.normal(0, 1, len(t)) * _env_exp(t, 0.0008, 70) * 0.2
    return _fade_edges(_normalize(x, 0.75), 3)


def riser(rng):
    dur = 1.25
    t = _t(dur)
    u = t / dur
    noise = rng.normal(0, 1, len(t))
    hp = noise - _lowpass(noise, 800)
    sweep = _sweep_sine(t, 180, 1250, dur) * 0.35
    x = (hp * 0.55 + sweep) * (u ** 2.2)
    return _fade_edges(_normalize(x, 0.85), 4)


def glitch(rng):
    dur = 0.42
    t = _t(dur)
    x = np.zeros(len(t))
    pos = 0
    while pos < len(t):
        step = int(SR * rng.uniform(0.018, 0.045))
        freq = rng.choice([110, 220, 440, 880, 1760, 3520])
        seg = np.sign(np.sin(2 * np.pi * freq * t[:step]))
        if rng.random() < 0.4:
            seg = rng.normal(0, 0.6, step)
        x[pos:pos + step] = seg[: max(0, min(step, len(t) - pos))]
        pos += step
    x = np.round(x * 6) / 6  # bitcrush
    x *= np.clip(t / 0.004, 0, 1) * np.clip((dur - t) / 0.03, 0, 1)
    return _fade_edges(_normalize(x, 0.7), 3)


def boom_short(rng):
    dur = 0.4
    t = _t(dur)
    x = _sweep_sine(t, 190, 50, dur) * _env_exp(t, 0.003, 11)
    x += rng.normal(0, 1, len(t)) * _env_exp(t, 0.001, 40) * 0.5
    return _fade_edges(_normalize(np.tanh(1.6 * x), 0.9), 4)


BUILDERS = {
    "vine-boom": (vine_boom, "heavy sub-bass boom; the classic 'vine boom' hit on a reveal, cut or punchline", ["boom", "vine-boom", "sub", "punchline"]),
    "impact": (impact, "tight punchy thud for hits, kills, landings and hard cuts", ["hit", "impact", "thud", "cut"]),
    "boom-short": (boom_short, "short low boom for beat hits without the long tail", ["boom", "beat", "hit"]),
    "whoosh": (whoosh, "fast air sweep for whip pans, speed ramps and transitions", ["whoosh", "transition", "swoosh"]),
    "record-scratch": (record_scratch, "record scratch for 'wait, what?' freeze moments", ["scratch", "record-scratch", "stop"]),
    "sad-trombone": (sad_trombone, "descending 'wah wah wah wahhh' for a fail", ["trombone", "sad-trombone", "fail"]),
    "fail": (fail, "short two-note fail sting", ["fail", "wah-wah"]),
    "ding": (ding, "bright bell ding for a good reveal or correct play", ["ding", "bell", "win"]),
    "pop": (pop, "tiny pop for text / badge landings", ["pop", "text", "ui"]),
    "riser": (riser, "rising noise riser into a drop or payoff", ["riser", "build", "drop"]),
    "glitch": (glitch, "digital glitch stutter for glitch transitions and CRT intros", ["glitch", "crt", "static"]),
}

ALIASES = {
    "boom": "vine-boom",
    "vineboom": "vine-boom",
    "vine_boom": "vine-boom",
    "hit": "impact",
    "thud": "impact",
    "swoosh": "whoosh",
    "scratch": "record-scratch",
    "trombone": "sad-trombone",
    "wah": "sad-trombone",
    "bell": "ding",
    "win": "ding",
    "build": "riser",
    "crt": "glitch",
    "static": "glitch",
}


def write_wav(path, stereo):
    data = np.clip(stereo, -1, 1)
    pcm = (data * 32767.0).astype(np.int16)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes(pcm.tobytes())


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(Path(__file__).resolve().parents[1] / "skills" / "cutline-gaming" / "sfx"))
    args = ap.parse_args()
    out = Path(args.out).resolve()
    out.mkdir(parents=True, exist_ok=True)
    manifest = []
    with tempfile.TemporaryDirectory() as td:
        for name, (builder, mood, tags) in BUILDERS.items():
            rng = np.random.default_rng(RNG_SEED + zlib.crc32(name.encode()) % 100000)
            mono = builder(rng)
            stereo = _stereo(mono, width=0.12, delay_ms=3.0)
            wav_path = Path(td) / f"{name}.wav"
            mp3_path = out / f"{name}.mp3"
            write_wav(wav_path, stereo)
            subprocess.run(
                ["ffmpeg", "-y", "-i", str(wav_path), "-c:a", "libmp3lame", "-q:a", "3", "-ar", str(SR), str(mp3_path)],
                check=True, capture_output=True,
            )
            dur_ms = int(round(len(mono) / SR * 1000))
            manifest.append({
                "name": name, "file": f"{name}.mp3", "duration_ms": dur_ms,
                "mood": mood, "tags": tags,
            })
            print(f"{name:14s} {dur_ms:5d} ms  {mp3_path.stat().st_size // 1024:4d} KB")
    pack = {
        "name": "cutline-gaming-sfx",
        "version": 1,
        "license": "CC0-1.0 (synthesized for Cutline; no third-party samples)",
        "aliases": ALIASES,
        "sounds": manifest,
    }
    (out / "sfx-pack.json").write_text(json.dumps(pack, indent=2) + "\n", encoding="utf-8")
    print(f"Wrote {len(manifest)} sounds to {out}")


if __name__ == "__main__":
    sys.exit(main())
