"""Reads Wardogs HUD text with the built-in Windows OCR engine and turns it into kill / death events.

Signals (calibrated on Wardogs highlight clips, 3440x1440 borderless):
  kill  -> "KILL CONFIRMED" lines that stack under the crosshair (one line per kill)
  death -> "RESPAWNING IN ..." countdown (only shows if you were NOT revived)
  downed / revived -> "GIVE UP / CALL FOR HELP" prompt appears / clears without a respawn (info only, not counted).
                      A menu/inventory/map hiding the prompt, or the game losing focus, is NOT a revive.
  win   -> end-of-match scoreboard headed "VICTORY" (DEFEAT and "<TEAM> WINS" splashes are ignored)
  cash  -> account balance from the top-right money readout ("$47,396  $200,699  140" = the game's own session
           delta, balance, level). The balance is the RIGHT-MOST $ amount of that header row (Oct 18; it used to be
           the largest, which picked up the session delta whenever OCR missed the balance). It updates live in
           matches and menus. The server shows balance now minus balance at the start as "stream profit".
"""
import asyncio, re, time
from PIL import Image, ImageOps
from winrt.windows.media.ocr import OcrEngine
from winrt.windows.graphics.imaging import SoftwareBitmap, BitmapPixelFormat
from winrt.windows.storage.streams import DataWriter

# Regions as fractions of the *game* rect (see layout.py / games/wardogs.json): (left, top, right, bottom)
REGIONS = {
    "confirm": (0.40, 0.66, 0.60, 0.88),  # tall enough for 5+ stacked lines
    "downed": (0.38, 0.86, 0.64, 0.94),
    "center": (0.15, 0.10, 0.85, 0.70),
    "win": (0.28, 0.06, 0.72, 0.36),  # big VICTORY / DEFEAT header
    "respawn": (0.30, 0.36, 0.70, 0.58),  # "RESPAWNING IN 5..." on black
    "damagelog": (0.86, 0.60, 1.00, 0.78),  # "VIEW DAMAGE LOG": on screen for the whole down, even mid-revive
    "cash": (0.82, 0.00, 1.00, 0.075),  # money readout in the top-right header
}

# (x, y, w, h) of the game inside the captured frame. None = the frame is the game
# (live window capture). A 1920x1080 letterboxed stream recording sets this to the
# ultrawide game band so the same fractional regions still hit the kill feed.
_FRAME_GAME_RECT = None
_NEVER = re.compile(r"(?!x)x")


def set_frame_game_rect(rect):
    """Anchor OCR crops to a game rect in captured-frame pixels, or None for full frame."""
    global _FRAME_GAME_RECT
    if rect is None:
        _FRAME_GAME_RECT = None
        return
    _FRAME_GAME_RECT = tuple(int(v) for v in rect)

# OCR is noisy on thin HUD text, so match loosely, but not so loosely that a menu "CONFIRM" button, "CONFIRM PURCHASE",
# "CONFIRMATION" or "SKILL CONTROL" counts as a kill: CONFIRM must run on into the "ED" of "CONFIRMED", and the
# "KILL CON..." alternative must start a word and must not be CON-T(rol / ribution / act).
RE_CONFIRM = re.compile(r"(C[O0C]N?F[I1lL|]R[MHN]?[E3D]|NF[I1lL|]R[MHN]?[E3D]|(?<![A-Z])[KR][I1lL|]{1,3}[\s.>]*[CE][O0CD]N(?!T))", re.I)
# Cheap "something that could be the banner" hint on the first (gray) read: decides whether the other two
# preprocessing variants are worth running this frame.
RE_CONFIRM_HINT = re.compile(r"K[I1lL|]L|[I1lL|]LL|C[O0C]NF|[O0]NF[I1lL|]|NF[I1lL|]R|F[I1lL|]RM|[MN][E3]D|[KR][I1lL|]{1,3}[\s.>]*[CE][O0C]", re.I)
# Match-to-match loading screen: "// DEPLOYING... PLEASE STANDBY" in a box at the centre of the screen.
RE_LOADING = re.compile(r"ST[A4]ND\s*BY|PLE[A4]SE\s*ST[A4]ND|//\s*DEPL[O0]Y[I1l|]NG", re.I)
RE_WIN = re.compile(r"V[I1l|]CT[O0]RY", re.I)
# "RESPAWNING IN 4..." on black = a real death, on its own.
RE_RESPAWN = re.compile(r"RESP[A4]WN[I1l|]NG|SP[A4]WN[I1l|]NG\s*[I1l|]N", re.I)
# The Deployment Board (map + SPAWN button) also opens at the APC / spawn point while alive, so these only
# count as a death if we saw you go down first (bled out straight to the board).
RE_RESPAWN_IF_DOWNED = re.compile(r"RESP[A4]WN|DEPL[O0]YMENT\s*B[O0]ARD", re.I)
RE_DAMAGELOG = re.compile(r"DAMAGE\s*L[O0]G|V[I1l]EW\s*DAMAGE", re.I)
RE_CASH = re.compile(r"(-?)\s?\$\s?(\d{1,3}(?:,\d{3})+)")
RE_DOWNED = re.compile(r"G[I1l]VE\s*U|F[O0]R\s*HEL|CALL\s*F[O0]R", re.I)
# Full-screen UI (inventory, map, pause/settings, scoreboard) that can hide the downed prompt.
RE_MENU = re.compile(r"INVENT[O0]RY|BACKPACK|L[O0]AD[O0]UT|EQUIP|SETTINGS|[O0]PTI[O0]NS|RESUME|SC[O0]REB[O0]ARD"
                     r"|LEAVE\s*MATCH|QUIT|KEYBIND|CONTR[O0]LS|AUDI[O0]|GRAPHICS|DR[O0]P\s*ITEM", re.I)

