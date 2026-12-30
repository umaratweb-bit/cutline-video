# Gaming edit grammar: moves, timings and commands

A catalog of the moves seen in the three reference edits and how to build each
one in Cutline. Times are for a 60 fps canvas (one frame = 16.7 ms). Beat length
= `60000 / BPM` ms: 100 BPM → 600 ms, 120 BPM → 500 ms, 140 BPM → 428.6 ms.

## 1. Beat-synced cut

**When:** music-driven montage (BedWars, Bloxd). Not needed for POV voice clips.

```sh
gaming music set --file track.mp3 --gain 0.85    # analyzes tempo + beat grid
gaming rhythm                                    # lists beats and cut-vs-beat deltas
gaming clip add --in 3.6 --out 4.25 --fit-beats 1   # shot lasts exactly 1 beat
gaming clip snap c1                              # move the first cut onto a beat
```

- `--fit-beats 1` = one beat per shot (BedWars: 0.6 s); `--fit-beats 2` = two
  beats (Bloxd: ~1.0 s).
- `--fit-beats` changes playback speed (pitch preserved) — it never trims the
  source range, so you can use any source span.
- Tolerance is 80 ms (`beat_sync.tolerance_ms`). `gaming check` reports
  `gaming_cut_off_beat` as info; `cutline sync check` reports `cut_on_beat`.
- Snap from the first cut forward: each subsequent `--fit-beats` shot inherits
  the grid.

## 2. Fade-to-black shot (the BedWars pulse)

**When:** every montage shot in the BedWars style; optional on fail/reveal beats.

```sh
gaming clip set c2 --fade-out 0.96 --fade-ease in            # whole shot dims
gaming clip set c3 --fade-out 0.96 --fade-start-ms 250       # only the last 250 ms
gaming clip set c2 --fade-out off                            # remove it
```

- `--fade-out` is the overlay opacity at the end (0.96 leaves a hint of image;
  `1.0` is full black).
- Ease `in` (slow then fast, the reference look), `out`, `inOut`, `linear`.
- Template `bedwars` applies `{to: 0.96, ease: in}` to every clip added after
  the first; `--fade-out off` opts a clip out.
- The cut after a faded shot arrives from near-black to a bright frame — that
  is what makes the cut read as a beat pulse.

## 3. Blur-in / focus pull

**When:** cut-ins in the BedWars and Bloxd montages; speed-ramp feel.

```sh
gaming clip add --in 3.6 --out 4.3 --fit-beats 1 --blur-in-ms 180
gaming clip set c2 --blur-in-ms 300
```

- Animates HyperFrames grading blur from 0.85 → 0 over the given ms
  (`--blur-max` is fixed at 0.85; keep the source span short so it sharpens
  before the shot ends).
- Works with or without a grade preset.

## 4. Zoom punch / hold zoom

**When:** punch-in on a hit or reveal (`punch`), or a slow push on a falling /
hero shot (`hold`).

```sh
gaming fx add zoom --clip c2 --scale 1.14 --mode punch --attack-ms 140 --settle-ms 300
gaming fx add zoom --clip c7 --scale 1.10 --mode hold --attack-ms 220
gaming fx add zoom --at-src 5.4 --scale 1.18 --mode punch --x 50 --y 35 --duration-ms 420
```

- `punch`: 1 → scale in `attack_ms`, back to 1 in `settle_ms`.
- `hold`: 1 → scale in `attack_ms` and stays until the clip ends (or the effect
  window ends, then settles back).
- `x`, `y` set `transform-origin` in percent (e.g. `50 35` pushes toward the
  upper centre where a falling character is).
- Zoom and shake on the same clip animate different transform properties
  (scale vs x/y) and can run together.

## 5. Camera shake

**When:** impacts, deaths, landings, a hard "bruh" beat.

```sh
gaming fx add shake --at-clip c4 --amp 18 --duration-ms 280
gaming fx add shake --at-src 6.13 --amp 12 --duration-ms 200
```

