---
name: cutline-gaming
description: Edit raw gameplay into a short-form gaming video with Cutline — cuts, lighting, music, sound effects, captions — and keep everything in sync at millisecond precision. Use for any gaming/gameplay edit: funny moments, montages, POV memes, BedWars / Bloxd / Minecraft / Fortnite / Roblox clips, TikTok / Shorts / Reels. Asks the creator where to cut, where to add lighting and which sound effects to place, then builds, checks and renders the edit.
version: 1.0
source: references/bedwars-montage.md, references/bloxd-cinematic.md, references/pov-meme.md
default_fps: 60
default_canvas: 1080x1920
sfx_lag_frames: 1
beat_tolerance_ms: 80
fade_out_default: 0.96
blur_in_default_ms: 180
---

# Cutline Gaming

Turns raw gameplay into the creator's short-form style: beat-synced cuts, teal or
cinematic lighting, fade-to-black shots, impact flashes, meme / POV text, music
with ducking, and frame-accurate sound effects. The skill was built from three
reference edits — a BedWars fade-to-black montage, a Bloxd cinematic montage
with a red glitch intro, and a POV teammate meme compilation. Read the matching
reference before editing in that style.

## Hard rules

1. **Ask before you choose.** Never guess where to cut, which lighting to use,
   which sound effect goes where, or what the caption says. Detect candidates
   first (`gaming scan`, `gaming transcribe`, `gaming find`), then ask the
   creator with exact timestamps and propose a default for each answer.
2. **Everything is anchored.** Clips are source ranges (`--in` / `--out` in
   source time). Lighting, SFX and text anchor to source time (`--at-src`), a
   clip (`--at-clip` / `--clip`), timeline time (`--at`) or a music beat
   (`--at-beat`). Source anchors move automatically when cuts change — never
   hard-code a timeline time for something that belongs to an action.
3. **SFX land on the action.** `gaming sfx add` trims the sound so its first
   transient sits at 0 and schedules it one frame *after* the anchor (17 ms at
   60 fps, 33 ms at 30 fps). Do not nudge an SFX by ear; change its anchor or
   `--offset-ms`. `gaming sync check` / `cutline sync check` proves the lag.
4. **Music-driven edits cut on beats.** Set the music first (tempo + beat grid
   are analyzed on import), snap the setup clip with `gaming clip snap`, then
   add montage shots with `--fit-beats N`. `gaming rhythm` shows how far every
   cut is from a beat; aim for 0 ms (tolerance 80 ms).
5. **Look before handoff.** `gaming check` + `cutline visual check` +
   `gaming contact-sheet` must be clean and the stills must actually look right.
   Never render while editing. `gaming render` is the last step, after the
   creator approves the stills or the cut.
6. **Keep the audio the story needs.** Voice-chat / POV clips keep game audio
   (`--audio on`, `pov` template) and duck the music under lines. Music-driven
   montages mute game audio (`bedwars` template does this) and let the track and
   SFX carry the beat.

## Workflow

### 1. Create the piece

```sh
CUTLINE="cutline"      # installed command; or "./bin/cutline" inside the Cutline repo

"$CUTLINE" gaming new ~/edits/bedwars-stacked \
  --video ~/Videos/bedwars_raw.mp4 \
  --music ~/Music/phonk_track.mp3 \
  --template bedwars \
  --aspect 9:16 --fps 60
```

- `--template bedwars` — teal grade, 60 fps, game audio muted, montage clips
  default to a fade-to-black. Use for music-driven edits like the BedWars short.
- `--template cinematic` — bloom/teal-orange grade, game audio kept, beat sync.
  Use for look-driven montages like the Bloxd edit.
- `--template pov` — clean look, game audio kept, beat sync off. Use for POV
  meme compilations with a persistent top caption.
- No template — subtle `vivid` grade, game audio kept.
- `--aspect` accepts `9:16` (1080x1920), `3:4` (1080x1440), `4:5`, `1:1`,
  `16:9`, or an exact size like `1080x1424`. The raw footage is center-cropped
  to cover the canvas.