_DEFAULT_REGIONS = {k: tuple(v) for k, v in REGIONS.items()}
_DEFAULT_RE = {
    "confirm": RE_CONFIRM,
    "confirm_hint": RE_CONFIRM_HINT,
    "loading": RE_LOADING,
    "win": RE_WIN,
    "respawn": RE_RESPAWN,
    "respawn_if_downed": RE_RESPAWN_IF_DOWNED,
    "damagelog": RE_DAMAGELOG,
    "downed": RE_DOWNED,
    "menu": RE_MENU,
    "cash": RE_CASH,
}


def apply_detect_profile(profile):
    """Replace OCR regions and keywords from a games/*.json profile. Restores Wardogs defaults if detect is omitted."""
    global REGIONS, RE_CONFIRM, RE_CONFIRM_HINT, RE_LOADING, RE_WIN, RE_RESPAWN, RE_RESPAWN_IF_DOWNED, RE_DAMAGELOG, RE_DOWNED, RE_MENU, RE_CASH
    det = (profile or {}).get("detect") if isinstance(profile, dict) else None
    if not det:
        REGIONS = dict(_DEFAULT_REGIONS)
        RE_CONFIRM = _DEFAULT_RE["confirm"]
        RE_CONFIRM_HINT = _DEFAULT_RE["confirm_hint"]
        RE_LOADING = _DEFAULT_RE["loading"]
        RE_WIN = _DEFAULT_RE["win"]
        RE_RESPAWN = _DEFAULT_RE["respawn"]
        RE_RESPAWN_IF_DOWNED = _DEFAULT_RE["respawn_if_downed"]
        RE_DAMAGELOG = _DEFAULT_RE["damagelog"]
        RE_DOWNED = _DEFAULT_RE["downed"]
        RE_MENU = _DEFAULT_RE["menu"]
        RE_CASH = _DEFAULT_RE["cash"]
        return
    regions = det.get("regions")
    REGIONS = {k: tuple(float(x) for x in v) for k, v in regions.items()} if regions else dict(_DEFAULT_REGIONS)
    kws = det.get("keywords") or {}

    def rx(key):
        s = kws.get(key)
        if not s:
            return _DEFAULT_RE[key] if not regions else _NEVER
        return re.compile(s, re.I)

    RE_CONFIRM = rx("confirm")
    # A profile without its own hint pattern escalates every frame (all three variants), as before the adaptive read.
    hint = kws.get("confirm_hint")
    RE_CONFIRM_HINT = re.compile(hint, re.I) if hint else (None if regions else _DEFAULT_RE["confirm_hint"])
    RE_LOADING = rx("loading")
    RE_WIN = rx("win")
    RE_RESPAWN = rx("respawn")
    RE_RESPAWN_IF_DOWNED = rx("respawn_if_downed")
    RE_DAMAGELOG = rx("damagelog")
    RE_DOWNED = rx("downed")
    RE_MENU = rx("menu")
    RE_CASH = rx("cash")


