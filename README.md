# Cutline

Agent-first video editor for short-form video. It inspects a composition at
millisecond precision, finds defects from still frames and timing data, applies
small edits, and re-checks the exact time window — without rendering video.

Cutline ships with a **gaming pipeline** (`cutline gaming ...`) and a
`cutline-gaming` skill pack that turns raw gameplay into a beat-synced, lit,
sound-designed short: BedWars fade-to-black montages, Bloxd cinematic bloom
edits, and POV teammate memes. The skill tells the AI agent to **ask before it
chooses** — where to cut, which lighting to use, which sound effect goes where,
and what the text says — then builds, checks and renders the edit in sync.

## What you get

- **Gaming edits** — source-range clips on a timeline, beat-synced cuts
  (`--fit-beats`), teal / cinematic / POV looks, fade-to-black shots, blur-in,
  zoom punch, impact flash, dim, spotlight, tint, pulse, camera shake, glitch
  bars, CRT intro, meme / POV / glitch / label / subtitle text, music with
  ducking, and frame-accurate sound effects.
- **Built-in CC0 sound pack** — 11 synthesized sounds (`vine-boom` / `boom`,
  `impact`, `boom-short`, `whoosh`, `record-scratch`, `sad-trombone`, `fail`,
  `ding`, `pop`, `riser`, `glitch`). Your own SFX files and direct URLs work
  too; the first transient is trimmed and aligned automatically so the hit
  lands one frame after the action.
- **A real interview step** — `gaming scan`, `gaming transcribe` and
  `gaming find` detect real timestamps first; `gaming brief` gives the agent
  the question list so it asks the creator instead of guessing.
- **Proof before render** — `gaming check`, `sync check`, `visual check`
  (still frames only: text overlap / clipping), `gaming contact-sheet` and the
  `handoff` gate. `gaming render` refuses to run until the gate is clean, then
  normalizes audio to about −14 LUFS.
- **General Cutline tools** — word-level transcripts, beats, `at <time>`,
  `cut`, `align`, transitions, overlays, captions, browser inspector (`serve`),
  human notes in milliseconds, revisions with `undo`.

## Install

Requirements: Python 3.10+, `ffmpeg` and `ffprobe` on PATH, Node.js 20+ (for
the HyperFrames engine), and Chrome / Chromium (or Playwright Chromium).

Linux / macOS:

```sh
./install.sh
```

Windows (PowerShell):

```powershell
powershell -ExecutionPolicy Bypass -File .\install.ps1
```

The installers create `.venv`, install Cutline in editable mode, install
HyperFrames from `package.json`, and run `cutline doctor`.

Manual install:

```sh
python3 -m venv .venv
.venv/bin/pip install -e .            # .venv\Scripts\pip on Windows
npm install --no-audit --no-fund      # HyperFrames engine (optional but needed for stills/render)
./bin/cutline doctor                  # bin\cutline.cmd on Windows
```

Local speech-to-text (`gaming transcribe`) is optional:
`.venv/bin/pip install -e ".[transcribe]"`.

After install, `cutline` is on PATH inside the venv, or run `./bin/cutline`
from the repo (`.\bin\cutline.cmd` on Windows).

## Quick start: gaming edit

```sh
CUTLINE="./bin/cutline"      # or `cutline` after `pip install -e .`

# 1. Scaffold a piece from raw gameplay (+ music; beats are analyzed on import)
"$CUTLINE" gaming new ~/edits/bedwars-stacked \
  --video ~/Videos/bedwars_raw.mp4 --music ~/Music/phonk_100bpm.mp3 \
  --template bedwars --aspect 3:4 --fps 60

# 2. Look and listen before asking the creator anything
"$CUTLINE" gaming scan --json          # contact sheet + motion/cut/audio candidates
"$CUTLINE" gaming transcribe --json    # word-timed transcript (if there is speech)
"$CUTLINE" gaming brief --json         # question list + detected timestamps

# 3. Build: music -> clips -> look -> lighting -> text -> SFX -> ducks
"$CUTLINE" gaming clip remove c1
"$CUTLINE" gaming clip add --in 0 --out 3.5 --label "stacked at base"
"$CUTLINE" gaming clip snap c1                       # first cut lands on a beat
"$CUTLINE" gaming clip add --in 3.6 --out 4.25 --fit-beats 1 --blur-in-ms 180 --label "jump"
"$CUTLINE" gaming clip add --in 5.2 --out 5.85 --fit-beats 1 --blur-in-ms 120 --label "fall"
"$CUTLINE" gaming look set all --preset teal --intensity 1.0
"$CUTLINE" gaming fx add flash --at-clip c2 --opacity 0.9 --decay-ms 320
"$CUTLINE" gaming fx add shake --at-clip c3 --amp 16 --duration-ms 260
"$CUTLINE" gaming sfx add --name boom-short --at-clip c2
"$CUTLINE" gaming sfx add --name boom-short --at-clip c3
"$CUTLINE" gaming text add --text "BRUH" --style meme --at-src 6.13 --duration-ms 1100
"$CUTLINE" gaming sfx add --name bruh --file ~/sfx/bruh.mp3 --at-src 6.13

# 4. Check, look at stills, then render
"$CUTLINE" gaming check
"$CUTLINE" sync check
"$CUTLINE" visual check
"$CUTLINE" gaming contact-sheet --fps 3
"$CUTLINE" gaming render -o ~/edits/bedwars-final.mp4
```

Templates: `--template bedwars` (teal grade, game audio muted, montage shots
fade to black), `--template cinematic` (bloom / teal-orange grade, game audio
kept, beat sync), `--template pov` (clean look, game audio kept, beat sync off).
Read `skills/cutline-gaming/SKILL.md` for the full command reference, interview
table, fix table, and SFX alignment rules.

