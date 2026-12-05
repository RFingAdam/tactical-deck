"""add_song.py against a throwaway v2 folder. Synthetic audio only; the engine reload is mocked."""
import hashlib
import json

import add_song
import numpy as np
import pytest
from scipy.io import wavfile


def make_wav(path, seconds=3.0, amp=0.8):
    path.parent.mkdir(parents=True, exist_ok=True)
    t = np.arange(int(seconds * 48_000)) / 48_000
    wavfile.write(path, 48_000, (amp * np.sin(2 * np.pi * 440 * t) * 32767).astype(np.int16))
    return path


@pytest.fixture
def v2(tmp_path):
    d = tmp_path / "v2"
    d.mkdir()
    (d / "sound-library.json").write_text(json.dumps(
        {"schema": 1, "sfx_strip_db": -2, "default_master_db": 0,
         "clips": [{"id": "horn", "label": "Horn", "category": "FX", "file": "library/horn.wav"}]}))
    return d


@pytest.fixture
def reloads(monkeypatch):
    calls = []
    monkeypatch.setattr(add_song, "reload_engine", lambda v2_dir: calls.append(v2_dir))
    return calls


def run(v2, *args):
    return add_song.main([*map(str, args), "--v2-dir", str(v2)])


def library(v2):
    return json.loads((v2 / "sound-library.json").read_text(encoding="utf-8"))


def backups(v2):
    return sorted(v2.glob("sound-library.json.bak-*"))


def snapshot(root):
    return {p.relative_to(root).as_posix(): p.read_bytes() if p.is_file() else None for p in root.rglob("*")}


def test_add_writes_wav_entry_and_backup(v2, tmp_path, reloads, capsys):
    before = (v2 / "sound-library.json").read_bytes()
    src = make_wav(tmp_path / "03 - Hot Drop!.wav")
    assert run(v2, "add", src, "--page", "heli-logi", "--style", "rock") == 0

    wav = v2 / "library" / "songs" / "hot_drop.wav"
    rate, data = wavfile.read(wav)
    assert (rate, data.dtype, data.ndim) == (48_000, np.int16, 1)
    assert np.abs(data.astype(float)).max() / 32767 < 0.25

    lib = library(v2)
    assert [c["id"] for c in lib["clips"]] == ["horn", "hot_drop"]
    assert lib["sfx_strip_db"] == -2
    entry = lib["clips"][-1]
    assert entry["sha256"] == hashlib.sha256(wav.read_bytes()).hexdigest()
    assert entry["seconds"] == 3.0
    assert 0 < entry["peak"] < 0.25
    expected = {"label": "Hot Drop!", "title": "Hot Drop!", "category": "Wardogs Songs", "file": "library/songs/hot_drop.wav",
                "trim_db": 0, "source": "added with add_song.py", "license": "Adam / Ironhaven original for Haven Deck",
                "page": "heli-logi", "style": "rock", "kind": "song"}
    assert expected.items() <= entry.items()

    [bak] = backups(v2)
    assert bak.read_bytes() == before
    out = capsys.readouterr().out
    assert "LUFS" in out and "peak" in out and "reload_library.py" in out
    assert reloads == []


def test_spoken_kind_uses_spoken_folder_and_category(v2, tmp_path, reloads):
    assert run(v2, "add", make_wav(tmp_path / "gg.wav"), "--kind", "spoken", "--title", "Good Game", "--reload") == 0
    entry = library(v2)["clips"][-1]
    assert (entry["category"], entry["file"], entry["label"]) == ("Wardogs Spoken", "library/spoken/gg.wav", "Good Game")
    assert "page" not in entry
    assert reloads == [v2]


@pytest.mark.parametrize("args,message", [
    (["--id", "horn"], "already"),
    (["--id", "Bad-Id"], "id"),
    (["--page", "Bad Page"], "page"),
])
def test_invalid_add_changes_nothing(v2, tmp_path, capsys, args, message):
    src = make_wav(tmp_path / "song.wav")
    before = snapshot(v2)
    assert run(v2, "add", src, *args) == 1
    assert message in capsys.readouterr().err
    assert snapshot(v2) == before