_engine = OcrEngine.try_create_from_user_profile_languages()
_loop = asyncio.new_event_loop()


def ocr_lines(img):
    """Return OCR'd text lines for a PIL image."""
    img = img.convert("RGBA")
    w, h = img.size
    dw = DataWriter()
    dw.write_bytes(img.tobytes())
    sb = SoftwareBitmap.create_copy_from_buffer(dw.detach_buffer(), BitmapPixelFormat.BGRA8, w, h)
    res = _loop.run_until_complete(_engine.recognize_async(sb))
    return [ln.text for ln in res.lines]


def region(frame, name):
    W, H = frame.size
    if _FRAME_GAME_RECT:
        gx, gy, gw, gh = _FRAME_GAME_RECT
    else:
        gx, gy, gw, gh = 0, 0, W, H
    gh = max(int(gh), 1)
    gw = max(int(gw), 1)
    if name not in REGIONS:
        return frame.crop((gx, gy, gx + 1, gy + 1))
    l, t, r, b = REGIONS[name]
    img = frame.crop((int(gx + l * gw), int(gy + t * gh), int(gx + r * gw), int(gy + b * gh)))
    scale = 2.4 * 802 / gh if gh < 1200 else 1.35 * 1440 / gh  # clips are 802 px tall, live is 1440
    return img.resize((max(1, int(img.width * scale)), max(1, int(img.height * scale))), Image.LANCZOS)


def v_gray(c):
    return ImageOps.autocontrast(c.convert("L")).convert("RGBA")


def v_inv(c):
    return ImageOps.invert(ImageOps.autocontrast(c.convert("L"), cutoff=2)).convert("RGBA")


def v_thr(c):
    return c.convert("L").point(lambda v: 0 if v > 170 else 255).convert("RGBA")


def _has_text(lines):
    """True if an OCR read came back with anything that looks like words (3+ letters)."""
    return any(re.search(r"[A-Za-z]{3,}", ln) for ln in lines)


def count_confirm(frame, full=False):
    """KILL CONFIRMED lines under the crosshair. The gray read goes first; the inverted and thresholded reads
    (which only exist to rescue a gray read that missed) run only when `full` is set (a periodic safety pass or a
    burst already under way), when gray found a line, or when gray's text looks like part of the banner. In plain
    gameplay that is one OCR read per frame instead of three."""
    c = region(frame, "confirm")
    lines = ocr_lines(v_gray(c))
    best, seen = sum(1 for s in lines if RE_CONFIRM.search(s)), [lines]
    if full or best or RE_CONFIRM_HINT is None or RE_CONFIRM_HINT.search(" ".join(lines)):
        for fn in (v_inv, v_thr):
            lines = ocr_lines(fn(c))
            seen.append(lines)
            best = max(best, sum(1 for s in lines if RE_CONFIRM.search(s)))
    return best, seen


# Lower-right hint-region text read by downed_cues() this frame. The game status line reuses it (pilot / seat key
# hints), so it costs no extra OCR. Detector.feed() clears it before each frame; only the detector thread uses it.
SIDE_TEXT = []


def downed_cues(frame, full=False):
    """True if the downed UI is up: the GIVE UP prompt OR the VIEW DAMAGE LOG panel. Each region is read through
    the gray variant first; the inverted variant only runs for `full` passes or when gray returned word-like text."""
    down, text = is_downed(frame, full)
    if down:
        return True, text
    c = region(frame, "damagelog")
    for i, fn in enumerate((v_gray, v_inv)):
        lines = ocr_lines(fn(c))
        t = " ".join(lines)
        if i == 0:
            SIDE_TEXT.append(t)
        elif t.strip():
            SIDE_TEXT.append(t)
        if RE_DAMAGELOG.search(t):
            return True, t
        if i == 0 and not (full or _has_text(lines)):
            break
    return False, ""


