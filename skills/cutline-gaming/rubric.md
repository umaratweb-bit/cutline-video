# Gaming rubric (pass/fail self-audit)

Run the automated gates, then look at the contact sheet by eye. Any FAIL is a
blocker. Fix, rebuild, re-inspect the exact moment before `gaming render`.

## Automated gates

```sh
"$CUTLINE" gaming check --json          # plan, media files, SFX sync, beat alignment, build freshness
"$CUTLINE" check --json                 # includes gaming checks + managed layer
"$CUTLINE" sync check                   # sfx_sync lag, fx windows, cut_on_beat
"$CUTLINE" visual check --json          # text overlap / clipping on stills (hard cuts and dips are allowed)
"$CUTLINE" handoff --json               # must be READY (0 errors, 0 warnings)
```

| Check | Code | Pass rule |
|---|---|---|
| Clips exist and cover the cut | `gaming_no_clips`, `gaming_clip_range`, `gaming_clip_short` | ≥1 clip, ranges inside the source, each ≥200 ms |
| Build matches plan | `gaming_build_stale` | `index.html` duration and every clip/SFX/effect matches the plan |
| SFX alignment | `gaming_sfx_unsynced`, `gaming_sfx_missing`, `gaming_sfx_range` | Transient at `anchor + offset` (±3 ms), files present, inside the cut |
| Beat cuts | `gaming_cut_off_beat` (info) / `cut_on_beat` | Each cut within 80 ms of a music beat (0 ms preferred) |
| Music | `gaming_music_missing`, `gaming_music_short`, `gaming_music_fade`, `gaming_music_hot` | File present, loops or covers the cut, has a fade-out, gain ≤0.6 under game audio or ducked |
| Effects and text | `gaming_fx_range`, `gaming_text_range`, `gaming_text_empty` | Inside the cut, non-empty |
| Layout | `text_overlap`, `element_clipped` | No two text boxes overlap, nothing clipped |
| Handoff | `handoff.ready` | 0 errors, 0 warnings |

`gaming render` runs the same gate and refuses to render until it is clean.

## Manual vision checklist (contact sheet at 3 fps + stills)

Make `gaming contact-sheet --fps 3` and open the image. Mark PASS/FAIL:

| # | Check | PASS looks like | FAIL looks like |
|---|---|---|---|
| V1 | Hook / first second | First frame already shows the interesting setup (characters, chest wall, caption); no dead air | Black or static empty frame, slow fade-in |
| V2 | Story clarity | You can tell who is who and what the joke/win is without asking | Random clips with no setup or payoff |
| V3 | Cut rhythm | Cuts land on the beat (BedWars/Bloxd) or on the action (POV); no shot feels accidental | Cuts drift off the beat, shots too long or too short |
| V4 | Fade-to-black pulse (BedWars style) | Each montage shot starts bright at the cut and dims smoothly to near-black before the next | Shots stay fully bright or go black mid-shot then bright again |
| V5 | Blur-in / zoom | First frames of a cut are soft/zoomed, then settle sharp; movement feels intentional | Every cut is a static hard swap with no energy |
| V6 | Grade | One coherent look (teal for BedWars, cinematic bloom for Bloxd, clean for POV); skin/game colours still readable | Muddy or rainbow grade, or teal on a clean POV edit |
| V7 | Lighting motivation | Flash on impact, dim/spotlight on the fail, tint on emotion, pulse on the beat | Random flashes or tint with no cause |
| V8 | SFX sync | Boom/flash/zoom/shake hit the same frame as the cut; "bruh" lands right after the death | SFX early or late, boom on a quiet shot, two SFX on one moment |
| V9 | Music | Track starts clean, drops on the first montage cut, fades at the end, never buries voice lines | Music cuts off abruptly, too quiet, or louder than the dialogue |
| V10 | Text | Meme word is huge and readable; POV caption sits at the top and stays through bars; glitch words appear one at a time; no overlap | Tiny text, captions covering faces, overlapping labels, walls of text |
| V11 | Colour-bar cards (POV style) | Static 0.53 s card between clips, caption stays on top, next clip starts as it ends | Bars flicker/animate, last too long, or cut the caption off |
| V12 | Ending | Ends on the punchline/fail with a clean fade or hard cut to black; no abrupt freeze | Ends mid-motion, on a blank frame, or with music stopping dead |

## Audio check (measured, not heard)

```sh
"$CUTLINE" gaming render --draft -o /tmp/draft.mp4     # or read .cutline/render.json after a render
```

- Final mix around **−14 LUFS**, true peak ≤ **−1.5 dBTP** (the render pass
  applies `loudnorm`; `audio_after` in `render.json` shows mean/peak dB).
- Every SFX shows `delta_ms: 0` in `cutline sync check`.
- Game audio present where the story needs voice (`pov`), muted in music-driven
  montages (`bedwars`).

## Scoring

- **AUTOMATED_PASS** = `gaming check`, `check`, `sync check`, `visual check`,
  and `handoff` are clean (0 errors, 0 warnings).
- **VISION_PASS** = every applicable V1–V12 row is PASS on the contact sheet.
- **AUDIO_PASS** = render report loudness in range and every SFX lag is 0.
- `gaming render` is allowed only when all three pass. After rendering, watch
  the MP4 (or inspect frames every 0.25 s) once more before sending it.
