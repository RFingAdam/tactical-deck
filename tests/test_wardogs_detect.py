"""Down/revive state machine of the Wardogs profile, driven by scripted frames (no OCR, any OS).

A frame is a dict: {"down": bool, "center": [ocr lines], "respawn": [...], "win": [...]}.
"""
import sys
import types
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "hud"))


def _stub_winrt():
    """wardogs_detect imports the Windows OCR bindings (and Pillow) at import time; stub whatever is
    missing off-Windows / in CI. The tests below replace every function that would touch them."""
    try:
        import PIL  # noqa: F401
    except ImportError:
        pil = types.ModuleType("PIL")
        pil.Image, pil.ImageOps = types.ModuleType("PIL.Image"), types.ModuleType("PIL.ImageOps")
        sys.modules.update({"PIL": pil, "PIL.Image": pil.Image, "PIL.ImageOps": pil.ImageOps})
    for name in ("winrt", "winrt.windows", "winrt.windows.media", "winrt.windows.media.ocr",
                 "winrt.windows.graphics", "winrt.windows.graphics.imaging",
                 "winrt.windows.storage", "winrt.windows.storage.streams"):
        sys.modules.setdefault(name, types.ModuleType(name))
    ocr = sys.modules["winrt.windows.media.ocr"]
    ocr.OcrEngine = types.SimpleNamespace(try_create_from_user_profile_languages=lambda: None)
    img = sys.modules["winrt.windows.graphics.imaging"]
    img.SoftwareBitmap, img.BitmapPixelFormat = object, types.SimpleNamespace(BGRA8=0)
    sys.modules["winrt.windows.storage.streams"].DataWriter = object


try:
    import wardogs_detect as wd
except Exception:
    _stub_winrt()
    import wardogs_detect as wd


REAL_COUNT_CONFIRM, REAL_DOWNED_CUES = wd.count_confirm, wd.downed_cues   # the fixture below scripts both


@pytest.fixture(autouse=True)
def scripted(monkeypatch):
    monkeypatch.setattr(wd, "count_confirm", lambda f, full=False: (0, []))
    monkeypatch.setattr(wd, "downed_cues", lambda f, full=False: (f.get("down", False), "GIVE UP" if f.get("down") else ""))
    monkeypatch.setattr(wd, "region", lambda f, name: (f, name))
    monkeypatch.setattr(wd, "v_gray", lambda c: c)
    monkeypatch.setattr(wd, "ocr_lines", lambda c: c[0].get(c[1], []))
    def _cash(f):
        return f.get("cash", (None, "none"))
    def _cash_full(f):
        cash = _cash(f)
        if len(cash) >= 3:
            return cash[0], cash[1], cash[2]
        return cash[0], cash[1], f.get("life")
    monkeypatch.setattr(wd, "read_cash", _cash)
    monkeypatch.setattr(wd, "read_cash_full", _cash_full)


GAME = {}
DOWN = {"down": True}
INVENTORY = {"center": ["INVENTORY", "Primary weapon", "Bandage x2", "Frag grenade", "Drop item"]}
MAP = {"center": ["Valkyra", "Airfield", "North Ridge", "Quarry", "Harbor"]}
RESPAWN = {"respawn": ["RESPAWNING IN 5"]}


def run(script, fps=4.0):
    """script: list of (frame, seconds) or ("gap", seconds). Returns [(t, event)]."""
    det, t, out = wd.Detector(), 1000.0, []
    for frame, secs in script:
        if frame == "gap":
            t += secs
            continue
        for _ in range(int(secs * fps)):
            evs, _ = det.feed(frame, t)
            out += [(round(t - 1000, 2), e) for e in evs]
            t += 1 / fps
    return out


def kinds(evts):
    return [e for _, e in evts]


def test_real_revive_fires_once_after_grace():
    ev = run([(GAME, 2), (DOWN, 4), (GAME, 8)])
    assert kinds(ev) == ["downed", "revived"]
    t_revive = ev[-1][0]
    assert 6 + 6 <= t_revive <= 6 + 6.6       # ~6 s after the prompt disappeared


@pytest.mark.parametrize("menu", [INVENTORY, MAP], ids=["inventory", "map"])
def test_menu_while_downed_is_not_a_revive(menu):
    ev = run([(GAME, 2), (DOWN, 4), (menu, 15), (DOWN, 4), (RESPAWN, 2)])
    assert kinds(ev) == ["downed", "death"]   # no revived, and no second "downed" when the prompt returns