# ---- money readout (rewritten Oct 18) ----
# Header layouts:   [session delta][arrow] [BALANCE]                      in a match
#                   [session delta][arrow] [BALANCE] [skull][level]       lobby
#                   [BALANCE] [icon] [gold] n [skull][level]              store / other menus
# The old reader took the LARGEST unsigned amount, so when OCR missed the balance (the "$1" of "$159,647" often
# reads as "5") it reported the session delta instead -> fake dips, and the real balance coming back counted as
# ~100k of "income". Now the balance is the RIGHT-MOST $ amount of the header row; a lone amount is only taken when
# its position says it is the balance.
RE_CASH_AMT = re.compile(r"([+-]?)([$S])(\d{1,3}(?:,\d{3})*)(,?)(?!\d)")
RE_CASH_TAIL = re.compile(r"^\d{3}(?:,\d{3})*$")
RE_PLAIN_NUM = re.compile(r"^\d{1,3}$")
CASH_HEADER_MAX_Y = 0.78   # popups ("CONTROL ZONE PRESENCE +$160") sit lower in the region
CASH_BALANCE_X = 0.76      # match layout: balance centre ~0.86 of the region width, delta ~0.60-0.65
CASH_MENU_X = 0.52         # lobby layout: delta ~0.41, balance ~0.61, level ~0.84


def ocr_words(img):
    """[(text, x_centre, y_centre)] as fractions of the image, in OCR reading order."""
    img = img.convert("RGBA")
    w, h = img.size
    dw = DataWriter()
    dw.write_bytes(img.tobytes())
    sb = SoftwareBitmap.create_copy_from_buffer(dw.detach_buffer(), BitmapPixelFormat.BGRA8, w, h)
    res = _loop.run_until_complete(_engine.recognize_async(sb))
    out = []
    for ln in res.lines:
        for word in ln.words:
            r = word.bounding_rect
            out.append((word.text, (r.x + r.width / 2) / w, (r.y + r.height / 2) / h))
    return out


def parse_cash(words):
    """-> (amounts, plains). amounts: [(x, sign, value, grouped)] left->right; plains: x of $-less 1-3 digit numbers
    (level, counts). '$' / '-$' tokens are joined to the next token, '$18,' + '194' is joined, junk around a token
    ("$47,047+", "?$78,614", "$5,849k") is ignored."""
    row = [(t.replace(" ", ""), x) for t, x, y in words if y <= CASH_HEADER_MAX_Y]
    amounts, plains, i = [], [], 0
    while i < len(row):
        t, x = row[i]
        if t in ("$", "-$", "-", "S", "-S") and i + 1 < len(row):
            t, x = t + row[i + 1][0], row[i + 1][1]
            i += 1
        m = RE_CASH_AMT.search(t)
        if m and m.group(4) and i + 1 < len(row) and RE_CASH_TAIL.match(row[i + 1][0]):
            t = t[:m.end()] + row[i + 1][0]
            i += 1
            m = RE_CASH_AMT.search(t)
        if m:
            sign, cur, digits, _ = m.groups()
            grouped = "," in digits
            if cur == "$" or grouped:  # 'S' only stands in for '$' before a grouped number
                amounts.append((x, sign, int(digits.replace(",", "")), grouped))
        elif RE_PLAIN_NUM.match(t):
            plains.append(x)
        i += 1
    return sorted(amounts), plains


def classify_cash(amounts, plains):
    """Balance from one OCR pass -> (value or None, how)."""
    if not amounts:
        return None, "none"
    x, sign, v, grouped = amounts[-1]
    if sign or not grouped:
        return None, "rightmost is the delta/partial"
    if len(amounts) >= 2:
        return v, "pair"
    if x >= CASH_BALANCE_X:
        return v, "right"
    right_plains = sum(1 for p in plains if p > x + 0.1)
    if (x >= CASH_MENU_X and right_plains >= 1) or (x >= 0.25 and right_plains >= 2):
        return v, "menu"
    return None, "lone amount in the delta position"


def life_delta(amounts):
    """The game's own money counter left of the balance ("-$13,340  $44,590"): spend + earnings since this life's
    deploy, reset to $0 at death. Unlocks never move it, so the balance falling by more than this counter is an
    unlock. Only valid on a "pair" reading. -> signed int or None."""
    if len(amounts) < 2:
        return None
    x, sign, v, grouped = amounts[-2]
    return -v if sign == "-" else v