### 2. Look and listen first (before asking anything)

```sh
"$CUTLINE" gaming scan --json          # writes .cutline/scan/sheet.png + cuts, motion peaks, onsets, pauses
"$CUTLINE" gaming transcribe --json    # word-timed transcript of the raw audio (source time)
"$CUTLINE" gaming find "stacked"       # where a line is spoken + where it lands in the current cut
```

Open the contact sheet image (`sheet.path`) and read it: the tiles are
row-major and `sheet.times_ms[i]` is tile *i*'s timestamp. Use the scan's
`video.cuts`, `video.motion_spikes` and `audio.onsets` as candidate moments for
the funny/impressive action, and `transcript.sentences` for spoken lines. The
goal is to arrive at the interview with real timestamps, not questions.

### 3. Interview the creator

Run `"$CUTLINE" gaming brief --json` for the canonical question list, then ask
in your own words — one topic at a time, with what you already found. Do not
skip a topic; if the creator already answered it in their request, confirm your
mapping instead of asking again.

| # | Topic | What to ask | What it becomes |
|---|-------|-------------|-----------------|
| 1 | **Story** | What happens, who is playing (names), what is the funny/impressive beat? | clip selection, punch text, SFX choice |
| 2 | **Cuts** | Where should the short start and end? Which moments become shots? Hard cuts on action, cuts on the beat, or fade-to-black montage? | `gaming clip add/set/split`, `--fit-beats`, `--fade-out` |
| 3 | **Lighting** | Overall look (teal / cinematic / vivid)? Where should it darken, flash, spotlight, tint or bloom? | `gaming look set`, `--blur-in-ms`, `gaming fx add` |
| 4 | **Sound effects** | Which SFX, and at which exact moment? E.g. "bruh" right after Clyde dies, boom on the cut, scratch on the freeze. Does he have the files or should you fetch them? | `gaming sfx add --name/--file/--url ... --at-src ...` |
| 5 | **Music** | Which track, how loud, where does it duck under voice, where is the drop? | `gaming music set`, `gaming music duck add` |
| 6 | **Text** | POV caption? Meme punch word? Speaker labels? Red glitch intro title? | `gaming text add --style pov/meme/label/glitch/subtitle` |
| 7 | **Format** | 9:16, 3:4, 16:9, 60 fps? Confirm the canvas. | `gaming new --aspect --fps` (already set, confirm) |

Save the answers in the plan so the next session has them:

```sh
"$CUTLINE" gaming brief --set story="Shadow says 'I'm stacked, let's push'; Clyde jumps off and dies instantly." \
  --set cast="Shadow:me,Clyde:friend" --set notes="Creator wants 'bruh' 1 frame after Clyde dies; boom on the jump cut; teal fade-to-black montage."
```

**Example — the BedWars short.** The creator says: *"Shadow says 'I'm stacked,
let's push' and Clyde just jumps and dies. Add the 'bruh' sound effect there,
with lighting and music."* A good interview sounds like:

> "I found 'I'm stacked, let's push' at 0:00.0–0:02.0 in the raw clip, and a big
> motion spike at 0:03.4 where the player leaves the island. Should the setup
> run 0:00–0:03.5 at the chest wall, then fade to black? For the montage, I'd
> cut on every beat (~0.6 s at 100 BPM) with each shot fading to black: jump
> close-up, tiny fall in the sky, look-up from the base, falling close-ups, cut
> to black. For lighting: teal grade + fade-to-black on every montage shot +
> white flash on the first cut. For SFX: a sub boom on every cut and 'bruh'
> one frame after Clyde dies — do you have a bruh file, or should I download
> one? Music: should the track run loud from 0:00 with the drop on the first
> montage cut at 0:03.77?"

Map the answers to commands in this order: **music → clips → look → lighting →
text → sfx → ducks**. Re-read the plan after every few commands.

### 4. Build the edit

