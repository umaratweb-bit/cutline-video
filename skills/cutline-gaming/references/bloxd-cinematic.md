# Reference: Bloxd cinematic — red glitch poem + bloom montage

Source clip: "Bloxd BEST Edit!!!" — 14.20 s, 1080x1920, 60 fps, 6.4 MB.
Still frames: `frames/bloxd_01_glitch_title.jpg`, `frames/bloxd_02_sunset.jpg`.

## Structure

| Time (s) | Section | What happens |
|---|---|---|
| 0.00–4.70 | **Glitch title intro** | Black screen. Red glowing words appear **one at a time**, centred: CROSS · MY · HEART · AND · HOPE · TO · DIE · WELCOME · TO · MY · DARK · SIDE (~0.35–0.45 s per word, ~0.1 s flicker out before the next). Each word flickers in with RGB split (cyan/red offset), glow, slight jitter and scale settle. Red embers/particles drift upward; red vignette + scanlines; occasional horizontal glitch. Audio: a whispered/spoken line ("Cross my heart and hope to die, welcome to my dark side") over a dark bass bed. |
| 4.80–13.8 | **Cinematic montage** | Cut to gameplay on the beat. Cuts at 5.87, 7.00, 7.53, 8.07, 9.13, 10.23, 11.37, 12.43 s — about every **1.0–1.1 s**, i.e. every 2 beats at ~120 BPM (beat = 0.5 s). Shots: purple character on a green hill at sunset, small character floating in the sky, character + friend on a white platform, sunset horizon with stars. |
| 13.8–14.2 | Fade out | Last sunset shot fades to black. |

## Look

- Heavy cinematic grade: deep teal shadows, orange/yellow sunset highlights,
  strong bloom on highlights, vignette; saturation stays high (mean luma
  50–80, saturation ~0.4–0.5).
- **Zoom-blur cut-ins:** the first frames after a cut are zoomed/blurred and
  settle sharp over ~0.2–0.3 s (`--blur-in-ms 200` + `fx add zoom`).
- **White flash hit** at ~10.3 s: one frame blooms to near-white then decays.
- Speed-ramped feel: some shots play slower (character hanging in the air).
- No captions, no labels, no meme text — the only text is the intro poem.

## Audio

- Intro: spoken/whispered line + dark drone; at 4.7 s the music starts
  (≈120 BPM, loud, mean −13 dB, peak −6 dB) and carries the montage.
- Strong hits/impacts on cuts (5.8, 9.05 s peaks), no comedic SFX.

## How to recreate it with Cutline

```sh
"$CUTLINE" gaming new bloxd_edit --video raw.mp4 --music track_120bpm.mp3 \
  --template cinematic --fps 60

# --- 0.0–4.7 s: black intro card with the red glitch title -----------------
"$CUTLINE" gaming clip remove c1
"$CUTLINE" gaming clip add --in 0 --out 4.7 --audio off --label "title card"
# cover the footage with solid black for the whole intro (hard reveal at 4.7 s)
"$CUTLINE" gaming fx add dim --at 0 --duration-ms 4700 --opacity 1.0 --attack-ms 10 --release-ms 10
"$CUTLINE" gaming fx add crt --at 0 --duration-ms 4700 --opacity 0.95
"$CUTLINE" gaming text add --text "CROSS MY HEART" --style glitch --at 0.35 --word-ms 380
"$CUTLINE" gaming text add --text "AND HOPE TO DIE" --style glitch --at 1.55 --word-ms 380
"$CUTLINE" gaming text add --text "WELCOME TO MY DARK SIDE" --style glitch --at 3.15 --word-ms 300
"$CUTLINE" gaming sfx add --name glitch --at 0.0 --volume 0.6
"$CUTLINE" gaming sfx add --name glitch --at 2.9 --volume 0.5
"$CUTLINE" gaming sfx add --name riser --at 3.5 --volume 0.7

# --- 4.8–14.2 s: bloom montage, 2 beats per shot ---------------------------
"$CUTLINE" gaming clip add --in 4.8 --out 6.2 --fit-beats 2 --blur-in-ms 220 --label "sunset hill"
"$CUTLINE" gaming clip add --in 7.0 --out 8.2 --fit-beats 2 --blur-in-ms 200 --label "sky float"
"$CUTLINE" gaming clip add --in 8.6 --out 9.8 --fit-beats 2 --blur-in-ms 160 --label "platform"
"$CUTLINE" gaming clip add --in 10.4 --out 11.4 --fit-beats 2 --blur-in-ms 180 --label "flash hit"
"$CUTLINE" gaming clip add --in 12.0 --out 13.4 --fit-beats 2 --label "sunset horizon"

"$CUTLINE" gaming look set all --preset cinematic --intensity 1.0
"$CUTLINE" gaming fx add zoom --clip c2 --scale 1.12 --mode hold
"$CUTLINE" gaming fx add zoom --clip c3 --scale 1.10 --mode hold
"$CUTLINE" gaming fx add flash --at-clip c5 --opacity 0.95 --decay-ms 360
"$CUTLINE" gaming fx add pulse --at 4.7 --duration-ms 9000 --opacity 0.12
"$CUTLINE" gaming music duck add --at 0 --amount 0.55 --hold-ms 4300
"$CUTLINE" gaming clip set c6 --fade-out 1.0 --fade-start-ms 400

"$CUTLINE" gaming check
"$CUTLINE" gaming contact-sheet --fps 2
"$CUTLINE" gaming render -o bloxd_edit.mp4
```

Notes:

- `dim --opacity 1.0` over the intro is a full black cover; the CRT overlay
  (scanlines, red fog, flickering embers) and the glitch text sit above it.
  The intro ends with a hard reveal when the `dim` window ends.
- `glitch` text shows one word at a time; the item duration is
  `words × --word-ms`, so 5 words at 300 ms = 1.5 s. Start the next item where
  the previous one ends.
- For the spoken intro line, keep the music file's intro or add the voice as a
  separate SFX (`--file intro_voice.mp3 --at 0`), and duck the music under it.
- `cinematic` grade already includes bloom 1.6, vignette 0.35 and grain 0.07;
  lower `--intensity 0.8` if the source is already bright.

## Common mistakes

- Using pure white text for the intro: the poem is red on black with glow.
- Showing all words at once: one word at a time is the signature.
- Cutting the montage every beat (too fast) — this style cuts every 2 beats.
- Forgetting the final fade-out.
