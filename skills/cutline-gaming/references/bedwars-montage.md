# Reference: BedWars fade-to-black beat montage

Source clip: "Bedwars Edit!" — 9.14 s, 1080x1424 (≈3:4), 60 fps, 4.0 MB.
This is the "Shadow says I'm stacked, let's push → Clyde jumps and dies" short.
Still frames: `frames/bedwars_01_setup.jpg`, `frames/bedwars_02_fall.jpg`,
`frames/bedwars_03_lookup.jpg`.

## What it is

A music-driven montage with **no text overlays**. One setup shot at the base,
then a hard cut to a rapid run of falling shots where **every shot starts
bright at the cut and fades to near-black across its length**, then snaps to the
next bright shot. Teal grade, 60 fps, loud music with sub booms on the cuts.

## Timeline (measured frame-by-frame at 60 fps)

| Time (s) | Shot | What is on screen | Light / look |
|---|---|---|---|
| 0.00–3.50 | 1 `stacked at base` | First-person view of two characters (Shadow left, Clyde right) on a glass platform in front of a chest wall; dark teal sky, green floor; slow camera drift | Teal grade, luma ~62–72, soft vignette |
| 3.50–3.75 | fade | Fade to black over ~15 frames | luma 63 → 0.6 |
| 3.77–4.40 | 2 `jump` | Hard cut in bright; motion-blurred close-up of Clyde jumping (red/white sleeves) against the sky | luma 110 → 13; blur at cut-in |
| 4.42–5.03 | 3 `tiny fall` | Bright cut; tiny character falling in the sky above the island | luma 136 → 1.8 |
| 5.05–5.60 | 4 `base reaction` | Cut to the base: dark-haired character standing by the chests (Shadow watching) | luma 131 → 2.0 |
| 5.62–6.15 | 5 `look up` | First-person looking up at Clyde flying overhead, red/white character in the foreground | luma 136 → 88, cuts on a blurred frame |
| 6.15–6.78 | 6 `fly by` | Blurred red foreground character, Clyde small in the sky; settles sharp | luma 118 → 7.8 |
| 6.78–7.63 | 7 `fall close` | Low-angle close-up of Clyde falling against the teal sky, islands below | luma 148 → 1.9 |
| 7.65–8.30 | 8 `last look` | Another low-angle falling shot | luma 132 → 9.8 |
| 8.30–9.07 | black | Hard cut to black; 0.77 s black tail | luma 0 |

**Shot lengths:** 0.65, 0.63, 0.57, 0.53, 0.63, 0.87, 0.65 s — one beat each at
about **100 BPM** (beat = 0.6 s). Cuts land 0–100 ms after the music beats.

## Audio

- Continuous music at ~100 BPM with a strong sub-bass pulse; a big drop lands at
  3.75 s, exactly on the first montage cut.
- Loud, compressed mix: mean −13.7 dB, peak −5.3 dB. Sub hits/booms land on
  every cut (audio peaks at 3.75, 4.4, 5.0, 5.6, 6.2, 6.8, 7.4, 8.0, 8.6 s).
- No game audio, no voice, no sound-effect gags in this cut — the "bruh" beat
  belongs to the story version; place it one frame after Clyde dies if the
  creator asks for it.

## Look

- Cold cyan/teal cast: mean RGB ≈ (70, 110, 120); sky and shadows pushed teal,
  grass stays green; mild vignette; contrast +18%; grain barely visible.
- Hard cuts only. The "transition" is the fade-to-black *inside* each shot, so
  every cut arrives from near-black into a bright frame — a strobe-like pulse
  on the beat.

## How to recreate it with Cutline