```sh
# Music first: tempo + beat grid are analyzed and stored (.cutline/music-beats.json)
"$CUTLINE" gaming music set --file ~/Music/track.mp3 --gain 0.85 --fade-out-ms 600
"$CUTLINE" gaming rhythm                      # tempo, beats, cut-vs-beat deltas

# Clips are source ranges. --fit-beats N sets the speed so the shot lasts N beats.
"$CUTLINE" gaming clip remove c1               # drop the placeholder clip
"$CUTLINE" gaming clip add --in 0 --out 3.5 --label "stacked at base"
"$CUTLINE" gaming clip snap c1                 # land the first cut on a beat
"$CUTLINE" gaming clip add --in 3.6 --out 4.3 --fit-beats 1 --blur-in-ms 180 --label "jump"
"$CUTLINE" gaming clip add --in 5.2 --out 5.9 --fit-beats 1 --blur-in-ms 120 --label "fall"
"$CUTLINE" gaming clip add --in 6.1 --out 6.8 --fit-beats 1 --label "splat"

# Look: one clip or all
"$CUTLINE" gaming look set all --preset teal --intensity 1.0
"$CUTLINE" gaming clip set c2 --fade-out 0.96 --fade-ease in     # whole-shot dip to black
"$CUTLINE" gaming clip set c3 --fade-out 0.96 --fade-start-ms 250 # fade only the last 250 ms

# Lighting and camera effects (anchored to source time or a clip)
"$CUTLINE" gaming fx add flash  --at-src 3.6 --opacity 0.9 --decay-ms 320
"$CUTLINE" gaming fx add zoom   --clip c2 --scale 1.12 --mode hold
"$CUTLINE" gaming fx add shake  --at-clip c4 --amp 18 --duration-ms 280
"$CUTLINE" gaming fx add tint   --at-src 6.1 --duration-ms 700 --color "#ff2b2b" --opacity 0.3
"$CUTLINE" gaming fx add vignette --at 0 --strength 0.35
"$CUTLINE" gaming fx add pulse  --at 0 --duration-ms 9000 --opacity 0.14

# Text
"$CUTLINE" gaming text add --text "BRUH" --style meme --at-src 6.13 --duration-ms 1100
"$CUTLINE" gaming text add --text "POV: That one Bloxd.io teammate" --style pov --duration-ms 32000
"$CUTLINE" gaming text add --text "WELCOME TO MY DARK SIDE" --style glitch --at 2.4 --word-ms 420

# Sound effects: built-in pack, your own file, or a URL. Transient auto-aligned.
"$CUTLINE" gaming sfx add --name boom --at-src 3.6
"$CUTLINE" gaming sfx add --name bruh --file ~/sfx/bruh.mp3 --at-src 6.13
"$CUTLINE" gaming sfx add --name whoosh --url "https://example.com/whoosh.mp3" --at-src 5.2

# Duck the music under a voice line
"$CUTLINE" gaming music duck add --at-src 0.0 --amount 0.35 --hold-ms 1800
```

Every edit command rebuilds `index.html` and prints the resolved timeline. Add
`--no-build` to batch several changes, then run `"$CUTLINE" gaming build` once.

### 5. Inspect and refine

```sh
"$CUTLINE" gaming check --json        # plan, files, sync, beat alignment, build freshness
"$CUTLINE" gaming plan                # readable timeline: clips, fx, sfx, text, music
"$CUTLINE" gaming rhythm              # cut vs beat deltas
"$CUTLINE" gaming contact-sheet --fps 3   # stills across the cut (open the jpg)
"$CUTLINE" check --json       # includes gaming checks + managed layer
"$CUTLINE" sync check         # per-SFX transient proof + cut-on-beat checks
"$CUTLINE" visual check       # text overlap / clipping on the stills (hard cuts and dips are allowed)
"$CUTLINE" at 4.25            # what is on screen / which scene at a time
"$CUTLINE" serve              # browser inspector: the creator circles defects, notes come back in ms
```

Common fixes:

