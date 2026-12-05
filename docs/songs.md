# Adding songs and spoken lines (Haven FX)

`tools/haven/add_song.py` adds your own audio to the Haven FX clip library. It needs Python with numpy and scipy, plus ffmpeg for anything that is not a WAV. No songs or lyrics live in this repository.

The tool finds your Haven FX v2 folder from `--v2-dir`, then the `HAVEN_V2_DIR` environment variable. There is no built-in default, so set the variable once (for example to your `...\haven-fx\v2` folder).

## Drop it in the inbox

1. Copy the audio file into `library\inbox` inside the v2 folder (the first run creates it).
2. Optionally add a sidecar with the same name and a `.json` extension. For `my_song.mp3`, that is `my_song.json`:

   ```json
   {"title": "My Song", "page": "heli-logi", "style": "synthwave", "kind": "song"}
   ```

3. Run:

   ```
   python tools\haven\add_song.py inbox --reload
   ```

Files that were added move to `library\inbox\done`. Files that failed stay in the inbox and the reason is printed.

## Or add one file

```
python tools\haven\add_song.py add "C:\path\to\my_song.mp3" --title "My Song" --page fob-base --reload
```

- `--kind spoken` marks a spoken line.
- `--dry-run` shows the loudness and peak result without writing anything.
- `--id` sets the clip id. By default it comes from the file name, without a leading track number.
- `--replace` updates a clip that already has this id. The old WAV is kept as `<name>.wav.bak-<time>`, and its page and style carry over unless you pass new ones.
- `--lufs` changes the target loudness.

`--reload` restarts Haven FX. Without it, nothing restarts and the tool prints the reload command to run when you are ready.

The library holds at most 128 clips. Ids start with a lower case letter and use only `a-z`, `0-9` and `_`, up to 32 characters.

## Songs and spoken lines

| kind | category | folder | target |
|---|---|---|---|
| `song` (default) | Wardogs Songs | `library\songs` | -22.0 LUFS |
| `spoken` | Wardogs Spoken | `library\spoken` | -22.8 LUFS |

## Pages

A clip's page says which deck page it belongs to. The current ids are `heli-logi`, `fob-base`, `combat-hype` and `squad-funny`. Any new id becomes a new page. Page ids start with a lower case letter and use letters, digits, `-` and `_`.

```
python tools\haven\add_song.py list
python tools\haven\add_song.py page my_song combat-hype
```

`page` does not restart Haven FX. It prints the reload command.

## Why the audio is pre-limited

Haven FX hard-clamps its soundboard bus at +/-0.25 (-12 dBFS). A full-scale song would be flat-topped and audibly distorted. The tool sets the loudness and runs a look-ahead limiter so peaks stay at or below 0.236, and writes 48 kHz mono 16-bit WAV.

It boosts by at most 24 dB, so a very quiet source ends up below the target. Check the LUFS figure it prints. Audio that is silent or shorter than 0.4 s is rejected.

## Rolling back

Before each library change the tool copies it to `sound-library.json.bak-YYYYmmdd-HHMMSS` in the v2 folder (with `-1`, `-2` and so on if several land in the same second). Backups are never deleted by the tool.

To undo, copy the backup you want over `sound-library.json`, then reload:

```
copy sound-library.json.bak-YYYYmmdd-HHMMSS sound-library.json
python reload_library.py
```

An inbox run makes one backup per file, so the oldest backup from that run is the state before it. If you used `--replace`, also copy the `.wav.bak-<time>` file back over the WAV. Restoring the library does not move files out of `library\inbox\done`.
