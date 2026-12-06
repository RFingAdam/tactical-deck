"""Line up Protocol HUD events with the stream recordings, so every popup can be checked against what was on screen.

Usage:  python tools/audit_events.py hud.log "<recordings folder>" [--events revived,downed,win,death,kill]
                                      [--frames <out folder>] [--pad 2]
Reads the "YYYY-MM-DD HH:MM:SS auto: <event>" lines hud.log already writes (read-only), finds the recording that was
running at that wall-clock time (Streamlabs names each file after its start time: "2026-12-04 20-11-39.mkv"; segments
are about 15 minutes) and prints "event, clock time, file, offset". With --frames it also cuts a frame at the event, one
before (-PAD s) and one after (+PAD s) with ffmpeg so a revived/win/kill popup can be compared with the screen.
It also flags pairs that look like false triggers: revived followed by downed within 10 s, downed -> revived under
10 s, and a kill, win or death inside a minute of a downed with no revive between. Assumes the PC clock that wrote hud.log
and the recording PC agree (check one kill banner against its event first)."""
import argparse
import datetime as dt
import os
import re
import subprocess
import sys

LOG_RE = re.compile(r"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d) auto: (\w+)")
REC_RE = re.compile(r"^(\d{4}-\d\d-\d\d \d\d-\d\d-\d\d)\.(mkv|mp4|flv|mov)$")
SEG_MAX_S = 3600  # longest segment a recording could be; the next file's start bounds it in practice


def parse_log(path):
    out = []
    with open(path, encoding="utf-8", errors="replace") as fh:
        for line in fh:
            m = LOG_RE.match(line)
            if m:
                out.append((dt.datetime.strptime(m.group(1), "%Y-%m-%d %H:%M:%S"), m.group(2)))
    return out


def recordings(folder):
    recs = []
    for name in os.listdir(folder):
        m = REC_RE.match(name)
        if m:
            recs.append((dt.datetime.strptime(m.group(1), "%Y-%m-%d %H-%M-%S"), os.path.join(folder, name)))
    return sorted(recs)


def locate(ts, recs):
    """(path, offset seconds) of the recording running at ts, or None."""
    best = None
    for start, path in recs:
        if start <= ts:
            best = (start, path)
        else:
            break
    if best is None:
        return None
    off = (ts - best[0]).total_seconds()
    return (best[1], off) if off <= SEG_MAX_S else None


def suspicious(events):
    """Event pairs that look like a popup firing at the wrong moment."""
    flags = []
    last_down = None
    last_revive = None
    for ts, ev in events:
        if ev == "revived":
            if last_down is not None and (ts - last_down).total_seconds() < 10:
                flags.append((ts, ev, "revived <10 s after downed (prompt flicker, not a revive)"))
            last_revive = ts
        elif ev == "downed":
            if last_revive is not None and (ts - last_revive).total_seconds() < 10:
                flags.append((ts, ev, "downed <10 s after a revived (that revived was probably false)"))
            last_down = ts
        elif ev in ("kill", "win") and last_down is not None and (ts - last_down).total_seconds() < 60 \
                and (last_revive is None or last_revive < last_down):
            flags.append((ts, ev, "%s while a down was still open (downed never cleared, or the down was false)" % ev))
    return flags


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("log")
    ap.add_argument("recordings")
    ap.add_argument("--events", default="revived,downed,win,death,kill")
    ap.add_argument("--frames")
    ap.add_argument("--pad", type=float, default=2.0)
    a = ap.parse_args()
    want = set(a.events.split(","))
    evs = parse_log(a.log)
    recs = recordings(a.recordings)
    print("%d events in log, %d recordings" % (len(evs), len(recs)))
    for ts, ev in evs:
        if ev not in want:
            continue
        loc = locate(ts, recs)
        where = "no recording" if loc is None else "%s @ %.1fs" % (os.path.basename(loc[0]), loc[1])
        print("%s  %-8s %s" % (ts.strftime("%Y-%m-%d %H:%M:%S"), ev, where))
        if a.frames and loc:
            os.makedirs(a.frames, exist_ok=True)
            for tag, d in (("before", -a.pad), ("at", 0.0), ("after", a.pad)):
                t = max(0.0, loc[1] + d)
                out = os.path.join(a.frames, "%s_%s_%s.jpg" % (ts.strftime("%Y%m%d_%H%M%S"), ev, tag))
                subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", "%.2f" % t, "-i", loc[0], "-frames:v", "1",
                                "-vf", "scale=1280:-1", out], check=False)
    flags = suspicious([e for e in evs if e[1] in ("kill", "win", "downed", "revived", "death")])
    print("\nSuspicious sequences:" if flags else "\nNo suspicious sequences.")
    for ts, ev, why in flags:
        print("  %s %-8s %s" % (ts.strftime("%Y-%m-%d %H:%M:%S"), ev, why))
    return 0


if __name__ == "__main__":
    sys.exit(main())