```sh
CUTLINE=...   # path to bin/cutline

"$CUTLINE" gaming new bedwars_short --video raw.mp4 --music track_100bpm.mp3 \
  --template bedwars --aspect 3:4 --fps 60
# template bedwars = teal grade, game audio muted, montage clips fade to black

"$CUTLINE" gaming music set --file track_100bpm.mp3 --gain 0.85 --fade-out-ms 500
"$CUTLINE" gaming rhythm                     # confirm ~100 BPM / 600 ms beat

"$CUTLINE" gaming clip remove c1
"$CUTLINE" gaming clip add --in 0 --out 3.5 --label "stacked at base"
"$CUTLINE" gaming clip snap c1               # put the first cut on a beat (~3.6 s)

# one shot per beat, blur-in at the cut, automatic fade-to-black from the template
"$CUTLINE" gaming clip add --in 3.60 --out 4.25 --fit-beats 1 --blur-in-ms 180 --label "jump"
"$CUTLINE" gaming clip add --in 5.20 --out 5.85 --fit-beats 1 --blur-in-ms 120 --label "tiny fall"
"$CUTLINE" gaming clip add --in 6.10 --out 6.75 --fit-beats 1 --label "base reaction"
"$CUTLINE" gaming clip add --in 7.00 --out 7.65 --fit-beats 1 --blur-in-ms 160 --label "look up"
"$CUTLINE" gaming clip add --in 8.10 --out 8.75 --fit-beats 1 --blur-in-ms 200 --label "fly by"
"$CUTLINE" gaming clip add --in 9.00 --out 9.70 --fit-beats 1 --label "fall close"
"$CUTLINE" gaming clip add --in 10.10 --out 10.75 --fit-beats 1 --label "last look"

"$CUTLINE" gaming look set all --preset teal --intensity 1.0
"$CUTLINE" gaming fx add vignette --at 0 --strength 0.3

# impact flash + boom on the first montage cut, booms on the rest
"$CUTLINE" gaming fx add flash --at-clip c2 --opacity 0.85 --decay-ms 300
"$CUTLINE" gaming sfx add --name boom-short --at-clip c2 --volume 1.0
"$CUTLINE" gaming sfx add --name boom-short --at-clip c3 --volume 0.9
"$CUTLINE" gaming sfx add --name boom-short --at-clip c4 --volume 0.9
"$CUTLINE" gaming sfx add --name boom-short --at-clip c5 --volume 0.9

"$CUTLINE" gaming check
"$CUTLINE" gaming contact-sheet --fps 6
"$CUTLINE" gaming render -o bedwars_short.mp4
```

Notes:

- `--fit-beats 1` changes the shot's playback speed so it lasts exactly one beat
  (0.6 s at 100 BPM); the source span can be any length. `--fit-beats 2` gives a
  1.2 s shot for a slow-motion beat.
- Template `bedwars` adds `fade_out: {to: 0.96, ease: in}` to every clip added
  after the first. Use `--fade-out off` on a clip that should stay bright, or
  `--fade-start-ms 250` to fade only the tail.
- `--blur-in-ms 180` animates the grading blur from 0.85 → 0 so the cut lands
  soft and sharpens in ~0.2 s.
- The reference ends on a hard cut to black; add a short black tail by ending
  the last clip 0.3–0.5 s before the end of the music or simply fade the last
  shot fully to black (`--fade-out 1.0`).

## Variations

- **Story version (with the voice line):** keep game audio on for the setup
  clip (`--audio on`), duck the music under "I'm stacked, let's push", and add
  `"bruh"` one frame after Clyde dies:
  `gaming sfx add --name bruh --file bruh.mp3 --at-src 6.13`.
- **Slower fall:** `gaming clip set c6 --speed 0.5 --fade-out 0.96` (slow-mo
  keeps pitch; pair with `--blur-in-ms 220`).
- **Punch-in on a fall:** `gaming fx add zoom --clip c7 --scale 1.14 --mode hold`.

## Common mistakes

- No fade-to-black on montage shots: the cut stops feeling like a beat pulse.
- Cuts off the beat: run `gaming rhythm` and `gaming clip snap <id>`.
- Music too quiet: the reference is loud (peak ≈ −5 dB); `gaming render`
  normalizes to −14 LUFS, set music `--gain 0.85` for music-only edits.
- Adding captions or labels when the creator did not ask for them.
