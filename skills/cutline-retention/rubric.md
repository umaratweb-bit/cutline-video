# Retention rubric (pass/fail self-audit)

Run the automated checks, then inspect the contact sheet and stills by eye.
Any FAIL is a blocker. Fix and rerun the exact window before `handoff`.

## Automated checks (Cutline)

```sh
CUTLINE="cutline"   # or "./bin/cutline" in the Cutline repo
cd <piece>
"$CUTLINE" retention check --json     # static + frame QA with tokens/skill rules
"$CUTLINE" visual check --json        # cuts, flash, transitions, overlap, clipping
"$CUTLINE" check --json               # includes static retention checks when active
"$CUTLINE" handoff --json             # must be READY
```

`retention check` writes `.cutline/retention.json`. It checks:

| Check | Code | Pass rule |
|---|---|---|
| Micro-clock dead air | `dead_air` | No gap between visual events > 500 ms, from code/GSAP events and from rendered frames at 250 ms strides. |
| Micro-clock too fast | `micro_too_fast` | No unrelated events closer than 150 ms (warning). |
| Scene hold | `scene_too_short` | Every scene ≥ 1500 ms. |
| Macro reset | `macro_reset_long` | Scene > 4000 ms without a sub-layout reset (info; add a structural anchor mid-scene). |
| Structural anchors | `structure_unmarked`, `structural_ratio_low` | Every scene has a `data-primitive` element; ≥ 60% of visual events target marked primitives. |
| Overlap | `text_overlap` | No two top-level text boxes overlap (containment ≥ 80% is allowed). |
| Clipping / safe margin | `element_clipped` | Every text box stays inside the canvas and inside the 72/54/72 px safe margins. |
| Contrast | `low_contrast` | Text box pixel contrast ≥ 4.5:1 (≥ 3.0:1 for boxes ≥ 44 px tall). |
| Empty background | `empty_background` | No blank/flat frame; no single colour covering ≥ 96.5% with ≤ 1 text box. |
| Palette | `off_palette` | ≥ 80% of hex colours in the entry HTML match `tokens.json` (distance ≤ 40 RGB). |
| Speed of cuts | `slow_transition` | Declared transitions ≤ 400 ms (warning). |
| Flash / blank | `flash_frame`, `blank_frames`, `abrupt_transition`, `transition_broken` | From `visual check`; zero issues. |

## Manual vision checklist (contact sheet + stills)

Inspect a contact sheet made at 4 fps (see `references/kallaway/STYLE-SPEC.md`
for the reference look). Mark PASS/FAIL for each row:

| # | Check | PASS looks like | FAIL looks like |
|---|---|---|---|
| V1 | Hook at frame 0–1 s | Big display title or strong object already on screen; frame 0 is not empty | Blank/flat start, logo, slow fade-in |
| V2 | Micro cadence | A new pop/swap/draw/underline/badge at least every 0.5 s; no two beats longer than 0.5 s without a change | Same frame for 1 s+ with only glow/no motion |
| V3 | Macro layout | Layout (presenter/diagram/grid/title) changes every 1.5–4 s | Same layout for 5 s+ with only captions changing |
| V4 | Structural anchors | ≥ 60% of events are marked primitives; every event changes meaning on screen | Decorative floating particles or idle camera drift only |
| V5 | Dark-neon palette | Dark textured stage, white cards/text, one blue emphasis, violet glow proof, cyan/pink callout dots | Cream/white flat background, yellow captions, rainbow accents, pure black/white |
| V6 | Typography | Bold condensed uppercase display, 2 font families max, sentence-case captions, 3–7 words per caption | Paragraphs, bullet walls, mixed fonts, all-caps captions |
| V7 | Layout and safe zone | Headline top, diagram centre, caption bottom; clear space; no text collisions | Text over faces, caption over diagram, text near edge |
| V8 | Background richness | Dot grid, vignette, glow, panels, grain, or cards behind every frame | Flat empty field with one small line of text |
| V9 | Motion feel | Pops with `back.out(1.7)`/`expo.out`, 250–450 ms; cuts are hard or ≤ 400 ms blends | Long cross-fades, linear slides, rubber-band bounce |
| V10 | Semantics | Every prop/card/icon visualises the words being spoken | Random 3D mascot, stock photo, clip-art unrelated to the line |
| V11 | Presenter stretches | Captions + badges + punch-ins carry the rhythm | Unbroken static talking head with no overlay change |
| V12 | Ending / handoff | Last frame holds a clear idea/call to action with one pulse | Cut to blank, fade out, abrupt empty end |

## Scoring

- **AUTOMATED_PASS** = `retention check`, `visual check`, and `check` all exit
  0 with zero errors and zero warnings.
- **VISION_PASS** = all V1–V12 rows PASS on the contact sheet. Record gaps with
  timestamps and the primitive to change; fix with `cut`, `transition`,
  `animate`, `shift`, `align`, or source/state edits, then re-inspect the exact
  window.
- `handoff` is allowed only when both passes are clean.
