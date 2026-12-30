# Reference: POV teammate meme compilation

Source clip: "POV That one friend in Bloxd.io 💀" — 32.50 s, 1080x1920, 60 fps.
Still frames: `frames/pov_01_caption.jpg`, `frames/pov_02_bars.jpg`.

## Structure

- **Persistent top caption** for the whole video, including over the colour-bar
  cards: `POV:` / `That one Bloxd.io` / `teammate 😭` — three lines, centred at
  the top (~120 px from the top), heavy rounded display font, white fill with a
  thick black stroke and drop shadow.
- **5–6 funny clips** joined by **static colour-bar cards** (a vertical
  SMPTE-style test card) held for exactly **0.533 s (32 frames at 60 fps)**:
  - 7.817–8.350 s, 17.283–17.817 s, 26.917–27.450 s, 31.883–32.417 s.
  - Card layout: top 69% = cyan / green / magenta vertical bars; 69–75% =
    magenta / black / cyan; bottom 25% = white / dark purple / black.
  - The caption stays on top of the bars.
- **Raw game audio** with voice lines and silence gaps, no music bed:
  - 0.0–2.0 s: "Okay, I'm stacked. Let's push."
  - 9.6–10.7 s: "I'm gonna slide them."
  - 18.6–20.5 s: "Wait, what does this do?"
  - 25.7 s / 28.2–29.0 s: "Bro, watch this clutch."
  - Low bass/sfx stingers at 4.2–5.4 s, 7.8–8.4 s, 12.0–13.3 s, 30.1 s.
- **Look:** clean / vanilla colours, no teal grade, no vignette, no bloom. The
  humour comes from the clips, the caption and the deadpan colour-bar cards.

## Clip flow (approximate)

| Time (s) | Content |
|---|---|
| 0.00–7.82 | Sky-bridge walk, friend blocks the player in (white block close-up); voice line at 0–2 s |
| 7.82–8.35 | **Colour-bar card** |
| 8.35–17.28 | Falling / sky islands with red trees; "I'm gonna slide them." at 9.6–10.7 s; white block close-up at 16 s |
| 17.28–17.82 | **Colour-bar card** |
| 17.82–26.92 | Yellow brick bridge walk; "Wait, what does this do?"; friend breaks the bridge and the player falls |
| 26.92–27.45 | **Colour-bar card** |
| 27.45–31.88 | Sky island with two players; "Bro, watch this clutch." |
| 31.88–32.42 | **Colour-bar card** (video ends on it) |

## How to recreate it with Cutline

```sh
"$CUTLINE" gaming new pov_teammate --video raw.mp4 --template pov --fps 60
# template pov = clean look, game audio kept, beat sync off

"$CUTLINE" gaming clip remove c1
"$CUTLINE" gaming clip add --in 0 --out 7.28 --label "stacked + push"
# colour-bar card covers the last 0.533 s of the clip, then the next clip starts
"$CUTLINE" gaming fx add glitchbars --at-src 7.28 --duration-ms 533
"$CUTLINE" gaming clip add --in 8.35 --out 16.75 --label "slide attempt"
"$CUTLINE" gaming fx add glitchbars --at-src 16.75 --duration-ms 533
"$CUTLINE" gaming clip add --in 17.82 --out 26.38 --label "what does this do"
"$CUTLINE" gaming fx add glitchbars --at-src 26.38 --duration-ms 533
"$CUTLINE" gaming clip add --in 27.45 --out 31.35 --label "watch this clutch"
"$CUTLINE" gaming fx add glitchbars --at-src 31.35 --duration-ms 533

# persistent POV caption (3 lines, top centre)
"$CUTLINE" gaming text add --text "POV: That one Bloxd.io teammate" \
  --style pov --duration-ms 31883 --max-chars 17

# optional: dialogue subtitles on the spoken lines
"$CUTLINE" gaming text add --text "Okay, I'm stacked. Let's push." --style subtitle \
  --at-src 0.0 --duration-ms 2000

# optional music bed, ducked under the voice lines (gain low: voice is the star)
"$CUTLINE" gaming music set --file light_bed.mp3 --gain 0.25 --fade-out-ms 400
"$CUTLINE" gaming music duck add --at-src 0.0 --amount 0.2 --hold-ms 2000
"$CUTLINE" gaming music duck add --at-src 9.6 --amount 0.2 --hold-ms 1200

"$CUTLINE" gaming check
"$CUTLINE" gaming contact-sheet --fps 1
"$CUTLINE" gaming render -o pov_teammate.mp4
```

Notes:

- The colour-bar card is an **overlay on the tail of a clip** (the last 0.533 s
  before the next clip starts), not a separate clip. Anchor it with `--at-src`
  at `clip_out − 0.533 s` so it follows the clip if you trim it.
- The POV caption sits above the bars (text z-index 60 > bars 40). Keep the
  caption text short enough for 3 lines: `--max-chars 17` wraps
  "POV: That one / Bloxd.io / teammate".
- No colour grade: `--preset clean` (the `pov` template already uses it).
- Game audio stays on for every clip (`--audio on` is the default here). Do not
  add a loud music bed — the voice lines and silence gaps are the comedy.
- `glitchbars` duration default is 533 ms; pass `--duration-ms 533` to be exact.

## Common mistakes

- Grading the footage teal — this style is clean/vanilla.
- Replacing game audio with music — the voice lines carry the story.
- Cutting the caption off during the bars: the caption lasts the full video.
- Using long captions that wrap to 4+ lines and cover the gameplay.