def test_menu_then_real_revive_still_fires():
    ev = run([(GAME, 2), (DOWN, 4), (INVENTORY, 10), (GAME, 8)])
    assert kinds(ev) == ["downed", "revived"]
    assert ev[-1][0] >= 2 + 4 + 10 + 6        # grace window starts when the menu closes


def test_alt_tab_while_downed_is_not_a_revive():
    # Frames stop while the game is unfocused; we come back to a pause-menu-free view still downed.
    ev = run([(GAME, 2), (DOWN, 4), ("gap", 30), (GAME, 2), (DOWN, 4), (RESPAWN, 2)])
    assert kinds(ev) == ["downed", "death"]


def test_alt_tab_then_revived_waits_full_grace():
    ev = run([(GAME, 2), (DOWN, 4), ("gap", 30), (GAME, 8)])
    assert kinds(ev) == ["downed", "revived"]
    assert ev[-1][0] >= 2 + 4 + 30 + 6


def test_stale_down_clears_silently():
    ev = run([(GAME, 1), (DOWN, 3), (INVENTORY, 150), (GAME, 8)])
    assert kinds(ev) == ["downed"]


def test_gameplay_with_a_couple_of_words_is_not_a_menu():
    # A teammate name tag or a sign in the world must not freeze the revive forever.
    world = {"center": ["SwampBewdy", "Gas"]}
    ev = run([(GAME, 2), (DOWN, 4), (world, 8)])
    assert kinds(ev) == ["downed", "revived"]


# ---- menu / loading-screen false triggers (Dec 5) ----------------------------------------------------------------

LOADING = {"respawn": ["// DEPLOYING... PLEASE STANDBY"]}


@pytest.mark.parametrize("text", [
    "KILL CONFIRMED", "KILL CONFIRMEO", "RILL CONFIRMED", "K1LL CONFIRMED", "KIL CONFIRMED", "KILLCONFIRMED",
    "KILL CONF", "KILL CON", "CONFIRMED", "CONFIRMEC", "NFIRMED", "+$800 KILL CONFIRMED",
])
def test_confirm_regex_matches_kill_banner(text):
    assert wd.RE_CONFIRM.search(text)


@pytest.mark.parametrize("text", [
    "CONFIRM", "Confirm", "CONFIRM PURCHASE", "CONFIRM DEPLOY", "CONFIRMATION", "SKILL CONTROL", "CONTROL ZONE",
    "KILL CONTRIBUTION", "TOTAL BRIBE $0", "TACTICAL DEPLOYMENT +$800", "SPOTTED KILL ASSIST",
])
def test_confirm_regex_ignores_menu_buttons_and_other_hud_text(text):
    assert not wd.RE_CONFIRM.search(text)


def test_confirm_button_is_not_a_kill():
    """A menu CONFIRM button (shop, deploy, quit) used to count as a KILL CONFIRMED line under the crosshair."""
    assert not wd.RE_CONFIRM.search("CONFIRM")
    assert wd.RE_LOADING.search("// DEPLOYING... PLEASE STANDBY") and wd.RE_LOADING.search("PLEASE STANDBY")
    assert not wd.RE_LOADING.search("DEPLOYING FLARES") and not wd.RE_LOADING.search("TACTICAL DEPLOYMENT")


def test_real_banner_survives_the_stricter_regex_through_count_confirm(monkeypatch):
    texts = {"gray": ["KILL CONFIRMED"], "inv": ["KILL CONFIRMED", "KILL CONFIRMED"], "thr": []}
    calls = _variants(monkeypatch, texts)
    n, seen = REAL_COUNT_CONFIRM("frame")
    assert n == 2 and calls == ["gray", "inv", "thr"]     # gray found a line: the other reads still run (multi-kill count)


def _variants(monkeypatch, texts):
    """Make the real OCR readers run against scripted text per preprocessing variant; returns the call log."""
    calls = []
    monkeypatch.setattr(wd, "region", lambda f, name: name)
    for v in ("gray", "inv", "thr"):
        monkeypatch.setattr(wd, "v_" + v, lambda c, v=v: (c, v))

    def ocr(img):
        calls.append(img[1])
        return list(texts.get(img[0] + ":" + img[1], texts.get(img[1], [])))
    monkeypatch.setattr(wd, "ocr_lines", ocr)
    return calls


def test_plain_gameplay_costs_one_confirm_read(monkeypatch):
    calls = _variants(monkeypatch, {"gray": [], "inv": [], "thr": []})
    assert REAL_COUNT_CONFIRM("frame") == (0, [[]])
    assert calls == ["gray"]                               # was gray + inv + thr every frame


