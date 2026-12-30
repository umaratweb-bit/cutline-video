# Agent workflow

The loop is simple: **inspect → edit → re-inspect the exact window**. Do not
render the video at any point before `handoff`.

## 1. Orient (once per piece)

```sh
CUTLINE="cutline"   # or "./bin/cutline" in the Cutline repo
cd <piece-folder>
"$CUTLINE" doctor
"$CUTLINE" beats extract          # only needed when the audio changed
"$CUTLINE" transcript --json      # check the word grid exists
```

If the piece has no `.cutline/` sidecar yet, run `"$CUTLINE" adopt` or
`"$CUTLINE" init`.

## 2. Inspect

```sh
"$CUTLINE" sync check --json
"$CUTLINE" visual check --json
"$CUTLINE" check --json
```

Then narrow to one moment:

```sh
"$CUTLINE" at 41.524              # scene, sentence, words, captions, overlays, code refs
"$CUTLINE" visual check --at 41.524 --json
"$CUTLINE" find "a phrase from the script"
```

Read the issue codes before changing anything:

| Code | Meaning | Typical fix |
|---|---|---|
| `flash_frame`, `blank_frames` | Blank still at a cut or inside a blend | Add or adjust a transition; move a scene cut. |
| `abrupt_transition` | Hard jump with no declared transition | `transition add <scene> --kind fade --duration-ms 400` |
| `transition_broken` | Declared transition still jumps or has a blank frame | Re-apply the layer (`apply`), check the managed runtime; change transition kind. |
| `text_overlap` | Two visible text boxes overlap | Move the caption/overlay, or adjust the scene text. |
| `element_clipped` | Text box crosses the canvas edge | Reposition or resize. |
| `anchor_drift` | Overlay timing no longer matches its word anchor | `align overlay:<id> --to-word "<phrase>" --which start` or restore its offset. |
| `caption_drift`, `caption_off_speech` | Caption is not on its spoken words | `align caption:<id> ...` or rebuild captions. |
| `cut_off_sentence`, `cut_off_beat` | Cut lands inside a spoken phrase or away from a beat/pause | `align scene:<id> --to-nearest-word` or `--to-nearest-beat`, or `cut`. |
| `audio_offset` | Audio start/duration does not match the canvas | Fix the audio start in the composition. |

A non-zero exit with `--json` still returns `data` when there are defects
(`ok: false`, `error: null`). Read `data.issues` / `data.checks`.

## 3. Edit

- **Cut**: `cut s3 --to-ms 41480 --dry-run`, then without `--dry-run`. Scene
  switches, scene animations, and any transition at the cut follow.
- **Snap**: `align scene:s3 --to-nearest-word`, `align overlay:ov-3 --to-word
  "Pop-ups anchor" --which start --offset-ms 0`, `align transition:tr-2
  --to-beat 12`.
- **Transition**: `transition add s3 --kind fade --duration-ms 500`; `dip` may
  contain blank frames inside its window; `fade` and `slide` may not.
- **Animation**: `animate overlay:ov-3 --preset fade-up --in-ms 300 --out-ms 200`.
- **Shift**: `shift overlay:ov-3 --by-ms 120`; `shift caption:c12 --by-ms -80`.
- **Captions**: `captions build` / `captions update <id>` / `captions export`.
- **Overlays**: `overlay add`, `overlay update`, `overlay remove` (collision
  checks run before save; `--force` overrides a collision only on purpose).

Every edit records a revision. `history` lists them; `undo` rolls back the
latest edit if the files still match their hashes.

## 4. Re-inspect the exact window

```sh
"$CUTLINE" visual check --at 41.480 --json
"$CUTLINE" sync check --json
"$CUTLINE" check --json
```

Repeat until the window and the whole piece are clean. Keep edits small: move
one thing, re-check, move on.

## 5. Human annotations

Start the inspector: `"$CUTLINE" serve`. The person pauses, circles or marks a
defect on a still frame, writes a note, and saves. The note stores the exact
millisecond (`time_ms == requested_time_ms`), the frame number, the shape in
composition pixels, the active sentence, and the code context.

```sh
"$CUTLINE" notes list --json
"$CUTLINE" notes export --format md
```

Each note exports as `## mm:ss.mmm · N ms (N/1000 s) · frame F · id [status]`.
Read the note, apply the smallest edit, then re-check at that exact time.

## 6. Gate and handoff

```sh
"$CUTLINE" handoff            # runs sync + check + visual gate, prints render command
```

Handoff requires zero errors and warnings and zero visual issues (or use
`--no-visual` only when still-frame checks are impossible in the environment).
After `handoff`, review the render command with the person before running it.

## Rules

- Never render the full video while editing.
- Never use online services unless the person gave keys and asked for them.
- Do not hand-edit `.cutline/state.json` unless an edit tool cannot do the
  change; if you do, run `apply` and the checks again.
- Keep temp files in `.cutline/cache`; the tools clean it after each capture.
- Report what you checked and what you did not check.
