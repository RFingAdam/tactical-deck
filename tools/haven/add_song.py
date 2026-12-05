"""Add songs and spoken lines to the Haven FX clip library (sound-library.json).

    python add_song.py add <audio-file> [--title T] [--page PAGE] [--style S] [--kind song|spoken] [--id ID]
                           [--lufs N] [--replace] [--dry-run] [--reload]
    python add_song.py inbox [--reload]          # everything in <v2>/library/inbox
    python add_song.py page <clip-id> <page>
    python add_song.py list

Every command takes --v2-dir (default: env HAVEN_V2_DIR). Audio is loudness-normalized and peak-limited
with haven_loudness. Nothing is deleted: the library is backed up before each write.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import haven_loudness  # noqa: E402

LIBRARY = "sound-library.json"
MAX_CLIPS = 128
ID_RE = re.compile(r"[a-z][a-z0-9_]{0,31}")
PAGE_RE = re.compile(r"[a-z][a-z0-9_-]{0,31}")
KINDS = {
    "song": {"folder": "songs", "category": "Wardogs Songs", "lufs": -22.0, "release_ms": 120.0},
    "spoken": {"folder": "spoken", "category": "Wardogs Spoken", "lufs": -22.8, "release_ms": 60.0},
}
AUDIO_SUFFIXES = {".wav", ".mp3", ".m4a", ".aac", ".flac", ".ogg", ".opus", ".aif", ".aiff", ".wma"}
SIDECAR_KEYS = ("title", "page", "style", "kind")
TRACK_NUMBER = re.compile(r"^\s*\d{1,3}[\s._)\-]+")


def load_library(v2: Path) -> dict:
    path = v2 / LIBRARY
    if not path.is_file():
        raise ValueError(f"no {LIBRARY} in {v2} (set --v2-dir or HAVEN_V2_DIR)")
    lib = json.loads(path.read_text(encoding="utf-8-sig"))
    if lib.get("schema") != 1 or not isinstance(lib.get("clips"), list):
        raise ValueError(f"{path} is not a schema 1 sound library")
    return lib


def backup(path: Path) -> Path:
    """Copy `path` to a new timestamped .bak file; never reuses an existing name."""
    stem = f"{path.name}.bak-{time.strftime('%Y%m%d-%H%M%S')}"
    dest, n = path.with_name(stem), 1
    while dest.exists():
        dest, n = path.with_name(f"{stem}-{n}"), n + 1
    shutil.copy2(path, dest)
    return dest


def temp_beside(path: Path) -> Path:
    fd, name = tempfile.mkstemp(dir=path.parent, prefix=path.stem + ".", suffix=".tmp")
    os.close(fd)
    return Path(name)


def save_library(v2: Path, lib: dict) -> Path:
    path = v2 / LIBRARY
    saved = backup(path)
    tmp = temp_beside(path)
    tmp.write_text(json.dumps(lib, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)
    return saved


def split_name(stem: str) -> tuple[str, str]:
    """File stem -> (suggested id, suggested title), without a leading track number."""
    name = TRACK_NUMBER.sub("", stem) or stem
    clip_id = re.sub(r"[^a-z0-9]+", "_", name.lower().replace("'", "")).strip("_")[:32].rstrip("_")
    words = name.replace("_", " ").split()
    return clip_id, " ".join(w[:1].upper() + w[1:] for w in words)


def check_page(page: str) -> None:
    if not PAGE_RE.fullmatch(page):
        raise ValueError(f"bad page id {page!r}: use lower case letters, digits, - or _ (max 32, starts with a letter)")


def add_clip(v2: Path, src: Path, *, title=None, page=None, style=None, kind=None, clip_id=None,
             lufs=None, replace=False, dry_run=False) -> str:
    kind = kind or "song"
    if kind not in KINDS:
        raise ValueError(f"kind must be one of {', '.join(KINDS)}, not {kind!r}")
    spec = KINDS[kind]
    auto_id, auto_title = split_name(src.stem)
    clip_id = auto_id if clip_id is None else clip_id
    if not ID_RE.fullmatch(clip_id):
        raise ValueError(f"bad clip id {clip_id!r}: pass --id (a-z first, then a-z 0-9 _, max 32)")

    lib = load_library(v2)
    clips = lib["clips"]
    index = next((i for i, c in enumerate(clips) if c.get("id") == clip_id), None)
    if index is not None and not replace:
        raise ValueError(f"clip id {clip_id!r} is already in the library (use --replace or another --id)")
    if index is None and len(clips) >= MAX_CLIPS:
        raise ValueError(f"the library is full ({MAX_CLIPS} clips)")
    old = clips[index] if index is not None else {}
    title = title or auto_title
    page = page or old.get("page")
    style = style or old.get("style")
    if page:
        check_page(page)

    rel = f"library/{spec['folder']}/{clip_id}.wav"
    dest = v2 / rel
    if not dest.resolve().is_relative_to(v2.resolve()):
        raise ValueError(f"{dest} resolves outside the v2 folder")
    if dest.exists() and not replace:
        raise ValueError(f"{dest} already exists (use --replace)")
    if any(c.get("file") == rel and c.get("id") != clip_id for c in clips):
        raise ValueError(f"{rel} is already used by another clip")

    if not src.is_file():
        raise ValueError(f"no such file: {src}")
    audio = haven_loudness.load_mono48(src)
    target = spec["lufs"] if lufs is None else lufs
    out, info = haven_loudness.normalize(audio, target, release_ms=spec["release_ms"])
    if not math.isfinite(info["lufs_after"]):
        raise ValueError("audio is silent or shorter than 0.4 s, so it cannot be loudness-matched")
    summary = (f"{clip_id} ({kind}): {info['lufs_before']:.1f} -> {info['lufs_after']:.1f} LUFS, "
               f"peak {info['peak_before']:.3f} -> {info['peak_after']:.3f}, {len(out) / haven_loudness.RATE:.1f} s")
    if dry_run:
        print(f"Dry run, nothing written. Would add {summary} as {rel}")
        return clip_id

    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = temp_beside(dest)
    haven_loudness.write_wav(tmp, out)
    entry = {"id": clip_id, "label": title, "category": spec["category"], "file": rel, "trim_db": 0,
             "seconds": round(len(out) / haven_loudness.RATE, 2), "peak": round(info["peak_after"], 4),
             "sha256": hashlib.sha256(tmp.read_bytes()).hexdigest(), "source": "added with add_song.py",
             "license": "Adam / Ironhaven original for Haven Deck", "title": title, "kind": kind}
    entry.update({k: v for k, v in (("style", style), ("page", page)) if v})
    if index is None:
        clips.append(entry)
    else:
        clips[index] = entry
    if dest.exists():
        print(f"Kept the previous audio as {backup(dest).name}")
    os.replace(tmp, dest)
    saved = save_library(v2, lib)
    print(f"Added {summary}\n  file: {dest}\n  library backup: {saved.name}")
    return clip_id


def reload_engine(v2: Path) -> None:
    """Run Haven's own reload script (restarts Haven FX)."""
    subprocess.run([sys.executable, str(v2 / "reload_library.py")], cwd=v2, check=True, timeout=90)


