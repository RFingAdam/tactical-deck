"""Haven Deck loudness tool: normalize clips for the Haven FX engine without clipping.

Why: Haven FX hard-clamps the soundboard bus at +/-0.25 (-12 dBFS). Full-scale songs
get flat-topped (audible distortion). This renders clips that already sit under that
ceiling using a look-ahead limiter, at a loudness that matches the other deck clips.

Pure numpy/scipy (+ ffmpeg only to decode non-WAV input such as mp3).
    python haven_loudness.py normalize in.mp3 out.wav [--lufs -22.0] [--ceiling 0.236] [--down-only]
    python haven_loudness.py measure a.wav b.wav ...
"""
from __future__ import annotations

import argparse
import math
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import numpy as np
from scipy.io import wavfile
from scipy.ndimage import minimum_filter1d, uniform_filter1d
from scipy.signal import lfilter, resample_poly

RATE = 48_000
DEFAULT_LUFS = -22.0      # integrated loudness of the clip file
DEFAULT_CEILING = 0.236   # -12.5 dBFS: just under Haven FX's 0.25 clamp, ~0.5 dB room for overlaps

_K1 = ([1.53512485958697, -2.69169618940638, 1.19839281085285], [1.0, -1.69065929318241, 0.73248077421585])
_K2 = ([1.0, -2.0, 1.0], [1.0, -1.99004745483398, 0.99007225036621])


def _ffmpeg() -> str:
    for cand in (os.environ.get("HAVEN_FFMPEG"), shutil.which("ffmpeg")):
        if cand and Path(cand).exists():
            return cand
    raise RuntimeError("ffmpeg not found (needed to decode non-WAV input)")


def load_mono48(path: str | Path) -> np.ndarray:
    path = Path(path)
    tmp = None
    if path.suffix.lower() != ".wav":
        tmp = Path(tempfile.mkdtemp()) / "decoded.wav"
        subprocess.run([_ffmpeg(), "-v", "error", "-y", "-i", str(path), "-ac", "1", "-ar", str(RATE),
                        "-c:a", "pcm_f32le", str(tmp)], check=True)
        path = tmp
    rate, x = wavfile.read(path)
    if x.dtype.kind in "iu":
        x = (x.astype(np.float32) - 128) / 128 if x.dtype == np.uint8 else x.astype(np.float32) / 2 ** (x.dtype.itemsize * 8 - 1)
    else:
        x = x.astype(np.float32)
    if x.ndim == 2:
        x = x.mean(axis=1)
    if rate != RATE:
        g = math.gcd(rate, RATE)
        x = resample_poly(x, RATE // g, rate // g).astype(np.float32)
    return np.ascontiguousarray(x, dtype=np.float32)


def integrated_lufs(x: np.ndarray) -> float:
    """ITU-R BS.1770-4 integrated loudness (mono, 48 kHz)."""
    y = lfilter(*_K2, lfilter(*_K1, x.astype(np.float64)))
    block, step = int(0.4 * RATE), int(0.1 * RATE)
    if len(y) < block:
        return -math.inf
    sq = np.concatenate([[0.0], np.cumsum(y * y)])
    starts = np.arange(0, len(y) - block + 1, step)
    ms = (sq[starts + block] - sq[starts]) / block
    with np.errstate(divide="ignore"):
        lk = -0.691 + 10 * np.log10(ms)
    ms = ms[lk > -70]
    if not len(ms):
        return -math.inf
    rel = -0.691 + 10 * math.log10(ms.mean()) - 10
    ms = ms[-0.691 + 10 * np.log10(ms) > rel]
    return -0.691 + 10 * math.log10(ms.mean()) if len(ms) else -math.inf


def peak(x: np.ndarray) -> float:
    return float(np.abs(x).max()) if len(x) else 0.0


def limit(x: np.ndarray, ceiling: float, lookahead_ms: float = 5.0, release_ms: float = 120.0) -> np.ndarray:
    """Look-ahead brickwall limiter (no overshoot above `ceiling`)."""
    a = np.abs(x).astype(np.float64)
    if a.max() <= ceiling:
        return x.copy()
    need = np.minimum(1.0, ceiling / np.maximum(a, 1e-12))
    L = max(2, int(lookahead_ms / 1000 * RATE))
    # min over [n-L, n+L], then smooth with a window of 2L+1: gain <= need everywhere (peak-safe), no zipper.
    held = minimum_filter1d(need, size=2 * L + 1, mode="nearest")
    target = uniform_filter1d(held, size=L + 1, mode="nearest", origin=-(L // 2))
    target = np.minimum(target, need)
    rel = 1.0 - math.exp(-1.0 / (release_ms / 1000 * RATE))
    g = np.empty_like(target)
    prev = 1.0
    t = target.tolist()
    for i, ti in enumerate(t):
        prev = ti if ti < prev + (1.0 - prev) * rel else prev + (1.0 - prev) * rel
        g[i] = prev
    return np.clip(x * g, -ceiling, ceiling).astype(np.float32)


def normalize(x: np.ndarray, lufs: float = DEFAULT_LUFS, ceiling: float = DEFAULT_CEILING, down_only: bool = False,
              release_ms: float = 120.0) -> tuple[np.ndarray, dict]:
    """Set integrated loudness AFTER limiting to `lufs` (iterates the input gain; limiter eats some level)."""
    before = integrated_lufs(x)
    gain_db = lufs - before if math.isfinite(before) else 0.0
    cap = 0.0 if down_only else 24.0
    gain_db = min(gain_db, cap)
    y = limit((x * 10 ** (gain_db / 20)).astype(np.float32), ceiling, release_ms=release_ms)
    for _ in range(5):
        now = integrated_lufs(y)
        if not math.isfinite(now) or abs(lufs - now) < 0.1 or (down_only and gain_db >= cap and now < lufs):
            break
        gain_db = min(gain_db + (lufs - now), cap)
        y = limit((x * 10 ** (gain_db / 20)).astype(np.float32), ceiling, release_ms=release_ms)
    return y, {"lufs_before": before, "peak_before": peak(x), "gain_db": gain_db,
               "lufs_after": integrated_lufs(y), "peak_after": peak(y)}


def write_wav(path: str | Path, x: np.ndarray) -> None:
    wavfile.write(path, RATE, np.round(np.clip(x, -1, 1) * 32767).astype(np.int16))


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    n = sub.add_parser("normalize")
    n.add_argument("src")
    n.add_argument("dst")
    n.add_argument("--lufs", type=float, default=DEFAULT_LUFS)
    n.add_argument("--ceiling", type=float, default=DEFAULT_CEILING)
    n.add_argument("--down-only", action="store_true")
    n.add_argument("--release-ms", type=float, default=120.0)
    m = sub.add_parser("measure")
    m.add_argument("files", nargs="+")
    a = p.parse_args()
    if a.cmd == "measure":
        for f in a.files:
            x = load_mono48(f)
            print(f"{Path(f).name}: {integrated_lufs(x):.1f} LUFS, peak {20*math.log10(max(peak(x),1e-9)):.1f} dBFS")
        return 0
    y, info = normalize(load_mono48(a.src), a.lufs, a.ceiling, a.down_only, a.release_ms)
    write_wav(a.dst, y)
    print({k: round(v, 3) for k, v in info.items()})
    return 0


if __name__ == "__main__":
    sys.exit(main())
