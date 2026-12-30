# Sound effects library

## Built-in pack (offline, CC0)

Synthesized for Cutline — no third-party samples, safe to ship and reuse.
Run `gaming sfx-pack` to list them.

| Name | Aliases | Length | Character | Use on |
|---|---|---|---|---|
| `vine-boom` | `boom` | 1.35 s | Heavy sub-bass boom with a long tail | Reveal, punchline, the first montage cut |
| `boom-short` | — | 0.40 s | Short low boom, no tail | Beat hits on every cut (BedWars style) |
| `impact` | `hit`, `thud` | 0.55 s | Tight punchy thud | Kills, landings, hard cuts |
| `whoosh` | `swoosh` | 0.62 s | Fast air sweep | Whip pans, speed ramps, transitions |
| `record-scratch` | `scratch` | 0.50 s | Record scratch | "Wait, what?" freeze moments |
| `sad-trombone` | `trombone`, `wah` | 1.84 s | Descending wah-wah-wah-wahhh | A fail, a dumb death |
| `fail` | — | 0.72 s | Short two-note fail sting | Quick fail beats |
| `ding` | `bell`, `win` | 0.95 s | Bright bell | Good reveal, correct play |
| `pop` | — | 0.16 s | Tiny pop | Text / badge landings |
| `riser` | `build` | 1.25 s | Rising noise riser | Into a drop or payoff |
| `glitch` | `crt`, `static` | 0.42 s | Digital glitch stutter | Glitch-bar cards, CRT intro |

Files live in `skills/cutline-gaming/sfx/` (`sfx-pack.json` is the manifest) and
are copied into every new piece under `skills/cutline-gaming/sfx/`.

```sh
gaming sfx add --name boom --at-clip c2
gaming sfx add --name record-scratch --at-src 6.13
gaming sfx add --name sad-trombone --at-src 6.13 --volume 0.9
```

## Meme sounds from the web (bruh, vine boom, etc.)

The built-in pack covers booms, whooshes, scratches and stings. Voice memes
("bruh", "oh my god", "emotional damage") are recordings — get them from the
creator or from a site that licenses them.

**Order of preference:**

1. **The creator's own SFX folder.** Gamers usually already have `bruh.mp3`,
   `vine_boom.mp3`, etc. Ask first: "Do you have your SFX folder handy?" Then:
   `gaming sfx add --name bruh --file ~/sfx/bruh.mp3 --at-src 6.13`.
2. **Extract from a clip the creator owns.** If the sound is in one of their
   videos:
   ```sh
   ffmpeg -ss 12.30 -t 1.20 -i old_edit.mp4 -vn -ac 2 -ar 44100 -b:a 192k bruh.mp3
   gaming sfx add --name bruh --file bruh.mp3 --at-src 6.13
   ```
3. **Download from a free/licensed source.** Search for the sound name plus
   "mp3" / "sound effect" (Pixabay Sound Effects, Mixkit, Freesound CC0,
   YouTube Audio Library, Openverse audio). Use a **direct audio URL** (ends in
   `.mp3` / `.wav` / `.m4a`), then:
   ```sh
   gaming sfx add --name bruh --url "https://cdn.example.com/bruh.mp3" --at-src 6.13
   ```
   Check the license on the page before publishing. Do not rip audio from
   YouTube or someone else's edit.

Common search terms: `bruh sound effect`, `vine boom sound effect`,
`record scratch sound effect`, `sad trombone sound effect`, `boom sound effect`,
`whoosh transition sound effect`, `anime wow sound effect`,
`emotional damage sound effect`.

## Alignment: how the sync works

1. On `sfx add`, Cutline decodes the file and finds the **first strong
   transient** (`onset_ms`).
2. It trims the file to `onset − 15 ms` (15 ms pre-roll keeps the attack) and
   stores the aligned copy at `assets/sfx/<slug>-hit.mp3`.
3. The `<audio>` element is scheduled at
   `anchor_timeline_ms + offset_ms − aligned_onset_ms`, so the transient lands
   exactly at `anchor + offset_ms`.
4. `offset_ms` defaults to **one frame** after the anchor: 17 ms at 60 fps,
   33 ms at 30 fps (picture first, sound one frame later). `--offset-ms 0`
   lands on the exact frame; `--offset-ms 50` pushes it later for a deliberate
   late hit.

`gaming sfx list` prints `target_ms` (anchor) and `start_ms` (file start);
`cutline sync check` prints the measured lag (`sfx_sync`, delta must be 0 ms).

## Placement rules

- One SFX per moment; if a cut has a boom, don't also add a whoosh.
- Big hits (boom, impact) on cuts; small hits (pop, ding) on text or reveals;
  risers lead *into* a drop (start the riser ~1.2 s before the cut).
- Keep SFX 3–6 dB over the music bed; `--volume 1.0` is full scale. If a sound
  is much louder than the music, drop it to `0.6–0.8`.
- Do not put a voice-meme SFX under a spoken line — it fights the dialogue.
  Duck the music instead (`gaming music duck add`).
- Trim long tails with `--duration-ms` so an old boom does not smear over the
  next cut.
