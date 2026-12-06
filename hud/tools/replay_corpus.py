"""Replay saved OCR text through the real Detector state machine and count OCR reads. Offline, any OS, no OCR engine.

Usage:  python tools/replay_corpus.py corpus.jsonl            (HUD_DIR=<other hud folder> to compare two versions)
Input is the jsonl written by tools/ocr_corpus.py: one record per frame ("<recording>_<n>.jpg", one frame every 4 s).
Each stored frame is fed SUB (16) times, 0.25 s apart, as a static screen at 4 fps, so the read counts are per second
of live capture and the grace windows (6 s revive, 2 s full pass) behave as they do live. Prints every detector event
and the OCR reads per frame / per second. Note: the stub removes the OCR engine, so tesseract noise on 3D scenes
is filtered out of the "center" strip with a dictionary (when /usr/share/dict/words exists)."""
import sys, os, json, re, types, collections
HUD = os.environ.get("HUD_DIR") or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HUD)
for name in ("winrt", "winrt.windows", "winrt.windows.media", "winrt.windows.media.ocr", "winrt.windows.graphics",
             "winrt.windows.graphics.imaging", "winrt.windows.storage", "winrt.windows.storage.streams"):
    sys.modules.setdefault(name, types.ModuleType(name))
sys.modules["winrt.windows.media.ocr"].OcrEngine = types.SimpleNamespace(try_create_from_user_profile_languages=lambda: None)
sys.modules["winrt.windows.graphics.imaging"].SoftwareBitmap = object
sys.modules["winrt.windows.graphics.imaging"].BitmapPixelFormat = types.SimpleNamespace(BGRA8=0)
sys.modules["winrt.windows.storage.streams"].DataWriter = object
import wardogs_detect as wd

WORDS = set(w.strip().lower() for w in open("/usr/share/dict/words")) if os.path.exists("/usr/share/dict/words") else None
SUB = int(os.environ.get("SUB", "16"))
REC = {}
CALLS = collections.Counter()

class Img:  # (rec, region, variant)
    def __init__(self, name, variant=None): self.name, self.variant = name, variant

def install():
    wd.region = lambda f, name: Img(name)
    wd.v_gray = lambda c: Img(c.name, "gray")
    wd.v_inv = lambda c: Img(c.name, "inv")
    wd.v_thr = lambda c: Img(c.name, "thr")
    def ocr_lines(img):
        CALLS[img.name + "_" + (img.variant or "")] += 1
        key = {"damagelog": "dlog"}.get(img.name, img.name) + "_" + (img.variant or "gray")
        if key not in REC and key.endswith("_inv"): key = key[:-4] + "_gray"
        if key not in REC and key.endswith("_thr"): key = key[:-4] + "_gray"
        lines = list(REC.get(key, []))
        if img.name == "center" and WORDS is not None:   # tesseract hallucinates "words" on 3D scenes; WinRT returns ~nothing. Keep real words only.
            lines = [l for l in lines if sum(1 for w in re.findall(r"[A-Za-z]{4,}", l) if w.lower() in WORDS) >= 1]
        return lines
    wd.ocr_lines = ocr_lines
    wd.read_cash_full = lambda f: (None, "none", None)
    wd.is_reviving = lambda f: REC.get("green", 0.0) >= wd.REVIVE_RING_MIN   # green revive ring share, saved by ocr_corpus.py

def tstamp(f):
    m = re.match(r"(\d{4}-\d\d-\d\d)_(\d\d)-(\d\d)-(\d\d)_(\d+)\.jpg", f)
    return int(m.group(5)) * 4.0, m.group(1) + " " + m.group(2) + ":" + m.group(3) + ":" + m.group(4)

def run(corpus):
    install()
    byfile = collections.defaultdict(list)
    for l in open(corpus):
        r = json.loads(l); m = re.match(r"(.*)_(\d+)\.jpg", r["f"]); byfile[m.group(1)].append((int(m.group(2)), r))
    out = []
    for tag in sorted(byfile):
        det = wd.Detector()
        prev = None
        for i, r in sorted(byfile[tag], key=lambda x: x[0]):
            REC.clear(); REC.update(r)
            ts = i * 4.0 + 1000.0
            if prev is not None and i - prev > 1: ts += 0  # keep real time; gaps are just time passing
            prev = i
            for sub in range(SUB):   # each stored frame stands for 4 s of live capture at 4 fps (static screen)
                evs, dbg = det.feed(object(), ts + sub * (4.0 / SUB))
                for e in evs:
                    if isinstance(e, tuple): continue
                    out.append((tag, i, i * 4 + sub * (4.0 / SUB), e, dbg))
    return out

if __name__ == "__main__":
    ev = run(sys.argv[1])
    for tag, i, t, e, dbg in ev:
        print(f"{tag} f={i:04d} t={t:7.2f}s {e:8s} confirm={dbg['confirm']} downed={dbg['downed'][:40]!r} death={dbg['death_text'][:30]!r}")
    frames = sum(1 for _ in open(sys.argv[1])) * SUB
print(len(ev), collections.Counter(e for _, _, _, e, _ in ev))
tot = sum(CALLS.values()); print("OCR reads:", tot, "= %.2f per frame, %.1f per second at 4 fps" % (tot / frames, 4 * tot / frames)); print(dict(CALLS))
