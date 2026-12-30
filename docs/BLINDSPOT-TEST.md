# Blind-spot test

The 2-minute example piece is the test bed. `examples/two-minute/blindspot_test.py`
copies it to a temporary folder, runs the whole loop, and deletes the copy.
It never renders a video and never edits the example piece.

```sh
cd cutline   # the repo root
.venv/bin/python examples/two-minute/blindspot_test.py   # or: python3 examples/two-minute/blindspot_test.py
```

Last run: **PASSED, 44 checks in 124 s** (Chromium + HyperFrames still frames,
no video render).

## Pass 1 — find real defects with no hints

Raw piece (`examples/two-minute/piece`, 119.52 s, 1920x1080 @ 30 fps):

- `visual check` captured 35 stills and returned exactly 4 defects:
  - `blank_frames` at 17974 ms (3 frames) — s1 → s2
  - `blank_frames` at 69466 ms (2 frames) — s3 → s4
  - `blank_frames` at 95106 ms (3 frames) — s4 → s5
  - `abrupt_transition` at 41524 ms (jump 17.61) — s2 → s3
- No false layout issues were reported.
- `sync check` passed 7/7.

Fix pass with millisecond commands (on the temp copy):

1. `transition add s2|s3|s4|s5 --kind fade --duration 0.5`
2. `animate overlay:ov-3 --preset fade-up --in-ms 300 --out-ms 200`

Result: `visual check` passed with 0 issues over 91 stills (short transitions
are sampled on every frame), `sync check` passed 7/7, and `at 52.7` returned the
sentence, nearest beat, and 3 code refs.

## Pass 2 — look for defects we did not plant, and human review

Four defects were injected on the clean temp copy. The tool had to find each
one at the exact millisecond, then pass again after the fix.

| Injected defect | Detection | After fix |
|---|---|---|
| 1-frame black flash at the s2 → s3 cut (full-frame overlay shown for one frame) | `flash_frame` at 41524 ms, tone `black` (also `transition_broken` for the blank frame inside the fade) | Exact cut window: 0 issues |
| Out-of-sync voiceover line: `ov-3` anchor shifted +350 ms, caption `c1` shifted +380 ms | `anchor_drift` (`ov-3` expected 52660 ms, actual 53010 ms, delta 350 ms) and `caption_drift`; `sync check` and `check` both fail | Restore state → `sync check` 7/7 |
| Overlapping caption: managed captions moved on top of the s4 heading (real rendered frame at 70266 ms) | `text_overlap` between `#s4 ... h2` (box 392,98,370,50) and `#cutline-layer ...` caption | Exact frame window: 0 issues |
| Abrupt cut: `transition remove tr-2` at the s2 → s3 cut | `abrupt_transition` at 41524 ms (jump 17.61) | Add fade back → exact cut window 0 issues |

Millisecond edit check:

- `align scene:s3 --to-nearest-word` moved the cut from 41524 to 41480 ms
  (`Speech`), shifted 15 scene animations, and moved the fade with the cut.
- `visual check --at 41.480` passed, `sync check` passed 7/7, and `at 41.48`
  showed scene `s3` with the active fade (progress 0.0).

Human companion interface:

- The real browser flow (pause on frame, draw annotation, exact-ms note, edit
  from browser, undo, check) is covered by the Chromium E2E test
  (`tests/test_browser.py` + `tests/js/e2e.cjs`), which passes.
- The script also does an annotation round trip at 52237 ms: stored as
  `time_ms == requested_time_ms == 52237`, frame 1567, with sentence context,
  and exported as `00:52.237 · 52237 ms`.
- A live human review in the browser at `cutline serve` was **not** done in
  this run. Use `serve`, then `notes list` / `notes export`.

## Pass 3 — sign-off gates

- `check`: 0 errors, 0 warnings.
- `handoff`: READY with the still-frame visual gate (91 stills, 0 issues).
- The handoff output holds the exact render command; it does not render.
- The final MP4 render and a human approval were **not** part of this test.

## Notes and limits

- Tempo estimate on the voiceover reports 200.0 bpm. It is not used by any
  check; treat it as a rough number only.
- Transitions longer than 18 frames are sampled at the ends and quarter points,
  not on every frame. A one-frame flash in the middle of a very long transition
  could be missed.
- Visual checks need HyperFrames and Chromium. On a machine without them, use
  `handoff --no-visual` and say clearly that visual checks did not run.
- A full visual check on the 2-minute piece takes about 25 seconds.
