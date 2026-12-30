# Shot grammar: script beat → visual primitive

Pick one primitive per spoken beat. Every primitive root carries
`data-primitive="<name>"` so Cutline counts it toward the 60% structural anchor
rule. Build all motion in the piece's GSAP timeline with the easings and
durations in `tokens.json`.

Layout slots (1080p): headline `96,120,1728,300`; diagram `160,240,1600,620`;
caption `192,900,1536,96`; evidence grid `120,220,1680,700`;
badge rail `96,884,720,80`. Safe margins: 72 px sides, 54 px top, 72 px bottom.

## 1. Kinetic caps title (`kinetic-title`)

Use for the hook, the big number reveal, and section resets.
`SOCIAL` → `SOCIAL MEDIA` → `SOCIAL MEDIA ALGORITHM` in ≤ 0.45 s steps.

- Layout: headline slot. Display 112–156 px, weight 900, uppercase, tracking
  -0.03 em, line-height 0.88, white; optional small kicker above (`Number 1`,
  `4`, `06`) in 26 px white or accent cyan.
- Motion: each word/chunk pops `scale 0.86 → 1`, `opacity 0 → 1`,
  `y 24 → 0`, 280 ms `back.out(1.7)`, staggered 0.12–0.22 s.
- Do not: put more than 5 words in a display line; use a slow fade; leave the
  title static for more than 500 ms without a glow pulse or underline.

## 2. Grid card reveal (`grid-card`)

Use when listing steps, proof points, or a comparison set.
White rounded cards (`#F7F7F5`, radius 24–28, ink `#0C0C10`) on the dark plate
with a dashed connector line and small grey labels under each card.

- Layout: diagram slot. 2–6 cards, each ≥ 220×260 px; connector runs through
  the centre line; label 28–30 px `#A7A7B4` below the card.
- Motion: reveal cards one at a time every 250–450 ms: `scale 0.82 → 1`,
  `autoAlpha 0 → 1`, `y 28 → 0`, 360 ms `back.out(1.7)`. Draw the connector
  with `strokeDashoffset` or `scaleX` (300 ms) between reveals. Then hold with a
  subtle glow pulse every ≤ 500 ms.
- Accent: one blue icon line/detail per card (`#1848F8`), no more than one
  accent per card.

## 3. Underline wipe (`underline-wipe`)

Use for emphasis on one key word in a headline or label, and for active captions
when captions are hand-built.

- Layout: inline SVG or absolutely positioned bar directly under the word, 8–12
  px thick, `#1848F8`, at 78–92% of word width.
- Motion: `scaleX 0 → 1`, `transform-origin: left center`, 300 ms `expo.out`,
  triggered on the word. Never animate all underlines at once.
- Variation: active word box (blue fill, white text) for kinetic captions when
  word-level timing is available.

## 4. Highlighted callout / proof box (`callout`)

Use when the script makes a claim, names a number, or shows a quote/proof.
Rounded pill or panel (`#16161C` fill, 2–3 px violet border `#D858F8`, soft
glow `box-shadow 0 0 40px #B44BFF55`), label 30–38 px white, optional accent
cyan dot or number.

- Layout: diagram slot, top-right or bottom rail. Keep clear of captions
  (caption slot y 900+); text must not overlap other text.
- Motion: scale pop `0.9 → 1` + border glow 250 ms, then a slow 3–5% breathing
  scale or glow shift so no 500 ms gap opens.
- Variant: annotated screenshot (`annotated-shot`): inset a real frame or
  screenshot card at `evidence_grid`, dim it, then draw a cyan circle/box or
  pink number dot onto the exact detail (SVG stroke draw 300–420 ms).

## 5. Diagram reveal (`diagram-reveal`)

Use for a mechanism or metaphor: orb/network, hook, loop, funnel, ring, bar.
Prefer SVG/CSS/GSAP shapes you can draw cleanly; no imported mascots.

- Layout: diagram slot. Big object 420–720 px, centered or on the right with a
  text column on the left. Background gets a soft violet radial glow
  (`#B44BFF` → transparent) and a subtle dot grid; no flat empty plate.
- Motion: draw strokes with dashed SVG (420 ms), pop nodes/dots one by one every
  180–350 ms, rotate/glow slowly between events. Labels (28–32 px white or
  muted) appear with their node.
- Observed reference: glowing violet orb with white node network; glossy hook
  with numbered pink/cyan callouts.

## 6. Diff / comparison (`diff`)

Use for myth vs truth, before vs after, old way vs new way.

- Layout: two panels in the diagram slot, left "wrong" and right "right",
  each ≥ 700×420 px, 24 px gutter. Left: dark red tint panel, `#FF5C7A` strike
  or cross, muted label. Right: white or violet-bordered panel, blue underline
  + check, `#1848F8`.
- Motion: left panel enters first (280 ms), strike line wipes 300 ms on the
  myth word; right panel pops 250–400 ms later; then one accent pulse on the
  "truth" word every ≤ 500 ms.
- Do not: show both sides fully static; keep one side small or unbalanced.

## 7. Badge / floating chip (`badge`)

Use over the presenter or in the rail to label a section or repeat the hook.
Pill or small square chip, panel fill `#16161C` or violet outline, 22–26 px
weight 800, optional icon.

- Layout: badge rail or around presenter at least 72 px from edges and clear of
  captions. Max 4 on screen at once.
- Motion: pop in 200–260 ms (`back.out(1.7)`), swap text every 400–900 ms
  during a presenter stretch, tiny 3–4% float between pops. Never use float
  alone as the only event.

## 8. Presenter + micro-overlays

The presenter is the base plate for long-form. Add micro events over the
presenter at least every 500 ms:

- caption swap (3–7 words) every 0.9–1.5 s,
- badge pop or icon pop (8.0–10.75 s icon sequence in `t5Z`),
- lower-third title build in 2–3 word steps,
- collage/grid of proof cards replacing the frame for 2–3 s,
- re-frame (2–4% punch-in) every 1.5–4 s.

## Beat map template

| Time | Voiceover beat | Primitive | Accent role | Micro events |
|---|---|---|---|---|
| 0.0–1.5 s | "Most videos lose people in the first four seconds." | `kinetic-title` + `underline-wipe` | blue underline on "four seconds" | title pop 0.15/0.55 s; underline 1.0 s; glow 1.35 s |
| 1.5–4.0 s | "They show a wall of text instead of one idea." | `diff` | red strike left, violet proof right | panels 1.7/2.15 s; strike 2.6 s; check 3.2 s; glow 3.7 s |
| 4.0–7.0 s | "Every idea needs a visual anchor..." | `diagram-reveal` + `callout` | violet orb, cyan dots | orb 4.2 s; nodes 4.5/4.9/5.3 s; label 5.8 s; pulse 6.4 s |
| 7.0–10.0 s | "Change something on screen at least every half second." | `grid-card` | blue icon lines | cards 7.2/7.6/8.0/8.4 s; connector 8.7 s; pulse 9.3 s |
| 10.0–12.0 s | "Inspect the stills, fix the gap, then render." | `kinetic-title` + `badge` | cyan dot, violet badge | title 10.2 s; badge 10.8 s; underline 11.3 s |