| Check says | Fix |
|---|---|
| `gaming_cut_off_beat` | `gaming clip snap <id>` or change the previous clip's `--fit-beats` |
| `gaming_sfx_unsynced` / `gaming_build_stale` | `gaming build` (or re-add the SFX) |
| `gaming_sfx_range` | Anchor inside the cut, or shorten the clip |
| `gaming_music_hot` | Lower `--gain` (≈0.35 under game audio) or add a duck |
| `gaming_music_fade` | `gaming music set --file ... --fade-out-ms 600` |
| `text_overlap` from visual check | Move the label/POV caption (for example `--position bottom-left`), shorten duration, or drop one |
| `gaming_fx_range` | Anchor the effect inside the cut or shorten its duration |

### 6. Render

```sh
"$CUTLINE" gaming render --draft                  # fast look check
"$CUTLINE" gaming render -o ~/edits/bedwars.mp4   # handoff gate → HyperFrames render → -14 LUFS audio
```

`gaming render` refuses to render until the handoff gate is clean, renders with
HyperFrames, normalizes the mix to about −14 LUFS (peak ≤ −1.5 dBTP) and writes
`.cutline/render.json` with duration, size and measured audio levels. Show the
creator the contact sheet or draft first; render the final after approval.

## Which style is this edit?

| Reference | Length / canvas | Signature | Read |
|---|---|---|---|
| **BedWars montage** | 9.1 s · 1080x1424 · 60 fps | setup shot at the chest wall → fade to black → 7 beat-cut shots, each bright at the cut and dimming to black before the next; teal grade; sub booms on cuts; no text | `references/bedwars-montage.md` |
| **Bloxd cinematic** | 14.2 s · 1080x1920 · 60 fps | black screen + red glitch title words ("CROSS MY HEART … WELCOME TO MY DARK SIDE") → bloom/teal-orange montage on ~120 BPM beats with zoom-blur cut-ins and a white flash hit | `references/bloxd-cinematic.md` |
| **POV teammate meme** | 32.5 s · 1080x1920 · 60 fps | persistent top caption ("POV: That one Bloxd.io teammate"), 5–6 funny clips joined by static 0.53 s color-bar cards, raw game audio with voice lines, clean look | `references/pov-meme.md` |

The move vocabulary (cut on action, beat cut, fade-to-black shot, blur-in,
zoom punch, impact flash, fail dim + spotlight, red/gold tint, beat pulse,
glitch-bar card, CRT intro, POV caption, meme word, speaker label) with exact
timings is in `references/gaming-edit-grammar.md`. Grade presets and lighting
recipes are in `references/lighting-recipes.md`. The built-in SFX pack and how
to get meme sounds like "bruh" are in `references/sfx-library.md`.

## Sound effect alignment

- Built-in pack: `vine-boom` (`boom`), `impact`, `boom-short`, `whoosh`,
  `record-scratch` (`scratch`), `sad-trombone` (`trombone`), `fail`, `ding`,
  `pop`, `riser`, `glitch`. Run `gaming sfx-pack` to list them.
- Own files: `gaming sfx add --file path.mp3 --slug bruh --at-src 6.13`.
  Non-MP3 files are converted; the leading silence is trimmed automatically so
  the first transient becomes the hit point.
- Web files: `gaming sfx add --url https://... --slug bruh --at-src 6.13`
  downloads and aligns in one step. Verify the URL is a direct audio link.
- The transient lands `--offset-ms` after the anchor; default is one frame
  (17 ms at 60 fps). `--offset-ms 0` lands exactly on the frame; use +17…+34 ms
  for the "picture first, sound one frame later" feel.
- If a file starts with a long riser or quiet lead-in, check `onset_ms` in
  `gaming sfx list`; use `--duration-ms` to cap a long tail.

## Rules for the agent

- Ask the creator before making creative choices; confirm detected timestamps.
- Keep edits small and rebuild often; `gaming plan` is the truth.
- Do not hand-edit `.cutline/gaming.json` unless a command cannot do it; if you
  do, run `gaming build` and `gaming check`.
- Do not run `gaming render` before the creator approves the cut.
- Report what you checked and what you did not check (for example "stills
  checked at 12 points; audio measured at −14.6 LUFS; not listened to").
- The browser inspector (`cutline serve`) works on gaming pieces too: the
  creator can pause, circle a defect and send the exact millisecond back.