def test_unrelated_hud_text_costs_one_confirm_read(monkeypatch):
    calls = _variants(monkeypatch, {"gray": ["TOTAL BRIBE $0", "BRIBE + $50"]})
    assert REAL_COUNT_CONFIRM("frame")[0] == 0
    assert calls == ["gray"]


def test_banner_fragment_or_full_pass_runs_every_variant(monkeypatch):
    calls = _variants(monkeypatch, {"gray": ["KIL CONFI"], "inv": ["KILL CONFIRMED"], "thr": []})
    assert REAL_COUNT_CONFIRM("frame")[0] == 1             # gray hinted at a banner; inverted read rescued it
    assert calls == ["gray", "inv", "thr"]
    calls.clear()
    monkeypatch.setattr(wd, "ocr_lines", lambda img: (calls.append(img[1]) or []))
    assert REAL_COUNT_CONFIRM("frame", full=True)[0] == 0  # the periodic safety pass reads every variant
    assert calls == ["gray", "inv", "thr"]


def test_profile_without_hint_pattern_keeps_all_three_reads(monkeypatch):
    monkeypatch.setattr(wd, "RE_CONFIRM_HINT", None)
    calls = _variants(monkeypatch, {})
    REAL_COUNT_CONFIRM("frame")
    assert calls == ["gray", "inv", "thr"]


def test_downed_prompt_found_on_first_read_stops(monkeypatch):
    calls = _variants(monkeypatch, {"downed:gray": ["GIVE UP CALL FOR HELP"], "downed:inv": []})
    assert REAL_DOWNED_CUES("frame") == (True, "GIVE UP CALL FOR HELP")
    assert calls == ["gray"]


def test_empty_downed_regions_cost_two_reads_not_four(monkeypatch):
    calls = _variants(monkeypatch, {})
    assert REAL_DOWNED_CUES("frame") == (False, "")
    assert calls == ["gray", "gray"]                       # downed + damage-log region, gray only
    calls.clear()
    assert REAL_DOWNED_CUES("frame", full=True) == (False, "")
    assert calls == ["gray", "inv", "gray", "inv"]


def test_inverted_read_rescues_a_prompt_gray_could_see_words_around(monkeypatch):
    calls = _variants(monkeypatch, {"downed:gray": ["NEARBY"], "downed:inv": ["GIVE UP CALL FOR HELP"]})
    assert REAL_DOWNED_CUES("frame")[0] is True
    assert calls == ["gray", "inv"]


def test_long_down_still_gets_its_revive():
    # 19:40 recording on 2026-12-04: the prompt stayed up for 184 s before a teammate revived him.
    ev = run([(GAME, 2), (DOWN, 184), (GAME, 8)])
    assert kinds(ev) == ["downed", "revived"]


def test_loading_screen_while_downed_is_not_a_revive():
    # Quit / match over while downed: the next match's first seconds must not read as "REVIVED".
    ev = run([(GAME, 2), (DOWN, 4), (LOADING, 6), (GAME, 12)])
    assert kinds(ev) == ["downed"]


def test_loading_screen_skips_the_expensive_reads(monkeypatch):
    seen = {"confirm": 0, "downed": 0}

    def bump(key, ret):
        def fn(f, full=False):
            seen[key] += 1
            return ret
        return fn
    monkeypatch.setattr(wd, "count_confirm", bump("confirm", (0, [])))
    monkeypatch.setattr(wd, "downed_cues", bump("downed", (False, "")))
    run([(LOADING, 10)])
    assert seen["confirm"] <= 2 and seen["downed"] <= 2    # 40 frames; only the one before the strip was read
    seen.update(confirm=0, downed=0)
    run([(GAME, 10)])
    assert seen["confirm"] == 40                           # plain gameplay still reads the kill feed every frame


def test_revive_ring_while_prompt_is_hidden_is_not_a_revive(monkeypatch):
    # A teammate starts reviving: the prompt is replaced by a green ring for ~15 s, then the revive is interrupted and
    # the prompt comes back. Without the ring check that gap read as "REVIVED", then "downed" again seconds later.
    monkeypatch.setattr(wd, "is_reviving", lambda f: f.get("ring", False))
    ring = {"ring": True}
    ev = run([(GAME, 2), (DOWN, 4), (ring, 16), (DOWN, 4), (GAME, 8)])
    assert kinds(ev) == ["downed", "revived"]
    assert ev[-1][0] >= 2 + 4 + 16 + 4 + 6                # only the real revive at the end, 6 s after the prompt left


