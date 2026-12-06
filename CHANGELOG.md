# Changelog

## Unreleased

- **HUD: no more menu false kills.** A bare `CONFIRM` button (shop, deploy, quit dialogs), `CONFIRM PURCHASE`, `CONFIRMATION` or `SKILL CONTROL` no longer counts as a KILL CONFIRMED line.
- **HUD: loading screens.** The `// DEPLOYING... PLEASE STANDBY` screen is detected from text already read; kill-feed, downed-prompt and money reads pause while it is up, and quitting a match while downed no longer produces a REVIVED in the next match.
- **HUD: interrupted revives.** The green ring that replaces the downed prompt while a teammate revives you is recognised (pixel check, no OCR) and holds the revive grace window, so an interrupted revive no longer fires REVIVED followed by a second downed.
- **HUD: long downs get their revive.** The 120 s stale-revive limit counts from the last time the downed prompt was seen (not from going down), and the status line keeps DOWN up for 300 s instead of 75 s.
- **HUD: about half the OCR reads.** Kill-feed, downed and damage-log regions read one preprocessing variant per frame and escalate only on a hint, plus a full pass every 2 s. Includes the Nov 30 low-overhead pass (win/respawn/downed checks at a relaxed idle rate). New `hud/tools/ocr_corpus.py` and `hud/tools/replay_corpus.py` measure reads and replay events offline.
- **Haven: add your own songs and spoken lines.** `tools/haven/add_song.py` adds files one at a time or from an inbox folder, assigns deck pages, and backs up the library before every change. See [docs/songs.md](docs/songs.md).
- **Haven: loudness tool.** `tools/haven/haven_loudness.py` normalizes and limits clips so they stay under Haven FX's soundboard clamp.
- **Director:** `/api/library` now passes through a Haven clip's `title`, `style`, `page` and `kind` when present.
- **Tests:** library fields, loudness and the add tool.

## v1.2.0 (2026-10-18)

- **HUD: DEBT PAID tile.** Shows the money earned this stream, read off the in-game balance. Increases add up, spending never takes the total back down, and it resets with the session. Readings have to repeat before they count (longer for big moves and for a balance with its leading digit chopped off), a drop that bounces back within 4 minutes counts as a misread, and single jumps over $150k are ignored. `GET /api/cash/<balance>` corrects it by hand.
- **HUD: five overlay themes** (`protocol`, `fieldkit`, `nvg`, `stencil`, `killfeed`), switched live from the control panel or `GET /api/theme/<name>`, or pinned per source with `?theme=`.
- **HUD: lighter on the game.** Screen capture moved from a GDI grab (80-140 ms, could stall the compositor and cause hitches) to Desktop Duplication via `dxcam` (~14 ms), with GDI kept as a fallback. Only the regions the detector reads are converted. The perf log reads NVML and per-app CPU in-process instead of spawning `nvidia-smi` and PowerShell every 2 s. With Game Boost on, the HUD runs itself on the E-cores while the game is up.
- **HUD: quieter defaults.** VICTORY and K.I.A. now pop in the feed. Use `?winfx=full` / `?deathfx=full` for the old full-screen versions.
- **HUD: new requirements** `dxcam`, `psutil` and `nvidia-ml-py`. Run `pip install -r hud/requirements.txt` again.
- **Tests:** cash reader layouts and misreads, the acceptance rules, and the DEBT PAID total.

## v1.1.0 (2026-10-02)

- **Sounds relicensed to CC BY 4.0.** Still free for any use, including commercial, with a credit: *Tactical Pack by SwampBewdy (twitch.tv/swampbewdy), CC BY 4.0*. The credit is also embedded in every WAV's metadata. Copies taken from v1.0.0 remain CC0.
- **HUD:** opening the inventory, map or a menu while downed (or alt-tabbing) no longer fires a false "revived". A second "downed" no longer fires when the prompt comes back, and stale revives more than 120 s after a down are dropped.
- **Director:** Stop All now restores the voice if a toggle like Comms had switched it to radio.

## v1.0.0 (2026-10-02)

First public release.

- **Tactical Pack:** 24 synthesized, loudness-matched CC0 stingers (impacts, braam, reverse swell, comms squelch, sonar, jet flyby, airstrike, heartbeat, countdown, objective secured/lost, and more).
- **Director:** combos (sequences, toggles and loops), stream ducking through the Streamlabs Desktop API with crash-safe restore, game-reactive rules with priority and cooldowns, a live settings UI and an HTTP API.
- **Engines:** `local` (sounddevice), `haven` (Voicemeeter insert with voice FX and sample-accurate headphone ducking) and `demo` (silent, for trying it out and for CI).
- **Protocol HUD:** a self-counting K/D/W overlay with streak callouts and a victory screen, OCR auto-detect (Wardogs profile) and a calibration toolkit.
- **Companion installer:** adds TACTICAL and TACTICAL FX pages without touching existing pages.