- `amplitude` is px on a 1080-wide canvas (scaled with canvas width).
- 8 decaying steps by default; `--param steps=6`, `--param decay=false` to tune.

## 6. Impact flash

**When:** the first cut of a montage, a kill/death, a white flash hit.

```sh
gaming fx add flash --at-clip c2 --opacity 0.85 --decay-ms 300
gaming fx add flash --at-src 10.3 --color "#ffffff" --opacity 0.95 --decay-ms 360
```

- Peaks in 12 ms then decays over `decay_ms`; default blend `screen`.
- Use `--blend normal` with `--color "#ff2b2b"` for a red hit flash.

## 7. Dip / dim / spotlight (fail lighting)

**When:** darken the frame before/after a fail, spotlight the victim, isolate
the reaction.

```sh
# dip: fade an overlay to black across the window
gaming fx add dip --at-src 6.13 --duration-ms 600 --to 0.96 --ease in
# dim: darken then recover
gaming fx add dim --at-src 6.13 --duration-ms 900 --opacity 0.55 --attack-ms 120 --release-ms 220
# spotlight: dark surround with a pool of light at x%,y%
gaming fx add spotlight --at-src 6.13 --duration-ms 1100 --x 52 --y 42 --radius 20 --darkness 0.8
```

- `dip` goes 0 → `to` over the whole window (no release).
- `dim` fades 0 → `opacity` (attack), holds, fades back (release).
- `spotlight` radius is where the pool ends; the darkness reaches full at
  `radius + 30%`.

## 8. Colour tint (fail / clutch / win)

**When:** red wash on a fail, gold on a win, cyan on a clutch, purple for
"dark side".

```sh
gaming fx add tint --at-src 6.13 --duration-ms 700 --color "#ff2b2b" --opacity 0.32 --blend multiply
gaming fx add tint --at-src 9.4  --duration-ms 900 --color "#ffc23d" --opacity 0.28 --blend screen
gaming fx add tint --at-src 12.0 --duration-ms 500 --color "#35c8ff" --opacity 0.25 --blend screen
```

- `multiply` darkens/tints; `screen` brightens; `soft-light` / `overlay` add
  contrast; `color` fully recolours.
- Keep opacity 0.2–0.4 so the gameplay stays readable.

## 9. Vignette and beat pulse

```sh
gaming fx add vignette --at 0 --strength 0.3            # whole cut, static
gaming fx add vignette --at-src 6.13 --duration-ms 900 --strength 0.5   # fades in/out
gaming fx add pulse --at 0 --duration-ms 9000 --opacity 0.14            # pulse on every music beat
gaming fx add pulse --at 0 --duration-ms 5000 --opacity 0.2 --every-ms 600  # fixed interval
```

- `pulse` uses the analyzed music beat grid when available; otherwise
  `--every-ms`.
- Subtle (0.10–0.18) reads as energy; above 0.3 it washes the image out.

## 10. Glitch-bar card (POV reference)

**When:** deadpan "technical difficulties" beat between funny clips.

```sh
gaming fx add glitchbars --at-src 7.28 --duration-ms 533
```

- Static vertical colour bars (cyan/green/magenta, magenta/black/cyan band,
  white/purple/black foot) held for 0.533 s (32 frames at 60 fps).
- Place it over the **tail of the outgoing clip** (`clip_out − 0.533 s`) so the
  next clip starts when the bars end. Text overlays stay above it.
- Add `gaming sfx add --name glitch --at-src 7.28 --volume 0.6` for the static
  buzz.

## 11. CRT intro (Bloxd reference)

**When:** black title card with red glitch typography before the montage.

```sh
gaming fx add dim --at 0 --duration-ms 4700 --opacity 1.0 --attack-ms 10 --release-ms 10   # black cover
gaming fx add crt --at 0 --duration-ms 4700 --opacity 0.95                                  # red fog + scanlines + embers
gaming text add --text "WELCOME TO MY DARK SIDE" --style glitch --at 3.15 --word-ms 300
```

- `dim` at opacity 1.0 makes the underlying clip solid black; the `crt` overlay
  (z 45) and `glitch` text (z 60) sit above it. The window end is a hard reveal.