### Try the shipped demo

```sh
.venv/bin/python examples/gaming-demo/make_demo.py            # synthetic gameplay -> full edit + checks
.venv/bin/python examples/gaming-demo/make_demo.py --render   # also render the 60 fps MP4
```

It generates a blocky 9:16 "gameplay" clip and a 100 BPM track with numpy, then
runs the whole gaming pipeline into `examples/gaming-demo/out/`.

## Using the skill with an AI agent

Copy `skills/cutline-gaming/` into your agent's skills folder (for example
`.claude/skills/` or `.agents/skills/`) or point the agent at
`skills/cutline-gaming/SKILL.md`. Give the agent the raw clip; it reads the
skill, runs `gaming new/scan/brief`, asks the creator where to cut, which
lighting to use and where each sound effect goes, then builds, checks and
renders. `gaming new` also copies the skill (and the SFX pack) into every piece
so the piece is self-contained.

An AI agent that opens the repo also finds `AGENTS.md` at the root. It says to
run the installer, read `skills/cutline-gaming/SKILL.md`, ask the creator before
choosing, check the edit, and render only after approval.

Skill pack contents:

| File | What it covers |
|---|---|
| `SKILL.md` | Workflow, hard rules, command examples, fix table |
| `tokens.json` | Grades, FX defaults, text styles, timing, audio targets |
| `rubric.md` | Pass/fail self-audit + vision checklist (V1–V12) |
| `references/bedwars-montage.md` | 9.1 s teal fade-to-black beat montage (100 BPM, 60 fps) |
| `references/bloxd-cinematic.md` | 14.2 s red glitch intro + bloom montage (120 BPM) |
| `references/pov-meme.md` | 32.5 s POV caption + colour-bar cards + voice lines |
| `references/gaming-edit-grammar.md` | Move vocabulary with exact timings and commands |
| `references/lighting-recipes.md` | Grade presets and lighting recipes |
| `references/sfx-library.md` | Built-in pack, where to get meme sounds, placement rules |
| `sfx/` | 11 synthesized CC0 sounds + `sfx-pack.json` |

`skills/cutline-retention/` is a second skill for the talking-head retention
style (see its `SKILL.md`).

## General Cutline commands

Run from a piece folder (a folder with `index.html` and `.cutline/`), or pass
`-p <piece>`.

| Command | What it does |
|---|---|
| `doctor` | Checks ffmpeg, HyperFrames, Chromium, Python deps, and the current piece. |
| `init` / `adopt` | Creates or adopts the `.cutline/` sidecar for a composition. |
| `transcribe` / `transcript` | Word-level transcript (cached in `.cutline/transcript.json`). |
| `beats extract [audio]` / `beats list` | Onsets, tempo, speech segments, pauses (`beats.json`). |
| `at <time>` / `find <text>` | What is active at a time / when a phrase is spoken. |
| `check [--visual]` | Collisions, safe area, readability, sync, markers, still frames. |
| `visual check` | Captures stills and reports flash, blank frames, abrupt/broken transitions, text overlap, clipping. |
| `sync check` | Audio, captions, cuts vs beats/sentences, SFX lag, gaming checks. |
| `cut <scene> --to-ms <ms>` | Move a scene cut (scene tags, switches, animations, transition follow). |
| `transition add/list/update/remove` | Managed transitions at scene starts. |
| `animate` / `shift` / `align` | Animate or move overlays/captions/scenes; snap to words/beats. |
| `apply` / `frame --at <time>` | Rebuild the managed layer / capture one still PNG. |
| `serve` / `serve stop` | Browser inspector: pause, circle a defect, send exact milliseconds back. |
| `notes list` / `notes export` | Human annotations with exact milliseconds. |
| `history` / `undo` | Revisions and hash-guarded undo. |
| `handoff` | Runs the gates and prints the exact render command (does not render). |

Every command prints short human text or JSON with `--json`. Errors are
explicit; a failed gate exits non-zero.

## Project layout

```
cutline/
  bin/cutline            launcher (bash; bin/cutline.cmd on Windows)
  cutline/               Python core + browser inspector (web/) + adapters/
  skills/cutline-gaming/ gaming skill pack, references, CC0 SFX
  skills/cutline-retention/  retention skill pack
  tools/make_sfx_pack.py regenerate the CC0 SFX pack
  docs/                  agent workflow + blind-spot test record
  examples/              two-minute piece + gaming-demo generator
  tests/                 unit + browser E2E tests
```

A gaming piece looks like this:

```
my-short/
  index.html             generated HyperFrames composition (rebuilt by `gaming build`)
  .cutline/
    gaming.json          the plan: clips, fx, sfx, text, music, brief (source of truth)
    music-beats.json     tempo, beat grid, strong onsets
    render.json          last render report (duration, size, audio levels)
    contact-sheet.jpg    last contact sheet
  assets/                raw footage, pre-cut clips, aligned SFX, music, fonts
  skills/cutline-gaming/ copy of the skill + SFX pack
```

## Tests

```sh
PYTHONPATH=. .venv/bin/python -m unittest discover -s tests -v
# pytest also works: .venv/bin/pip install pytest && PYTHONPATH=. .venv/bin/python -m pytest -q
```

`tests/test_gaming.py` covers the gaming pipeline (tokens, SFX onset alignment
and tamper detection, beat grid and snap, template defaults, build/check, text
styles). `tests/test_browser.py` skips cleanly if Node, Chromium, or
puppeteer-core is missing.

## License

MIT — see `LICENSE`. Third-party notes are in `THIRD_PARTY.md`.