def read_cash_full(frame):
    """-> (balance, how, life) where life = per-life counter when 2 of 3 OCR passes agree on it, else None."""
    c = region(frame, "cash")
    vals, hows, lives = [], [], []
    for fn in (v_gray, v_inv, v_thr):
        amounts, plains = parse_cash(ocr_words(fn(c)))
        v, how = classify_cash(amounts, plains)
        if v is not None:
            vals.append(v)
            hows.append(how)
            lives.append(life_delta(amounts) if how == "pair" else None)
    for v, how in zip(vals, hows):
        if vals.count(v) >= 2:
            agree = [l for vv, l in zip(vals, lives) if vv == v and l is not None]
            life = next((l for l in agree if agree.count(l) >= 2), None)
            return v, how, life
    return None, "no agreement", None


def read_cash(frame):
    """Account balance from the top-right header -> (value, how) or (None, why). Two of three OCR passes must agree."""
    v, how, _ = read_cash_full(frame)
    return v, how


def looks_chopped(cur, v, tol=3_000):
    """v is cur with its leading digit(s) lost ("$56,142" read as "$6,142"): not a purchase."""
    k = len(str(v))
    return v < cur and cur >= 10 ** k and abs(v - cur % 10 ** k) <= tol


REVIVE_RING_MIN = 0.004   # green share of the downed strip that means "a teammate is reviving you"


def ring_fraction(frame):
    """Share of bright-green pixels in the downed-prompt strip. While a teammate revives you the game swaps the
    GIVE UP / CALL FOR HELP prompt for a green progress ring there, for up to ~20 s, and no text is left to read.
    Pure pixel maths on a small crop (no OCR); 0.0 when numpy or the crop is unavailable."""
    try:
        import numpy as np
        W, H = frame.size
        l, t, r, b = REGIONS["downed"]
        gx, gy, gw, gh = _FRAME_GAME_RECT if _FRAME_GAME_RECT else (0, 0, W, H)
        crop = frame.crop((int(gx + l * gw), int(gy + t * gh), int(gx + r * gw), int(gy + b * gh)))
        a = np.asarray(crop.convert("RGB"), dtype=np.int16)[::2, ::2]
        red, green, blue = a[..., 0], a[..., 1], a[..., 2]
        return float(((green > 140) & (green - red > 60) & (green - blue > 40)).mean())
    except Exception:
        return 0.0


def is_reviving(frame):
    return ring_fraction(frame) >= REVIVE_RING_MIN


def is_occluded(frame):
    """True when a full-screen menu/inventory/map covers the HUD. The 3D world yields almost no OCR words;
    menus yield many lines or a known menu keyword. Only called while downed, so its cost is bounded."""
    lines = ocr_lines(v_gray(region(frame, "center")))
    wordy = [ln for ln in lines if re.search(r"[A-Za-z]{3,}", ln)]
    return len(wordy) >= 4 or bool(RE_MENU.search(" ".join(lines)))


def is_downed(frame, full=False):
    c = region(frame, "downed")
    for i, fn in enumerate((v_gray, v_inv)):
        lines = ocr_lines(fn(c))
        text = " ".join(lines)
        if RE_DOWNED.search(text):
            return True, text
        if i == 0 and not (full or _has_text(lines)):
            break
    return False, ""


