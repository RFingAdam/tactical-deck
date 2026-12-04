"""In-game T (proximity PTT) for explicit deck/pad taps only.

Auto kill/death, combos, and HUD triggers must never hold T: those clips are for
the stream and the Protocol HUD overlay, not Wardogs voice.

The helper is ptt_t_server.py on 127.0.0.1:8776 (same process Companion 8/0/1 posts to).
Director owns the tap session: clip length + 150 ms, ref-count overlaps, 75 s cap,
never Y. If the helper is down, the clip still plays.
"""
from __future__ import annotations

import logging
import time

import ptt as pttmod
import pytest

import director as dmod


class FakeClock:
    def __init__(self):
        self.t = 0.0
        self._timers: list[list] = []

    def now(self):
        return self.t

    def call_later(self, delay, fn):
        item = [self.t + delay, fn]
        self._timers.append(item)

        def cancel():
            item[1] = None

        return cancel

    def advance(self, dt):
        self.t += dt
        due = sorted((x for x in self._timers if x[1] is not None and x[0] <= self.t), key=lambda x: x[0])
        for item in due:
            fn = item[1]
            item[1] = None
            if fn:
                fn()


class FakeHelper:
    def __init__(self, hang=False, fail=False):
        self.calls: list[str] = []
        self.hang = hang
        self.fail = fail

    def post(self, url: str, timeout: float):
        if self.hang:
            raise TimeoutError(f"timed out after {timeout}s")
        if self.fail:
            raise OSError("connection refused")
        self.calls.append(url)
        return {}


def holder(clock: FakeClock, helper: FakeHelper, **over) -> pttmod.PttHolder:
    cfg = {
        "enabled": True,
        "url": "http://127.0.0.1:8776",
        "down_path": "/down",
        "up_path": "/up",
        "key": "T",
        "slack_ms": 150,
        "max_ms": 75_000,
        "timeout_s": 0.4,
    }
    cfg.update(over)
    return pttmod.PttHolder(cfg, post=helper.post, now=clock.now, call_later=clock.call_later)


