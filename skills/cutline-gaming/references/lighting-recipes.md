# Lighting recipes

Grades are applied through HyperFrames `data-color-grading` (adjust + finishing
+ bloom) and never CSS filters. Effects are overlay layers in the composition.
Every value below is a starting point — tune with `--intensity` or per-param
overrides.

## Color grade presets

| Preset | Look | Payload (intensity 1.0) | Use for |
|---|---|---|---|
| `clean` | Raw footage colour | none | POV memes, already-graded shader footage |
| `vivid` | Safe pop | contrast +0.16, vibrance +0.35, saturation +0.12, exposure +0.04, vignette 0.15 | Default when no template |
| `teal` | Cold cyan cast, lifted shadows | contrast +0.18, vibrance +0.22, saturation +0.04, temperature −0.24, tint −0.05, shadows +0.12, exposure +0.02, vignette 0.28, grain 0.05 | **BedWars reference** |
| `teal-orange` | Teal shadows / warm highlights | contrast +0.22, vibrance +0.28, saturation +0.06, temperature −0.12, highlights +0.08, vignette 0.30, grain 0.06, bloom 1.1 | General gaming montage |
| `cinematic` | Deep contrast, bloom | contrast +0.24, vibrance +0.30, saturation +0.08, temperature −0.10, shadows +0.10, highlights +0.10, exposure +0.03, vignette 0.35, grain 0.07, bloom 1.6 | **Bloxd reference** |
| `dark` | Low-key moody | contrast +0.20, exposure −0.22, vibrance +0.15, shadows −0.10, vignette 0.40 | Fail / revenge beats |
| `cold` | Blue push | contrast +0.14, temperature −0.35, vibrance +0.20, vignette 0.22 | Night / clutch |
| `warm` | Golden push | contrast +0.14, temperature +0.28, vibrance +0.25, vignette 0.22 | Sunset / victory |
| `mono` | Black & white | contrast +0.25, saturation −1.0, vibrance −0.20, vignette 0.30, grain 0.10 | Freeze / reveal |
| `red` | Red push | contrast +0.22, temperature +0.30, tint +0.15, saturation +0.15, exposure −0.05, vignette 0.40 | Rage / "dark side" |

```sh
gaming look set all --preset teal --intensity 1.0
gaming look set c3 --preset cinematic --intensity 0.85
gaming look set c2 --preset teal --vignette 0.4 --bloom 0.8 --grain 0.02   # per-param overrides
gaming look set c2 --preset none                                            # remove the grade
```

- `--intensity` scales the whole payload (0.6 = subtle, 1.2 = strong).
- Overrides: `--vignette`, `--grain`, `--bloom` (and any adjust key via
  `gaming.json` if needed).
- One clip can differ from the rest (e.g. clean for the base shot, `teal` for
  the montage; `mono` on a freeze).

## Lighting recipes by moment

### BedWars fade-to-black montage
```sh
gaming look set all --preset teal
gaming fx add vignette --at 0 --strength 0.3
gaming clip set c2 --fade-out 0.96 --fade-ease in          # template bedwars adds this automatically
gaming clip set c2 --blur-in-ms 180
gaming fx add flash --at-clip c2 --opacity 0.85 --decay-ms 300
```
Each montage shot dims across its whole length (0.96 black overlay, `power2.in`)
so the cut in arrives bright.

### Fail / death beat
```sh
gaming fx add dim --at-src 6.13 --duration-ms 1100 --opacity 0.5 --attack-ms 120 --release-ms 240
gaming fx add spotlight --at-src 6.13 --duration-ms 1100 --x 52 --y 42 --radius 20 --darkness 0.8
gaming fx add tint --at-src 6.13 --duration-ms 800 --color "#ff2b2b" --opacity 0.3 --blend multiply
gaming fx add shake --at-src 6.13 --amp 16 --duration-ms 260
gaming fx add flash --at-src 6.13 --opacity 0.6 --decay-ms 240
```

### Clutch / win beat
```sh
gaming fx add flash --at-src 12.0 --opacity 0.9 --decay-ms 320
gaming fx add tint --at-src 12.0 --duration-ms 900 --color "#ffc23d" --opacity 0.25 --blend screen
gaming fx add zoom --at-src 12.0 --scale 1.16 --mode punch --attack-ms 140 --settle-ms 320
gaming fx add pulse --at-src 12.0 --duration-ms 1800 --opacity 0.14
```

### Bloxd CRT intro
```sh
gaming fx add dim --at 0 --duration-ms 4700 --opacity 1.0 --attack-ms 10 --release-ms 10
gaming fx add crt --at 0 --duration-ms 4700 --opacity 0.95
```
CRT = red radial fog (`rgba(150,0,12,0.30)` mid, `rgba(10,0,0,0.94)` edges) +
scanlines every 3 px + deterministic flicker + 24 drifting embers.

### Beat energy (no cuts needed)
```sh
gaming fx add pulse --at 0 --duration-ms 9000 --opacity 0.14
```
White screen pulse at 3% attack / 150 ms decay on every music beat. Subtle.

### POV glitch-bar card
```sh
gaming fx add glitchbars --at-src 7.28 --duration-ms 533
```
Static colour bars, no animation; the caption above it stays readable.

## Timing rules of thumb

| Effect | Attack | Hold | Release / decay |
|---|---|---|---|
| Flash | 12 ms | — | 240–360 ms (`power2.out`) |
| Dip (fade to black) | — | — | whole window, ease `in` |
| Dim | 120 ms | window | 200–260 ms |
| Tint | 160 ms | window | 220 ms |
| Spotlight | 160 ms | window | 220 ms |
| Zoom punch | 140 ms | — | 300 ms settle |
| Shake | 0 | 240–300 ms | decayed steps |
| Pulse | 30 ms | — | 150 ms |
| Glitch word | 90 ms in | `word_ms` | 50–60 ms flicker out |

## Rules

- One primary lighting idea per beat. Flash **or** spotlight **or** tint on the
  same moment; stacking all of them washes the gameplay out.
- Lighting must be motivated: flash on impact, dim/spotlight on a fail, tint on
  an emotion, pulse on the music. Random effects read as templates.
- Keep text readable: flash and tint sit below text (z 20–24 vs 60); check
  stills at the text's start and middle.
- `cutline visual check` does not fail on gaming hard cuts or dips, but it does
  fail on overlapping/clipped text — inspect `gaming contact-sheet` for the
  lighting itself.