def finish(v2: Path, reload: bool) -> None:
    if reload:
        print("Reloading Haven FX...")
        reload_engine(v2)
    else:
        print(f'Not reloaded. To apply (restarts Haven FX):\n  "{sys.executable}" "{v2 / "reload_library.py"}"')


def read_sidecar(path: Path) -> dict:
    if not path.is_file():
        return {}
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(data, dict) or any(not isinstance(data.get(k, ""), str) for k in SIDECAR_KEYS):
        raise ValueError(f"{path.name} must be an object with string values for {', '.join(SIDECAR_KEYS)}")
    return {k: data[k] for k in SIDECAR_KEYS if data.get(k)}


def move_to(done: Path, files: list[Path]) -> None:
    """Move an audio file and its sidecar into `done` under one shared, unused name."""
    done.mkdir(exist_ok=True)
    stem, n = files[0].stem, 1
    while any((done / f"{stem}{f.suffix}").exists() for f in files):
        stem, n = f"{files[0].stem}-{n}", n + 1
    for f in files:
        f.rename(done / f"{stem}{f.suffix}")


def process_inbox(v2: Path, reload: bool) -> int:
    load_library(v2)  # fail early on a wrong --v2-dir, before creating folders in it
    inbox = v2 / "library" / "inbox"
    inbox.mkdir(parents=True, exist_ok=True)
    files = sorted(p for p in inbox.iterdir() if p.is_file() and p.suffix.lower() in AUDIO_SUFFIXES)
    if not files:
        print(f"Nothing to add in {inbox}")
        return 0
    added = failed = 0
    for src in files:
        sidecar = src.with_suffix(".json")
        try:
            add_clip(v2, src, **read_sidecar(sidecar))
            added += 1
            move_to(inbox / "done", [src, sidecar] if sidecar.is_file() else [src])
        except Exception as exc:  # one bad file must not stop the rest
            failed += 1
            print(f"FAILED {src.name}: {exc}", file=sys.stderr)
    print(f"Inbox: {added} added, {failed} failed")
    if added:
        finish(v2, reload)
    return 1 if failed else 0