class Detector:
    """Feed frames in order (with timestamps); get 'kill' / 'death' events back."""

    REVIVE_CLEAR_S = 6.0     # downed UI must be gone this long (in visible gameplay) before "revived"
    FEED_GAP_S = 1.5         # a longer gap between frames = game lost focus (alt-tab); restart the grace window
    MAX_DOWN_S = 120.0       # a "revive" this long after the downed prompt was last SEEN is stale; clear silently
                             # (measured from the last sighting, not from going down: a real down can last 3+ minutes)
    # Low-overhead pass (Nov 30): nothing is pending in plain gameplay, so the slow checks run at a relaxed rate.
    DOWNED_IDLE_S = 0.5      # idle rate for the downed check (was every frame)
    WIN_CHECK_S = 2.0        # VICTORY header read (~140 ms of OCR); was 1.0 s. The scoreboard stays up far longer
    RESPAWN_CHECK_S = 1.0    # RESPAWNING IN countdown read (~130 ms of OCR); was 0.5 s. The countdown runs ~5 s
    # Dec 5: the confirm/downed gray read runs every time; the extra preprocessing variants only run in a "full" pass.
    FULL_READ_EVERY_S = 2.0  # safety pass: every variant, so a banner the gray read can't see is still caught
    FULL_HOLD_S = 3.0        # after any sign of a kill banner / downed UI every frame is a full pass (burst logic needs it)
    LOADING_HOLD_S = 2.5     # a loading-screen read stays valid this long (the respawn strip is read once a second)

    def __init__(self, death_lock_s=20.0, burst_gap_s=2.0):
        self.death_lock_s = death_lock_s
        self.burst_gap_s = burst_gap_s
        self.burst_max = 0        # most KILL CONFIRMED lines seen in the current burst
        self.pending = 0
        self.last_confirm_ts = -1e9
        self.downed_hits = 0
        self.downed_active = False
        self.last_downed_ts = -1e9
        self.last_prompt_ts = -1e9   # last time the downed prompt was actually READ (not just held by a menu)
        self.last_downed_check = -1e9
        self.last_full_ts = -1e9
        self.full_until = -1e9
        self.loading_until = -1e9
        self.last_death_ts = -1e9
        self.last_win_check = -1e9
        self.last_win_ts = -1e9
        self.win_hits = 0
        self.respawn_hits = 0
        self.last_respawn_check = -1e9
        self.death_text = ""      # OCR text that triggered the last death (logged)
        self.down_started_ts = -1e9
        self.last_feed_ts = None
        self.last_occl_check = -1e9
        self.occluded = False
        self.last_cash_check = -1e9
        self.cash = None          # last accepted balance
        self.cash_cand = None     # candidate reading and how many checks in a row agreed
        self.cash_cand_n = 0
        self.life = None          # last per-life counter sent to the server
        self.life_cand = None
        self.life_cand_n = 0

    def cash_needed(self, v, how):
        """Checks in a row a new balance reading needs before it is accepted."""
        if self.cash is None:
            return 3 if how == "menu" else 2
        d = abs(v - self.cash)
        if looks_chopped(self.cash, v):
            return 30
        if d > 50_000 or (how == "menu" and d > 20_000):
            return 4
        return 2

    def feed(self, frame, ts=None):
        ts = time.time() if ts is None else ts
        events = []
        # Frames stopped (game unfocused / paused): we know nothing about that stretch, so a downed player
        # must be seen in gameplay for the full grace window again before we call it a revive.
        if self.downed_active and self.last_feed_ts is not None and ts - self.last_feed_ts > self.FEED_GAP_S:
            self.last_downed_ts = ts
        self.last_feed_ts = ts
        # Loading screen between matches ("// DEPLOYING... PLEASE STANDBY"): nothing on it can be a kill, a prompt
        # or a balance, so skip those reads until it is gone (the respawn strip below keeps being read).
        loading = ts < self.loading_until
        full = ts - self.last_full_ts >= self.FULL_READ_EVERY_S or ts < self.full_until
        if full and not loading:
            self.last_full_ts = ts
        if loading:
            n, seen = 0, []
        else:
            n, seen = count_confirm(frame, full=full)
        if n:
            self.full_until = ts + self.FULL_HOLD_S
            self.last_confirm_ts = ts
        elif ts - self.last_confirm_ts > self.burst_gap_s:
            self.burst_max = 0
            self.pending = 0
        if n > self.burst_max:
            if self.pending and n >= self.pending:  # confirmed on two consecutive samples
                new = min(n, self.pending) - self.burst_max
                events += ["kill"] * max(1, new)
                self.burst_max = min(n, self.pending)
                self.pending = 0
            else:
                self.pending = n
        else:
            self.pending = 0
        # ---- wins: end-of-match scoreboard ----
        if ts - self.last_win_check >= self.WIN_CHECK_S:
            self.last_win_check = ts
            wtext = " ".join(ocr_lines(v_gray(region(frame, "win"))))
            if RE_WIN.search(wtext):
                self.win_hits += 1
                if self.win_hits >= 2 and ts - self.last_win_ts > 120:
                    events.append("win")
                    self.last_win_ts = ts
            else:
                self.win_hits = 0
        # ---- downed (info) ----
        SIDE_TEXT.clear()
        # While nothing is pending (not downed, no hit in progress) read it at most every DOWNED_IDLE_S; once a hit is
        # seen it runs every frame as before.
        checked = False
        if loading:
            down, dtext = False, ""
        elif self.downed_active or self.downed_hits or ts - self.last_downed_check >= self.DOWNED_IDLE_S:
            self.last_downed_check = ts
            down, dtext = downed_cues(frame, full=full or self.downed_active or bool(self.downed_hits))
            checked = True
        else:
            down, dtext = False, ""
        side = list(SIDE_TEXT)
        if not checked and not loading:
            pass
        elif down:
            self.full_until = max(self.full_until, ts + self.FULL_HOLD_S)
            self.last_prompt_ts = ts
            self.downed_hits += 1
            self.last_downed_ts = ts
            if self.downed_hits >= 2 and not self.downed_active:
                self.downed_active = True
                self.down_started_ts = ts
                events.append("downed")
        else:
            self.downed_hits = 0
            # Prompt gone while downed: is a menu/inventory/map covering it? Then hold, don't count it.
            if self.downed_active and not loading:
                if ts - self.last_occl_check >= 0.5:
                    self.last_occl_check = ts
                    # A revive in progress replaces the prompt with a green ring (no text). It is a downed UI, not a
                    # revive: hold the grace window, so a revive that gets interrupted does not fire REVIVED first.
                    # The pixel check is far cheaper than the centre-strip OCR, so it goes first.
                    self.occluded = is_reviving(frame) or is_occluded(frame)
                if self.occluded:
                    self.last_downed_ts = ts
        # ---- death: respawn countdown (checked every 0.5 s) ----
        rtext = None
        if ts - self.last_respawn_check >= self.RESPAWN_CHECK_S:
            self.last_respawn_check = ts
            rtext = " ".join(ocr_lines(v_gray(region(frame, "respawn"))))
            if RE_LOADING.search(rtext):
                self.loading_until = ts + self.LOADING_HOLD_S
                if self.downed_active:
                    # Left the match while downed (quit / match over): the new match is not a revive. Clear silently.
                    self.downed_active = False
                    self.downed_hits = 0
                    self.occluded = False
                loading = True
            if RE_RESPAWN.search(rtext) or (self.downed_active and RE_RESPAWN_IF_DOWNED.search(rtext)):
                self.respawn_hits += 1
                if self.respawn_hits >= 2 and ts - self.last_death_ts > self.death_lock_s:
                    events.append("death")
                    self.last_death_ts = ts
                    self.death_text = rtext[:60]
                    self.downed_active = False
            else:
                self.respawn_hits = 0
        # ---- cash: balance readout, checked every 2 s. A new value must read the same several checks in a row
        #      before it counts: 2 normally, 4 for a move over $50k (or a lobby reading moving over $20k),
        #      30 (~1 min) when it looks like the old balance with its leading digit lost ----
        if ts - self.last_cash_check >= 2.0 and not loading:
            self.last_cash_check = ts
            v, how, life = read_cash_full(frame)
            if life is not None:
                if life == self.life_cand:
                    self.life_cand_n += 1
                else:
                    self.life_cand, self.life_cand_n = life, 1
            if v is not None:
                if v == self.cash_cand:
                    self.cash_cand_n += 1
                else:
                    self.cash_cand, self.cash_cand_n = v, 1
                if v != self.cash and self.cash_cand_n >= self.cash_needed(v, how):
                    self.cash = v
                    # how: menu/pair/right. life: the game's per-life counter in the same frame (or None).
                    if life is not None:
                        self.life = life
                    events.append(("cash", v, how, life))
                elif v == self.cash and life is not None and life != self.life and self.life_cand_n >= 2:
                    self.life = life
                    events.append(("cashlife", life))
        # ---- revived: ALL downed UI gone for 6 s of visible gameplay (tolerates white-flash / blur frames,
        #      menus, alt-tab) and no respawn countdown ----
        if self.downed_active and not down and ts - self.last_downed_ts > self.REVIVE_CLEAR_S \
                and self.respawn_hits == 0 and ts - self.last_death_ts > self.REVIVE_CLEAR_S:
            self.downed_active = False
            self.occluded = False
            if ts - self.last_prompt_ts <= self.MAX_DOWN_S:
                events.append("revived")
        return events, {"confirm": n, "confirm_lines": seen, "downed": dtext, "death_text": self.death_text,
                        "occluded": self.occluded if self.downed_active else False,
                        # status line: text already read this frame, None = not read this frame
                        "respawn_text": rtext, "side_text": " | ".join(side) if side else None}