- `crt` params: `color` (default `#ff2b3a`), `opacity`, `embers` (count, default
  24), `flicker` (true/false).
- `glitch` text shows one word at a time; item duration = words × `--word-ms`.

## 12. Text overlays

| Style | Use | Key params | Command |
|---|---|---|---|
| `meme` | Punch word on a fail/clutch (BRUH, L, CLYDE NOOO) | `--rotation -3`, `--size 210`, `--color #ffffff` | `gaming text add --text "BRUH" --style meme --at-src 6.13 --duration-ms 1100` |
| `pov` | Persistent top caption (POV: ...) | `--max-chars 17`, `--top 125`, `--size 92` | `gaming text add --text "POV: That one Bloxd.io teammate" --style pov --duration-ms 32000` |
| `glitch` | Red CRT intro words | `--word-ms 420`, `--size 190`, `--color #ff2b3a` | `gaming text add --text "WELCOME TO MY DARK SIDE" --style glitch --at 3.2 --word-ms 300` |
| `label` | Speaker / commentary pill | `--position top-left\|top-right\|bottom-left`, `--size 40` | `gaming text add --text "Shadow: I'm stacked, let's push" --style label --at-src 0.2 --position bottom-left --duration-ms 1600` |
| `subtitle` | Dialogue caption at the bottom | `--bottom 440`, `--size 46` | `gaming text add --text "Bro, watch this clutch." --style subtitle --at-src 28.2 --duration-ms 1100` |

- Meme/label/subtitle pop in ~0.2 s and fade out ~0.12 s; POV holds; glitch
  reveals word by word.
- Keep one text element in each zone at a time (top caption vs bottom label) —
  `cutline visual check` fails on overlapping text boxes.
- Text sits above all effects (z 60), including bars and CRT.

## 13. Sound effects

```sh
gaming sfx add --name boom --at-clip c2                 # built-in alias → vine-boom
gaming sfx add --name bruh --file ~/sfx/bruh.mp3 --at-src 6.13
gaming sfx add --name whoosh --url "https://.../whoosh.mp3" --at-src 5.2
```

- Transient alignment: the file is trimmed so its first strong onset is at
  15 ms; the element is scheduled so the onset lands at
  `anchor + offset_ms` (default one frame: 17 ms at 60 fps, 33 ms at 30 fps).
- Use `--offset-ms 0` to land exactly on the anchor frame.
- `gaming sfx list` shows target vs file start; `cutline sync check` prints the
  exact lag for each SFX.
- Keep one-shot SFX around 0.2–1.5 s; trim long tails with `--duration-ms`.

## 14. Music, ducking, levels

```sh
gaming music set --file track.mp3 --gain 0.85 --fade-out-ms 600
gaming music duck add --at-src 0.0 --amount 0.35 --hold-ms 1800
gaming music duck add --at-src 12.4 --amount 0.3 --hold-ms 2200
```

- Music-only edit: `--gain 0.85` (loud, like the BedWars reference).
- Music under game audio: `--gain 0.35` and ducks to `0.15–0.25` under voice
  lines (`--amount` is a multiplier of the gain).
- Short tracks loop automatically (`--no-loop` to forbid); always set a fade-out
  so the music does not stop dead at the end.
- `gaming render` normalizes the final mix to about −14 LUFS / −1.5 dBTP.

## Sync checklist (everything in sync)

1. Cuts on beats: `gaming rhythm` shows `delta_ms` within ±80 ms (0 is best).
2. SFX on action: `cutline sync check` shows `sfx_sync` delta 0 ms and the
   one-frame lag.
3. Lighting on the same anchor as the SFX: use `--at-src` / `--at-clip` for
   flash, shake, zoom, tint, spotlight — never a hand-typed timeline time.
4. Text on the spoken word or the action: `gaming find "phrase"` gives the
   source time; anchor the text to it.
5. Rebuild after every edit (`gaming check` flags `gaming_build_stale`), then
   inspect the stills at the cut points.