def test_capacity_is_128_clips(v2, tmp_path, capsys):
    lib = library(v2)
    lib["clips"] = [{"id": f"c{i}"} for i in range(128)]
    (v2 / "sound-library.json").write_text(json.dumps(lib))
    before = snapshot(v2)
    assert run(v2, "add", make_wav(tmp_path / "one_more.wav")) == 1
    assert "128" in capsys.readouterr().err
    assert snapshot(v2) == before


def test_existing_wav_needs_replace_and_is_kept_as_backup(v2, tmp_path):
    old = make_wav(v2 / "library" / "songs" / "song.wav", seconds=1.0).read_bytes()
    src = make_wav(tmp_path / "song.wav")
    assert run(v2, "add", src) == 1
    assert (v2 / "library" / "songs" / "song.wav").read_bytes() == old
    assert run(v2, "add", src, "--replace") == 0
    [kept] = (v2 / "library" / "songs").glob("song.wav.bak-*")
    assert kept.read_bytes() == old


def test_replace_updates_the_entry_in_place_and_keeps_its_page(v2, tmp_path):
    src = make_wav(tmp_path / "song.wav")
    assert run(v2, "add", src, "--page", "fob-base") == 0
    assert run(v2, "add", src, "--replace", "--title", "Take Two") == 0
    clips = library(v2)["clips"]
    assert [c["id"] for c in clips] == ["horn", "song"]
    assert (clips[-1]["title"], clips[-1]["page"]) == ("Take Two", "fob-base")
    assert len(backups(v2)) == 2


def test_dry_run_writes_nothing(v2, tmp_path, reloads, capsys):
    before = snapshot(v2)
    assert run(v2, "add", make_wav(tmp_path / "song.wav"), "--dry-run", "--reload") == 0
    assert snapshot(v2) == before
    assert reloads == []
    assert "dry run" in capsys.readouterr().out.lower()


def test_inbox_uses_sidecar_moves_successes_and_leaves_failures(v2, reloads, capsys):
    inbox = v2 / "library" / "inbox"
    make_wav(inbox / "01_squad.wav")
    (inbox / "01_squad.json").write_text(json.dumps({"title": "Squad Up", "page": "squad-funny", "style": "ska", "kind": "spoken"}))
    make_wav(inbox / "horn.wav")  # duplicate id
    make_wav(inbox / "broken.wav")
    (inbox / "broken.json").write_text("{not json")

    assert run(v2, "inbox", "--reload") == 1
    entry = library(v2)["clips"][-1]
    assert (entry["id"], entry["title"], entry["page"], entry["style"], entry["kind"]) == (
        "squad", "Squad Up", "squad-funny", "ska", "spoken")
    assert sorted(p.name for p in (inbox / "done").iterdir()) == ["01_squad.json", "01_squad.wav"]
    assert sorted(p.name for p in inbox.iterdir()) == ["broken.json", "broken.wav", "done", "horn.wav"]
    err = capsys.readouterr().err
    assert "horn.wav" in err and "broken.wav" in err
    assert reloads == [v2]


def test_inbox_never_overwrites_a_done_file(v2, reloads):
    inbox = v2 / "library" / "inbox"
    earlier = make_wav(inbox / "done" / "song.wav", seconds=1.0).read_bytes()
    make_wav(inbox / "song.wav")
    assert run(v2, "inbox") == 0
    assert (inbox / "done" / "song.wav").read_bytes() == earlier
    assert len(list((inbox / "done").glob("*.wav"))) == 2
    assert reloads == []


def test_inbox_is_created_when_missing(v2, reloads):
    assert run(v2, "inbox", "--reload") == 0
    assert (v2 / "library" / "inbox").is_dir()
    assert reloads == []


def test_page_and_list(v2, capsys):
    assert run(v2, "page", "horn", "combat-hype") == 0
    assert library(v2)["clips"][0]["page"] == "combat-hype"
    assert len(backups(v2)) == 1
    capsys.readouterr()
    assert run(v2, "list") == 0
    out = capsys.readouterr().out
    assert "horn" in out and "combat-hype" in out
    assert run(v2, "page", "nope", "fob-base") == 1


def test_default_v2_dir_comes_from_env(v2, monkeypatch, capsys):
    monkeypatch.setenv("HAVEN_V2_DIR", str(v2))
    assert add_song.main(["list"]) == 0
    assert "horn" in capsys.readouterr().out