def test_revive_ring_then_standing_up_fires_after_the_grace_window(monkeypatch):
    monkeypatch.setattr(wd, "is_reviving", lambda f: f.get("ring", False))
    ev = run([(GAME, 2), (DOWN, 4), ({"ring": True}, 12), (GAME, 8)])
    assert kinds(ev) == ["downed", "revived"]
    assert ev[-1][0] >= 2 + 4 + 12 + 6


def test_ring_fraction_reads_green_ring_not_gameplay():
    pil = pytest.importorskip("PIL.Image")
    if not hasattr(pil, "new"):                           # CI stubs PIL for the pure-logic tests
        pytest.skip("real Pillow not installed")
    pytest.importorskip("numpy")
    W, H = 1000, 400
    dark, ring = pil.new("RGB", (W, H), (20, 20, 20)), pil.new("RGB", (W, H), (20, 20, 20))
    for x in range(int(W * 0.48), int(W * 0.52)):
        for y in range(int(H * 0.88), int(H * 0.92)):
            ring.putpixel((x, y), (40, 220, 90))
    assert wd.ring_fraction(dark) == 0.0 and wd.is_reviving(ring) and not wd.is_reviving(dark)
    grey_hud = pil.new("RGB", (W, H), (200, 200, 200))
    assert not wd.is_reviving(grey_hud)


def test_gameplay_without_the_loading_text_is_unaffected():
    ev = run([(GAME, 2), (DOWN, 4), ({"respawn": ["WAITING TO DEPLOY"]}, 2), (GAME, 8)])
    assert kinds(ev) == ["downed", "revived"]


# ---- money readout -------------------------------------------------------------------------------------------
# OCR words are (text, x, y) as fractions of the top-right "cash" region.

def balance(words):
    return wd.classify_cash(*wd.parse_cash(words))


@pytest.mark.parametrize("words, expected", [
    ([("$47,396", 0.62, 0.5), ("$200,699", 0.86, 0.5)], (200699, "pair")),              # match: delta + balance
    ([("$200,699", 0.86, 0.5)], (200699, "right")),                                      # balance alone, right side
    ([("$200,699", 0.61, 0.5), ("140", 0.84, 0.5)], (200699, "menu")),                   # lobby: balance + level
    ([("$200,699", 0.30, 0.5), ("12", 0.55, 0.5), ("140", 0.84, 0.5)], (200699, "menu")),  # store: balance + counts
    ([("$", 0.80, 0.5), ("200,699", 0.86, 0.5)], (200699, "right")),                     # "$" split off
    ([("$200,", 0.84, 0.5), ("699", 0.88, 0.5)], (200699, "right")),                     # split after the comma
    ([("$200,699", 0.86, 0.4), ("+$160", 0.70, 0.9)], (200699, "right")),                # popup below the header row
], ids=["pair", "right", "lobby", "store", "split-dollar", "split-comma", "popup"])
def test_cash_reads_the_balance(words, expected):
    assert balance(words) == expected


@pytest.mark.parametrize("words", [
    [("$47,396", 0.62, 0.5)],                          # balance missed: the delta alone must not be taken
    [("$47,396", 0.62, 0.5), ("559,647", 0.86, 0.5)],  # "$159,647" with its "$1" read as "5"
    [("$200,699", 0.60, 0.5), ("-$1,200", 0.86, 0.5)],  # right-most amount is signed
    [],
], ids=["delta-only", "dollar-misread", "signed", "nothing"])
def test_cash_rejects_ambiguous_reads(words):
    assert balance(words)[0] is None


def test_looks_chopped():
    assert wd.looks_chopped(56142, 6142)        # leading "5" lost
    assert not wd.looks_chopped(56142, 54000)   # same length: an ordinary purchase
    assert not wd.looks_chopped(200699, 150000)


def cash(v, how="pair"):
    return {"cash": (v, how)}


def test_cash_first_reading_needs_two_checks():
    assert kinds(run([(cash(200699), 1)])) == []          # one check only
    assert kinds(run([(cash(200699), 4)])) == [("cash", 200699, "pair", None)]


def test_cash_small_change_accepted_quickly():
    ev = kinds(run([(cash(100000), 4), (cash(104000), 4)]))
    assert ev == [("cash", 100000, "pair", None), ("cash", 104000, "pair", None)]


def test_cash_big_jump_needs_four_checks():
    assert kinds(run([(cash(100000), 4), (cash(180000), 5)])) == [("cash", 100000, "pair", None)]
    assert kinds(run([(cash(100000), 4), (cash(180000), 7)])) == [("cash", 100000, "pair", None), ("cash", 180000, "pair", None)]


def test_cash_chopped_reading_is_held_back():
    assert kinds(run([(cash(56142), 4), (cash(6142), 20)])) == [("cash", 56142, "pair", None)]
