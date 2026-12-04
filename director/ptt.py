"""Hold Wardogs proximity voice (T) while an explicit deck/pad tap plays to the mic.

Auto kill/death, combos, and HUD triggers must never call this: those clips are for
the stream and the Protocol HUD overlay, not in-game voice.

Talks to the local HAVEN PTT helper (`ptt_t_server.py` on 127.0.0.1:8776) — the same
process Companion button 8/0/1 posts to. The helper injects T (never Y), caps at 75 s,
and skips keyup while T is physically down. This module owns tap ref-counting.

Fail-safe: if the helper is unreachable, the caller still plays the clip.
"""
from __future__ import annotations

import logging
import threading
import time
import urllib.error
import urllib.request
from typing import Callable
from urllib.parse import urlparse

LOG = logging.getLogger("director.ptt")

TAP_ORIGIN = "deck"  # HTTP /play/ and the Director UI pads; never combo or auto:*
DEFAULT_URL = "http://127.0.0.1:8776"
DEFAULT_SLACK_MS = 150
DEFAULT_MAX_MS = 75_000
FALLBACK_SECONDS = 4.0

PostFn = Callable[[str, float], None]
NowFn = Callable[[], float]
CancelFn = Callable[[], None]
CallLaterFn = Callable[[float, Callable[[], None]], CancelFn]


def assert_ptt_key(key: str) -> None:
    normalized = (key or "").strip().upper()
    if normalized == "Y":
        raise ValueError("PTT must hold T (local/proximity). Never Y (squad chat).")
    if normalized != "T":
        raise ValueError(f"PTT key must be T, not {key}")


def hold_ms(duration_s: float, cfg: dict) -> int:
    slack = int(cfg.get("slack_ms", DEFAULT_SLACK_MS))
    max_ms = int(cfg.get("max_ms", DEFAULT_MAX_MS))
    raw = max(0.0, float(duration_s)) * 1000.0 + slack
    return int(min(max_ms, raw))


def should_hold_ptt(origin: str) -> bool:
    """True only for an explicit deck/pad tap (Director /play/)."""
    return origin == TAP_ORIGIN


def validate_ptt(cfg: dict) -> None:
    if not cfg:
        return
    if not isinstance(cfg, dict):
        raise ValueError("ptt must be an object")
    assert_ptt_key(str(cfg.get("key", "T")))
    url = str(cfg.get("url", DEFAULT_URL)).strip()
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    if parsed.scheme != "http" or host not in ("127.0.0.1", "localhost"):
        raise ValueError("ptt.url must be http://127.0.0.1 or http://localhost")
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ValueError("ptt.url must be a bare loopback http URL")
    slack = int(cfg.get("slack_ms", DEFAULT_SLACK_MS))
    max_ms = int(cfg.get("max_ms", DEFAULT_MAX_MS))
    if not 0 <= slack <= 5_000:
        raise ValueError("ptt.slack_ms must be 0..5000")
    if not 1 <= max_ms <= DEFAULT_MAX_MS:
        raise ValueError("ptt.max_ms must be 1..75000")


def http_post(url: str, timeout: float) -> None:
    req = urllib.request.Request(url, data=b"", method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        resp.read()


def _thread_call_later(delay: float, fn: Callable[[], None]) -> CancelFn:
    timer = threading.Timer(delay, fn)
    timer.daemon = True
    timer.start()
    return timer.cancel


class PttHolder:
    def __init__(
        self,
        cfg: dict | None = None,
        post: PostFn | None = None,
        now: NowFn | None = None,
        call_later: CallLaterFn | None = None,
    ):
        self.lock = threading.RLock()
        self.post_fn = post or http_post
        self.now = now or time.monotonic
        self.call_later = call_later or _thread_call_later
        self.holds: list[dict] = []
        self.held = False
        self.started_at: float | None = None
        self._cancel: CancelFn | None = None
        self._helper_down = False
        self._warned = False
        self.configure(cfg or {})

    def configure(self, cfg: dict) -> None:
        validate_ptt(cfg)
        with self.lock:
            self.cfg = dict(cfg or {})
            self.enabled = bool(self.cfg.get("enabled", True))
        if not self.enabled:
            self.release()

    def status(self) -> dict:
        with self.lock:
            return {
                "held": self.held,
                "holds": len(self.holds),
                "enabled": self.enabled,
                "clip": self.holds[-1]["clip"] if self.holds else None,
            }

    def hold(self, duration_s: float, clip_id: str | None = None) -> None:
        """Best-effort. Never raises."""
        if not self.enabled:
            return
        t = self.now()
        need_down = False
        with self.lock:
            self._drop_expired(t)
            until = t + hold_ms(duration_s, self.cfg) / 1000.0
            if self.started_at is None:
                self.started_at = t
            cap = self.started_at + int(self.cfg.get("max_ms", DEFAULT_MAX_MS)) / 1000.0
            until = min(until, cap)
            if until <= t:
                return
            self.holds.append({"until": until, "clip": clip_id})
            already = self.held
            self.held = True
            self._arm(t)
            need_down = (not already) or (not self._helper_down)
        if need_down and self._post("down"):
            self._helper_down = True

    def release(self) -> None:
        """Release Director's own holds. Never raises. Does not run if we never went down."""
        with self.lock:
            was = self.held
            self._clear_session()
        if was:
            if self._post("up"):
                self._helper_down = False

    def _max_s(self) -> float:
        return int(self.cfg.get("max_ms", DEFAULT_MAX_MS)) / 1000.0

    def _drop_expired(self, t: float) -> None:
        if self.started_at is not None and t >= self.started_at + self._max_s():
            self.holds = []
            return
        self.holds = [h for h in self.holds if h["until"] > t]

    def _clear_session(self) -> None:
        self.holds = []
        self.held = False
        self.started_at = None
        if self._cancel:
            self._cancel()
            self._cancel = None

    def _arm(self, t: float) -> None:
        if self._cancel:
            self._cancel()
            self._cancel = None
        if not self.holds or self.started_at is None:
            return
        nxt = min(min(h["until"] for h in self.holds), self.started_at + self._max_s())
        self._cancel = self.call_later(max(0.0, nxt - t), self._on_expiry)

    def _on_expiry(self) -> None:
        t = self.now()
        with self.lock:
            self._drop_expired(t)
            if self.holds:
                self._arm(t)
                return
            was = self.held
            self._clear_session()
        if was and self._post("up"):
            self._helper_down = False

    def _urls(self, action: str) -> str:
        base = str(self.cfg.get("url", DEFAULT_URL)).rstrip("/")
        path = self.cfg.get("down_path", "/down") if action == "down" else self.cfg.get("up_path", "/up")
        path = path if str(path).startswith("/") else f"/{path}"
        return base + path

    def _post(self, action: str) -> bool:
        url = self._urls(action)
        timeout = float(self.cfg.get("timeout_s", 0.4))
        try:
            self.post_fn(url, timeout)
            return True
        except (OSError, urllib.error.URLError, TimeoutError) as err:
            if not self._warned:
                LOG.warning("PTT helper unreachable; clip still plays (%s)", err)
                self._warned = True
            else:
                LOG.debug("PTT helper still unreachable (%s)", err)
            return False
        except Exception as err:
            LOG.warning("PTT helper unreachable; clip still plays (%s)", err)
            self._warned = True
            return False
