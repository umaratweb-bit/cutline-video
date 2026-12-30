# AGENTS.md — instructions for AI agents

Cutline is an agent-first video editor. This file tells an AI agent what to do
when the user asks it to install Cutline and edit a video.

## 1. Install

Use the installer for the OS, then run the doctor:

- Linux / macOS: `./install.sh`
- Windows (PowerShell): `powershell -ExecutionPolicy Bypass -File .\install.ps1`
- Then: `./bin/cutline doctor` (`.venv/bin/cutline doctor` also works).
- Fix anything the doctor reports (ffmpeg / ffprobe, Node.js 20+, Chrome / Chromium).

The installed command is `.venv/bin/cutline` (Linux / macOS) or
`.venv\Scripts\cutline.exe` (Windows). `./bin/cutline` and `.\bin\cutline.cmd`
are wrappers for the same command.

## 2. Gaming edit: read the skill first

If the user gives a gameplay clip and says "edit my video", read
`skills/cutline-gaming/SKILL.md` in full and follow it. Do not improvise a
different workflow. Short version:

1. `cutline gaming new <piece-folder> --video <clip> [--music <track>] [--template bedwars|cinematic|pov]`
2. `cutline gaming scan --json`, `cutline gaming transcribe --json`,
   `cutline gaming find "<line>"` — find real moments before asking anything.
   Open the contact sheet image that `scan` writes and read it.
3. Ask the creator the 7 topics in the SKILL.md interview table: story, cuts,
   lighting, sound effects, music, text, format. Give timestamps you found and
   one proposed default per question. Wait for the answers before building.
4. Build in this order: music -> clips (`--fit-beats` for beat cuts) -> look ->
   fx -> text -> sfx -> ducks.
5. Check: `gaming check`, `sync check`, `visual check`, `gaming contact-sheet`.
   Open the contact sheet and look at it. Fix every error and warning.
6. `gaming render -o <out.mp4>` only after the creator approves the cut or the
   stills. Then report what you checked (measured audio levels, stills) and what
   you did not check (you cannot hear the audio).

## 3. Things the agent must know

- `--music` is optional. Without music, beat sync is off and cuts do not need
  to land on a beat.
- Music and meme SFX (for example "bruh") are not bundled. Only the 11 built-in
  CC0 sounds are included (`cutline gaming sfx-pack`). Ask the creator for the
  music track and their own SFX files, or download a licensed direct audio URL.
  See `skills/cutline-gaming/references/sfx-library.md`.
- `gaming transcribe` needs an optional extra:
  `.venv/bin/pip install -e ".[transcribe]"` (local Whisper model; the first
  run can download it). Without it, use `gaming scan` motion and onset
  candidates and ask the creator for timestamps.
- Read the creator's message for answers first. Confirm your mapping instead
  of asking the same question again.
- Never render a full video while editing. Never say audio was heard; say what
  was measured and what was not heard.

## 4. Talking-head / retention edits

`skills/cutline-retention/SKILL.md` covers the talking-head retention style.
For general Cutline commands, read `README.md` and `docs/AGENT-WORKFLOW.md`.