def set_page(v2: Path, clip_id: str, page: str) -> None:
    check_page(page)
    lib = load_library(v2)
    clip = next((c for c in lib["clips"] if c.get("id") == clip_id), None)
    if clip is None:
        raise ValueError(f"no clip with id {clip_id!r}")
    clip["page"] = page
    saved = save_library(v2, lib)
    print(f"{clip_id} is now on page {page} (library backup: {saved.name})")
    finish(v2, reload=False)


def list_clips(v2: Path) -> None:
    clips = load_library(v2)["clips"]
    for c in clips:
        print(f"{c.get('id', ''):32}  {c.get('page', '-'):16}  {c.get('category', ''):16}  {c.get('title') or c.get('label', '')}")
    print(f"{len(clips)}/{MAX_CLIPS} clips")


def parse_args(argv=None) -> argparse.Namespace:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--v2-dir", type=Path, default=Path(os.environ["HAVEN_V2_DIR"]) if os.environ.get("HAVEN_V2_DIR") else None,
                        help="Haven FX v2 folder (default: env HAVEN_V2_DIR; required if unset)")
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="cmd", required=True)
    add = sub.add_parser("add", parents=[common], help="add one audio file")
    add.add_argument("file", type=Path)
    add.add_argument("--title")
    add.add_argument("--page")
    add.add_argument("--style")
    add.add_argument("--kind", choices=list(KINDS), default="song")
    add.add_argument("--id", dest="clip_id")
    add.add_argument("--lufs", type=float, help="target loudness (default: -22.0 song, -22.8 spoken)")
    add.add_argument("--replace", action="store_true", help="update an existing clip with the same id")
    add.add_argument("--dry-run", action="store_true")
    add.add_argument("--reload", action="store_true", help="restart Haven FX afterwards")
    inbox = sub.add_parser("inbox", parents=[common], help="add everything in library/inbox")
    inbox.add_argument("--reload", action="store_true", help="restart Haven FX afterwards")
    page = sub.add_parser("page", parents=[common], help="move a clip to a page")
    page.add_argument("clip_id")
    page.add_argument("page")
    sub.add_parser("list", parents=[common], help="show the library")
    return parser.parse_args(argv)


def main(argv=None) -> int:
    a = parse_args(argv)
    v2 = a.v2_dir
    if v2 is None:
        raise SystemExit("set --v2-dir or the HAVEN_V2_DIR environment variable")
    try:
        if a.cmd == "add":
            add_clip(v2, a.file, title=a.title, page=a.page, style=a.style, kind=a.kind, clip_id=a.clip_id,
                     lufs=a.lufs, replace=a.replace, dry_run=a.dry_run)
            if not a.dry_run:
                finish(v2, a.reload)
        elif a.cmd == "inbox":
            return process_inbox(v2, a.reload)
        elif a.cmd == "page":
            set_page(v2, a.clip_id, a.page)
        else:
            list_clips(v2)
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
