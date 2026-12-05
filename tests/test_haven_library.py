"""HavenEngine.library() field pass-through, with the HTTP call stubbed out."""
import engines

BASE_KEYS = {"id", "label", "category", "seconds", "trim_db", "empty"}


def library_of(monkeypatch, *clips):
    monkeypatch.setattr(engines, "_http", lambda method, url, timeout=3.0: {"clips": list(clips)})
    return engines.HavenEngine({}).library()["clips"]


def test_song_metadata_is_passed_through(monkeypatch):
    extra = {"title": "Test Song", "style": "synthwave", "page": "heli-logi", "kind": "song"}
    [clip] = library_of(monkeypatch, {"id": "a", "seconds": 3, "sha256": "x", "file": "library/songs/a.wav", **extra})
    assert clip == {"id": "a", "label": "a", "category": "", "seconds": 3, "trim_db": 0, "empty": False, **extra}


def test_absent_or_non_string_metadata_adds_no_keys(monkeypatch):
    plain, odd = library_of(monkeypatch, {"id": "a"}, {"id": "b", "title": None, "page": 3, "style": [], "kind": {}})
    assert set(plain) == BASE_KEYS
    assert set(odd) == BASE_KEYS
