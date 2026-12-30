---
name: cutline-retention
description: Build and review Kallaway-style high-retention kinetic video in Cutline. Enforces two-clock pacing, dark-neon palette tokens, structural anchors, and banned slop defaults. Use for any Cutline video build, edit, visual check, or handoff.
version: 1.0
source: references/kallaway/STYLE-SPEC.md
micro_event_gap_max_ms: 500
micro_event_gap_min_ms: 150
scene_hold_min_ms: 1500
macro_reset_min_ms: 1500
macro_reset_max_ms: 4000
structural_anchor_ratio_min: 0.6
---

# Cutline retention skill

Every video built or edited with Cutline must follow this skill. Tokens live in
`tokens.json` next to this file. The measured reference is
`references/kallaway/STYLE-SPEC.md`. The skill is active for a piece when
`.cutline/retention.json` exists (`cutline retention init`). Then `check`,
`visual check`, and `handoff` enforce it automatically.

## Hard rules

1. **Micro-clock.** A visible state change happens at least every **500 ms**
   (`micro_event_gap_max_ms: 500`) and no two unrelated events are closer than
   **150 ms** (`micro_event_gap_min_ms: 150`). Events are word pop, underline
   wipe, card reveal, diagram draw, callout pop, inset swap, badge pop, or a
   visible 2–4% zoom.
2. **Macro-clock.** Reset the base layout every **1.5–4 s**
   (`macro_reset_min_ms: 1500`, `macro_reset_max_ms: 4000`): presenter →
   diagram → proof grid → title → presenter. No scene shorter than **1500 ms**
   (`scene_hold_min_ms: 1500`).
3. **60% structural anchor rule.** At least **60%** of visual events must be
   structural anchors — events that change an approved primitive marked with
   `data-primitive` (`grid-card`, `underline-wipe`, `callout`, `diagram-reveal`,
   `annotated-shot`, `diff`, `kinetic-title`, `badge`). Decorative glow, grain,
   idle float, or camera drift does not count. Every scene needs at least one
   marked structural anchor.
4. **No dead air.** No stretch gets zero visual state change for more than
   500 ms. Holds on a diagram/idea need a slow glow, node blink, or zoom pulse
   at least every 500 ms.
5. **No overlap, no clipping, no blank frames.** Text boxes must not overlap
   each other (child labels inside their parent card are allowed). Nothing
   crosses the safe margin. No blank/flat frame. A one-frame flash is an error.
6. **Palette and fonts are locked to `tokens.json`.** Dark stage
   (`#0C0C10`), white cards (`#F7F7F5`), white display type (`#F7F7FA`), muted
   labels (`#A7A7B4`), electric blue for emphasis/underline (`#1848F8`), violet
   glow for proof/callout (`#B44BFF`–`#D858F8`), cyan dots (`#58B8F8`), danger
   strike (`#FF5C7A`). No third accent colour, no yellow caption text, no
   off-palette hex values. Two font families only: Inter (900 display, 600
   captions) and optional Instrument Serif italic accent.
7. **Captions:** 3–7 words per cue, max 2 lines, sentence case, white on dark
   scrim,    in the caption slot (x 192, y 900, w 1536, h 96 on 1080p). Never cover
   faces, diagrams or badges.
8. **Transitions:** hard cuts preferred (0 ms). A blend is ≤ 400 ms and paired
   with a scale/opacity pop. Declared Cutline transitions use `fade`/`slide`
   ≤ 400 ms or `dip` ≤ 300 ms; no slow fades.
9. **Forbidden slop:** pure `#000`/`#fff` empty screens, static text walls,
   bullet lists read aloud, slow fades, disconnected 3D props/mascots, stock
   gradients, emoji bullets, more than two accents per beat, caption overlap,
   flat backgrounds without grid/dots/cards/vignette.

## Workflow (Cutline)

```sh
CUTLINE="cutline"   # or "./bin/cutline" in the Cutline repo
cd <piece>
"$CUTLINE" retention init                 # enable this skill on the piece
"$CUTLINE" retention check --json         # static + frame QA (uses tokens.json)
"$CUTLINE" check --json                   # always includes static retention checks
"$CUTLINE" visual check --json            # now also runs retention frame checks
"$CUTLINE" handoff --json                 # blocks until retention is clean
```

Authoring rules:

- Put `data-primitive="grid-card|underline-wipe|callout|diagram-reveal|annotated-shot|diff|kinetic-title|badge"` on every element that acts as a structural anchor. GSAP calls targeting those elements (or their ids) count toward the 60% rule. Unmarked events count as decorative.
- Build with tokens from `tokens.json`: sizes, slots, durations, easings, colors.
- Read `shot-grammar.md` to map each script beat to a primitive.
- Audit with `rubric.md` before handoff. Automated checks cover cadence,
  overlap, clipping, contrast, background emptiness, palette, structure, and
  flash frames. You still inspect the stills and contact sheet by eye.

## Review loop

Every edit pass is: inspect (`at`, `visual check`, `retention check`) → edit
(`cut`, `transition`, `animate`, `shift`, `align`, source/state edits) →
re-inspect the exact window. `handoff` is the only gate that prints the render
command, and Cutline never renders the video itself.