def wait_for(pred, timeout=3.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if pred():
            return True
        time.sleep(0.02)
    return False


def test_hold_ms_is_duration_plus_150_capped_at_75s():
    cfg = {"slack_ms": 150, "max_ms": 75_000}
    assert pttmod.hold_ms(1.0, cfg) == 1_150
    assert pttmod.hold_ms(0, cfg) == 150
    assert pttmod.hold_ms(120.0, cfg) == 75_000


def test_assert_ptt_key_refuses_y_and_anything_but_t():
    pttmod.assert_ptt_key("T")
    pttmod.assert_ptt_key("t")
    with pytest.raises(ValueError, match="(?i)never Y"):
        pttmod.assert_ptt_key("Y")
    with pytest.raises(ValueError, match="(?i)never Y"):
        pttmod.assert_ptt_key("y")
    with pytest.raises(ValueError, match="must be T"):
        pttmod.assert_ptt_key("space")


def test_hold_posts_down_then_up_after_clip_plus_slack():
    clock, helper = FakeClock(), FakeHelper()
    h = holder(clock, helper)
    h.hold(1.0, "t_confirm")
    assert helper.calls == ["http://127.0.0.1:8776/down"]
    assert h.status()["held"] is True
    clock.advance(1.149)
    assert helper.calls == ["http://127.0.0.1:8776/down"]
    clock.advance(0.002)
    assert helper.calls[-1] == "http://127.0.0.1:8776/up"
    assert h.status()["held"] is False
    assert h.status()["holds"] == 0


def test_overlap_keeps_t_until_the_last_clip_ends():
    clock, helper = FakeClock(), FakeHelper()
    h = holder(clock, helper)
    h.hold(1.0, "a")
    clock.advance(0.4)
    h.hold(1.0, "b")
    assert helper.calls == ["http://127.0.0.1:8776/down"]
    assert h.status()["holds"] == 2
    clock.advance(0.76)  # a expires at 1.150; b still running
    assert h.status()["held"] is True
    assert h.status()["holds"] == 1
    assert "/up" not in "".join(helper.calls)
    clock.advance(0.40)  # b expires at 0.4 + 1.150 = 1.550
    assert helper.calls[-1] == "http://127.0.0.1:8776/up"
    assert h.status()["held"] is False


def test_long_clip_is_hard_capped_at_75s():
    clock, helper = FakeClock(), FakeHelper()
    h = holder(clock, helper)
    h.hold(180.0, "song")
    clock.advance(74.999)
    assert h.status()["held"] is True
    clock.advance(0.002)
    assert helper.calls[-1] == "http://127.0.0.1:8776/up"
    assert h.status()["held"] is False


def test_unreachable_helper_still_accepts_hold_and_logs(caplog):
    clock, helper = FakeClock(), FakeHelper(fail=True)
    h = holder(clock, helper)
    with caplog.at_level(logging.WARNING, logger="director.ptt"):
        h.hold(1.0, "t_confirm")
    assert h.status()["held"] is True  # session is tracked so a later up is attempted
    assert "unreachable" in caplog.text.lower() or "refused" in caplog.text.lower() or "ptt" in caplog.text.lower()


def test_disabled_holder_does_not_post():
    clock, helper = FakeClock(), FakeHelper()
    h = holder(clock, helper, enabled=False)
    h.hold(1.0, "t_confirm")
    clock.advance(5)
    assert helper.calls == []
    assert h.status()["held"] is False


def test_release_sends_up_only_if_director_held():
    clock, helper = FakeClock(), FakeHelper()
    h = holder(clock, helper)
    h.release()
    assert helper.calls == []
    h.hold(5.0, "t_horn")
    h.release()
    assert helper.calls == ["http://127.0.0.1:8776/down", "http://127.0.0.1:8776/up"]
    assert h.status()["held"] is False


def test_urls_are_t_only_never_y():
    clock, helper = FakeClock(), FakeHelper()
    h = holder(clock, helper)
    h.hold(0.1, "x")
    h.release()
    joined = " ".join(helper.calls)
    assert "Y" not in joined
    assert "/down" in joined and "/up" in joined


def test_validate_config_refuses_ptt_key_y():
    cfg = dmod.deep_merge(dmod.load_config(), {"ptt": {"key": "Y"}})
    with pytest.raises(ValueError, match="(?i)never Y"):
        dmod.validate_config(cfg)


def test_validate_config_refuses_non_loopback_ptt_url():
    cfg = dmod.deep_merge(dmod.load_config(), {"ptt": {"url": "http://10.0.0.1:8776"}})
    with pytest.raises(ValueError, match="127.0.0.1|localhost"):
        dmod.validate_config(cfg)


@pytest.fixture
def director_ptt(monkeypatch, tmp_path):
    monkeypatch.setattr(dmod, "CONFIG_USER", tmp_path / "config.json")
    monkeypatch.setattr(dmod.Director, "_reactive_loop", lambda self: None)
    monkeypatch.setattr(dmod.Director, "apply_hud_settings", lambda self: None)
    cfg = dmod.load_config()
    cfg["engine"]["type"] = "demo"
    cfg["streamlabs"]["enabled"] = False
    clock, helper = FakeClock(), FakeHelper()
    d = dmod.Director(cfg)
    d.ptt = holder(clock, helper)
    d._ptt_clock = clock
    d._ptt_helper = helper
    yield d
    d.closed.set()
    d.ptt.release()


def test_explicit_deck_play_holds_t_for_clip_duration(director_ptt):
    d = director_ptt
    d.play("t_confirm", "deck")
    assert "t_confirm" in d.engine.status()["playing"]
    assert d._ptt_helper.calls == ["http://127.0.0.1:8776/down"]
    d._ptt_clock.advance(1.0 + 0.150 + 0.01)
    assert d._ptt_helper.calls[-1] == "http://127.0.0.1:8776/up"


def test_explicit_play_still_works_when_helper_is_down(director_ptt, caplog):
    d = director_ptt
    d._ptt_helper.fail = True
    with caplog.at_level(logging.WARNING):
        d.play("t_confirm", "deck")
    assert "t_confirm" in d.engine.status()["playing"]


@pytest.mark.parametrize("evt, clip", [
    ({"type": "kill", "state": {"streak": 1, "multi": 1}}, "t_confirm"),
    ({"type": "kill", "state": {"streak": 3, "multi": 2}}, "t_impact"),
    ({"type": "kill", "state": {"streak": 5, "multi": 3}}, "t_horn"),
    ({"type": "death", "state": {}}, "t_kia"),
    ({"type": "win", "state": {}}, "t_secured"),
    ({"type": "downed", "state": {}}, "t_heartbeat"),
    ({"type": "kill", "state": {"streak": 1, "multi": 1}, "test": True}, "t_confirm"),
])
def test_auto_hud_events_play_but_do_not_hold_t(director_ptt, evt, clip):
    d = director_ptt
    d.on_hud_event(evt)
    assert clip in d.engine.status()["playing"]
    assert d._ptt_helper.calls == []
    assert d.ptt.status()["held"] is False


def test_combo_plays_but_does_not_hold_t(director_ptt):
    d = director_ptt
    d.combo("airstrike")
    assert wait_for(lambda: "t_incoming" in d.engine.status()["playing"])
    time.sleep(0.05)
    assert d._ptt_helper.calls == []
    assert d.ptt.status()["held"] is False


def test_play_from_combo_or_auto_origin_does_not_hold_t(director_ptt):
    d = director_ptt
    d.play("t_confirm", "combo")
    d.play("t_kia", "auto:death")
    assert "t_confirm" in d.engine.status()["playing"]
    assert "t_kia" in d.engine.status()["playing"]
    assert d._ptt_helper.calls == []


def test_stop_all_releases_t_after_an_explicit_tap(director_ptt):
    d = director_ptt
    d.play("t_horn", "deck")
    d.stop_all()
    assert d._ptt_helper.calls[-1] == "http://127.0.0.1:8776/up"
    assert d.ptt.status()["held"] is False
    assert d.engine.status()["playing"] == []


def test_stop_all_after_combo_does_not_press_t(director_ptt):
    d = director_ptt
    d.combo("airstrike")
    assert wait_for(lambda: "t_incoming" in d.engine.status()["playing"])
    d.stop_all()
    assert d._ptt_helper.calls == []
    assert d.engine.status()["playing"] == []
