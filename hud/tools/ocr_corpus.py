"""Offline corpus pass: tesseract (a proxy for the live Windows OCR) over frames cut from stream recordings; one jsonl
record per frame holding the raw text of every region and preprocessing variant the live detector reads.

Usage:  python tools/ocr_corpus.py "frames/*.jpg" corpus.jsonl [workers]       (resumes if corpus.jsonl exists)
Frames: the game band of a recording, e.g. ffmpeg -skip_frame nokey -i rec.mkv -vf "select='not(mod(n\\,2))',crop=2560:1072:0:184"
        -fps_mode vfr -q:v 3 frames/<recording>_%04d.jpg      (2560x1440 canvas, 21:9 game letterboxed)
Then run tools/replay_corpus.py on the result. Needs the tesseract binary; tesseract misreads thin HUD text and invents
words on 3D scenes, so treat hits as candidates and look at the frame."""
import sys, os, json, glob, subprocess, tempfile, types
from multiprocessing import Pool
os.environ["OMP_THREAD_LIMIT"] = "1"
HUD = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HUD)
for name in ("winrt", "winrt.windows", "winrt.windows.media", "winrt.windows.media.ocr", "winrt.windows.graphics",
             "winrt.windows.graphics.imaging", "winrt.windows.storage", "winrt.windows.storage.streams"):
    sys.modules.setdefault(name, types.ModuleType(name))
sys.modules["winrt.windows.media.ocr"].OcrEngine = types.SimpleNamespace(try_create_from_user_profile_languages=lambda: None)
sys.modules["winrt.windows.graphics.imaging"].SoftwareBitmap = object
sys.modules["winrt.windows.graphics.imaging"].BitmapPixelFormat = types.SimpleNamespace(BGRA8=0)
sys.modules["winrt.windows.storage.streams"].DataWriter = object
import wardogs_detect as wd
from PIL import Image

def tess(img):
    with tempfile.NamedTemporaryFile(suffix=".png", dir="/dev/shm" if os.path.isdir("/dev/shm") else None) as t:
        img.convert("L").save(t.name)
        r = subprocess.run(["tesseract", t.name, "stdout", "--psm", "11", "-l", "eng"], capture_output=True, text=True)
    return [l.strip() for l in r.stdout.splitlines() if l.strip()]

def reg(fr, name, k):
    W, H = fr.size
    l, t, r, b = wd.REGIONS[name]
    img = fr.crop((int(l * W), int(t * H), int(r * W), int(b * H)))
    return img.resize((max(1, int(img.width * k)), max(1, int(img.height * k))), Image.LANCZOS)

def one(path):
    fr = Image.open(path).convert("RGB")
    out = {"f": os.path.basename(path)}
    c = wd.region(fr, "confirm")
    out["confirm_gray"] = tess(wd.v_gray(c)); out["confirm_inv"] = tess(wd.v_inv(c)); out["confirm_thr"] = tess(wd.v_thr(c))
    d = wd.region(fr, "downed")
    out["downed_gray"] = tess(wd.v_gray(d))
    g = wd.region(fr, "damagelog")
    out["dlog_gray"] = tess(wd.v_gray(g))
    out["win_gray"] = tess(wd.v_gray(reg(fr, "win", 1.0)))
    out["respawn_gray"] = tess(wd.v_gray(reg(fr, "respawn", 1.0)))
    out["green"] = wd.ring_fraction(fr)   # revive-ring pixel share of the downed strip (no OCR)
    out["center_gray"] = tess(wd.v_gray(reg(fr, "center", 0.8)))
    return out

if __name__ == "__main__":
    files = sorted(glob.glob(sys.argv[1]))
    done = set()
    outp = sys.argv[2]
    if os.path.exists(outp):
        done = {json.loads(l)["f"] for l in open(outp)}
    todo = [f for f in files if os.path.basename(f) not in done]
    print(len(files), "frames,", len(todo), "to do", flush=True)
    with Pool(int(sys.argv[3]) if len(sys.argv) > 3 else 10) as p, open(outp, "a") as o:
        for i, r in enumerate(p.imap(one, todo, chunksize=4)):
            o.write(json.dumps(r) + "\n"); o.flush()
            if i % 200 == 0: print(i, flush=True)
