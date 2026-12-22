#!/usr/bin/env python3
"""Measure how much of a video moves, drifts or sits still (pure Python 3.9+, needs ffmpeg).

Usage: python3 motion_check.py <folder-or-files...> [--out analysis.json]

MOTION: decodes the film at 30 fps, 128x72 greyscale, and measures how much the whole frame
changes from one frame to the next (mean absolute pixel difference, 0-255). From that curve it
reports how much of the film is moving, how long it sits still, and the shape of each burst of
motion (decelerating "ease-out", accelerating "ease-in", symmetric "ease-in-out", flat "steady",
or a one-or-two-frame "pop").
Limit: this is whole-frame energy. Several things moving at once blend together, so shape
labels describe the dominant motion, not any single element.

SOUND: decodes mono audio and measures level over time, sound onsets (hits), start/end
behaviour, an estimated tempo, and how often sound onsets line up with visual events within
+/-100 ms. Sync is compared against chance (the same audio shifted in time) because dense
music will line up with some events by accident.
Limit: this says whether sound is present, loud, and in time with picture. It cannot say
whether it sounds good.
"""
import argparse
import array
import glob
import json
import math
import operator
import os
import shutil
import subprocess
import sys

FPS = 30
W, H = 128, 72
MOVE_THR = 0.25          # smoothed energy above this counts as motion
STATIC_THR = 0.03        # at or below this nothing visibly changes; between the two is slow drift
MERGE_GAP = 4            # frames: bursts closer than this merge
POP_FRAMES = 3           # bursts at most this long are "pops"
EVENT_PEAK = 1.0         # a burst counts as a visual event if its peak is at least this
SYNC_WIN = 0.10          # seconds
BLOCKS = "▁▂▃▄▅▆▇█"


def run_bytes(cmd):
    return subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL).stdout


def probe_duration(path):
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", path],
                         stdout=subprocess.PIPE, universal_newlines=True).stdout.strip()
    try:
        return float(out)
    except ValueError:
        return None


# ---------------------------------------------------------------- motion
def frame_energy(path):
    cmd = ["ffmpeg", "-v", "error", "-i", path, "-vf", "fps=%d,scale=%d:%d:flags=area,format=gray" % (FPS, W, H),
           "-f", "rawvideo", "-pix_fmt", "gray", "-"]
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    size = W * H
    prev = None
    energy = []
    while True:
        buf = p.stdout.read(size)
        if len(buf) < size:
            break
        if prev is not None:
            energy.append(sum(map(abs, map(operator.sub, buf, prev))) / float(size))
        prev = buf
    p.wait()
    return energy


def smooth(xs):
    n = len(xs)
    return [(xs[max(0, i - 1)] + xs[i] + xs[min(n - 1, i + 1)]) / 3.0 for i in range(n)]


def bursts(es):
    runs, start = [], None
    for i, v in enumerate(es):
        if v > MOVE_THR and start is None:
            start = i
        elif v <= MOVE_THR and start is not None:
            runs.append([start, i - 1])
            start = None
    if start is not None:
        runs.append([start, len(es) - 1])
    merged = []
    for r in runs:
        if merged and r[0] - merged[-1][1] <= MERGE_GAP:
            merged[-1][1] = r[1]
        else:
            merged.append(r)
    out = []
    for a, b in merged:
        seg = es[a:b + 1]
        n = len(seg)
        peak = max(seg)
        pos = seg.index(peak) / float(max(1, n - 1))
        mean = sum(seg) / n
        if n <= POP_FRAMES:
            shape = "pop"
        elif peak / max(mean, 1e-9) < 1.35:
            shape = "steady"
        elif pos < 0.35:
            shape = "ease-out"
        elif pos > 0.65:
            shape = "ease-in"
        else:
            shape = "ease-in-out"
        out.append({"start": round(a / float(FPS), 2), "dur": round(n / float(FPS), 2), "peak": round(peak, 2),
                    "peak_pos": round(pos, 2), "shape": shape})
    return out


def still_runs(es, min_s=0.5):
    runs, start = [], None
    for i, v in enumerate(es):
        if v <= MOVE_THR and start is None:
            start = i
        elif v > MOVE_THR and start is not None:
            if (i - start) / float(FPS) >= min_s:
                runs.append((start / float(FPS), (i - start) / float(FPS)))
            start = None
    if start is not None and (len(es) - start) / float(FPS) >= min_s:
        runs.append((start / float(FPS), (len(es) - start) / float(FPS)))
    return runs


def spark_motion(es):
    cuts = [0.05, 0.25, 0.8, 2, 5, 12, 30]
    out = []
    for s in range(int(len(es) / FPS) + 1):
        seg = es[s * FPS:(s + 1) * FPS]
        if not seg:
            continue
        m = sum(seg) / len(seg)
        out.append(BLOCKS[sum(1 for c in cuts if m > c)])
    return "".join(out)


def split_cuts(raw, thr=20.0):
    """Hard cuts are one-frame spikes. Pull them out so they do not distort burst shapes."""
    cuts, cleaned, last_ok = [], [], 0.0
    for i, v in enumerate(raw):
        if v > thr:
            t = i / float(FPS)
            if not cuts or t - cuts[-1] > 0.1:
                cuts.append(round(t, 2))
            cleaned.append(last_ok)
        else:
            cleaned.append(v)
            last_ok = v
    return cuts, cleaned


def analyse_motion(path):
    raw = frame_energy(path)
    cuts, cleaned = split_cuts(raw)
    es = smooth(cleaned)
    bs = bursts(es)
    stills = still_runs(es)
    shapes = {}
    for b in bs:
        shapes[b["shape"]] = shapes.get(b["shape"], 0) + 1
    moving = sum(1 for v in es if v > MOVE_THR) / float(max(1, len(es)))
    events = sorted(set([b["start"] for b in bs if b["peak"] >= EVENT_PEAK] + cuts))
    spikes = cuts
    n = float(max(1, len(es)))
    static_pct = round(100 * sum(1 for v in es if v <= STATIC_THR) / n, 1)
    slow_pct = round(100 * sum(1 for v in es if STATIC_THR < v <= MOVE_THR) / n, 1)
    # truly static stretches: no change at all for 0.5 s or more
    srun, sbest, stotal, scount = 0, 0, 0, 0
    for v in es + [9e9]:
        if v <= STATIC_THR:
            srun += 1
        else:
            if srun / float(FPS) >= 0.5:
                scount += 1
                stotal += srun
                sbest = max(sbest, srun)
            srun = 0
    return {
        "static_pct": static_pct,
        "slow_drift_pct": slow_pct,
        "truly_static_runs": scount,
        "truly_static_total_s": round(stotal / float(FPS), 2),
        "truly_static_longest_s": round(sbest / float(FPS), 2),
        "cuts_s": cuts,
        "frames": len(es),
        "moving_pct": round(100 * moving, 1),
        "still_runs_over_0.5s": len(stills),
        "still_total_s": round(sum(d for _, d in stills), 2),
        "still_longest_s": round(max([d for _, d in stills] or [0]), 2),
        "bursts": len(bs),
        "burst_mean_dur_s": round(sum(b["dur"] for b in bs) / len(bs), 2) if bs else 0,
        "shapes": shapes,
        "big_spikes_s": spikes,
        "events_s": events,
        "sparkline": spark_motion(es),
        "burst_list": bs,
    }


# ---------------------------------------------------------------- audio
def load_audio(path, rate=16000):
    raw = run_bytes(["ffmpeg", "-v", "error", "-i", path, "-vn", "-ac", "1", "-ar", str(rate), "-f", "s16le", "-"])
    a = array.array("h")
    a.frombytes(raw[:len(raw) // 2 * 2])
    return a, rate


def envelope(samples, rate, hop_ms=10, win_ms=20):
    hop, win = int(rate * hop_ms / 1000), int(rate * win_ms / 1000)
    env = []
    for i in range(0, max(0, len(samples) - win), hop):
        seg = samples[i:i + win]
        ms = sum(x * x for x in seg) / float(win)
        env.append(20 * math.log10(max(math.sqrt(ms), 1.0) / 32768.0))
    return env, hop_ms / 1000.0


def onsets(env, step):
    # rise of at least 6 dB relative to the level 50 ms earlier, above -55 dBFS, 80 ms apart
    lag = max(1, int(0.05 / step))
    res, last = [], -1e9
    for i in range(lag, len(env) - 1):
        rise = env[i] - env[i - lag]
        if rise >= 6 and env[i] > -55 and env[i] >= env[i - 1] and env[i] >= env[i + 1]:
            t = i * step
            if t - last >= 0.08:
                res.append(round(t, 3))
                last = t
    return res


def tempo(env, step):
    flux = [max(0.0, env[i] - env[i - 1]) for i in range(1, len(env))]
    if len(flux) < 400:
        return None, 0.0
    mean = sum(flux) / len(flux)
    best, best_bpm, scores = 0.0, None, []
    for bpm in range(80, 181):
        lag = int(round(60.0 / bpm / step))
        s = sum(flux[i] * flux[i - lag] for i in range(lag, len(flux)))
        scores.append(s)
        if s > best:
            best, best_bpm = s, bpm
    avg = sum(scores) / len(scores)
    return best_bpm, round(best / avg, 2) if avg else 0.0


def spark_audio(per_sec):
    out = []
    for v in per_sec:
        k = int((v + 60) / 50.0 * 7.999)
        out.append(BLOCKS[max(0, min(7, k))])
    return "".join(out)


def sync(events, aud, shift_seconds, win=SYNC_WIN):
    def hit(xs, ys, shift):
        if not xs:
            return None
        n = 0
        for x in xs:
            if any(abs((y + shift) - x) <= win for y in ys):
                n += 1
        return n / float(len(xs))
    real_v = hit(events, aud, 0.0)
    real_a = hit(aud, events, 0.0)
    chance_v = [hit(events, aud, s) for s in shift_seconds]
    chance_a = [hit(aud, events, s) for s in shift_seconds]
    cv = sum(x for x in chance_v if x is not None) / max(1, len([x for x in chance_v if x is not None]))
    ca = sum(x for x in chance_a if x is not None) / max(1, len([x for x in chance_a if x is not None]))
    return real_v, cv, real_a, ca


def analyse_audio(path, events, duration, cuts=None):
    samples, rate = load_audio(path)
    if not len(samples):
        return {"has_audio": False}
    env, step = envelope(samples, rate)
    on = onsets(env, step)
    per_sec = []
    for s in range(int(duration)):
        seg = env[int(s / step):int((s + 1) / step)]
        if seg:
            ms = sum(10 ** (v / 10.0) for v in seg) / len(seg)
            per_sec.append(10 * math.log10(max(ms, 1e-12)))
    first = next((i * step for i, v in enumerate(env) if v > -50), None)
    tail = env[-int(0.5 / step):]
    prior = env[-int(2.5 / step):-int(0.5 / step)]

    def avg_db(xs):
        return 10 * math.log10(max(sum(10 ** (v / 10.0) for v in xs) / max(1, len(xs)), 1e-12))
    peak = max(abs(x) for x in samples) / 32768.0
    clipped = sum(1 for x in samples if abs(x) >= 32760)
    bpm, bpm_strength = tempo(env, step)
    shifts = [0.37, 0.73, 1.11, 1.53, 1.97, -0.41, -0.83, -1.27, -1.69]
    real_v, chance_v, real_a, chance_a = sync(events, on, shifts)
    cut_real, cut_chance, _, _ = sync(cuts or [], on, shifts, win=0.06)
    return {
        "cuts_on_sound_pct": None if cut_real is None else round(100 * cut_real),
        "cuts_on_sound_chance_pct": None if cut_real is None else round(100 * cut_chance),
        "has_audio": True,
        "first_sound_s": round(first, 2) if first is not None else None,
        "peak_dbfs": round(20 * math.log10(max(peak, 1e-9)), 1),
        "clipped_samples": clipped,
        "level_p10_p50_p95_dbfs": [round(sorted(per_sec)[int(len(per_sec) * q)], 1) for q in (0.1, 0.5, 0.95)] if per_sec else None,
        "level_range_db": round(max(per_sec) - min(per_sec), 1) if per_sec else None,
        "ends_with_fade": bool(tail and prior and avg_db(tail) < avg_db(prior) - 6),
        "onsets": len(on),
        "onsets_per_s": round(len(on) / duration, 2),
        "onset_times_s": on[:40],
        "tempo_bpm": bpm,
        "tempo_strength": bpm_strength,
        "sound_on_visual_event_pct": None if real_v is None else round(100 * real_v),
        "sound_on_visual_event_chance_pct": None if real_v is None else round(100 * chance_v),
        "visual_event_on_sound_pct": None if real_a is None else round(100 * real_a),
        "visual_event_on_sound_chance_pct": None if real_a is None else round(100 * chance_a),
        "sparkline": spark_audio(per_sec),
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("paths", nargs="+")
    ap.add_argument("--out", default="analysis.json")
    args = ap.parse_args()
    for tool in ("ffmpeg", "ffprobe"):
        if not shutil.which(tool):
            sys.exit("%s was not found. Install ffmpeg and make sure it is on your PATH." % tool)
    files = []
    for p in args.paths:
        files += sorted(glob.glob(os.path.join(p, "*.mp4"))) if os.path.isdir(p) else [p]
    if not files:
        sys.exit("No MP4 files found.")
    results = {}
    for f in files:
        name = os.path.basename(f)
        dur = probe_duration(f)
        if not dur:
            print("Skipping %s: missing, or not a readable video." % f, file=sys.stderr)
            continue
        m = analyse_motion(f)
        a = analyse_audio(f, m["events_s"], dur, m["cuts_s"])
        results[name] = {"duration_s": round(dur, 2), "motion": m, "audio": a}
        print("== %s (%.1fs)" % (name, dur))
        print("  motion  %s" % m["sparkline"])
        print("  sound   %s" % a.get("sparkline", "(none)"))
        print("  frames: %s%% motion, %s%% slow drift, %s%% static | truly static runs>0.5s: %d (total %ss, longest %ss)" % (
            m["moving_pct"], m["slow_drift_pct"], m["static_pct"], m["truly_static_runs"],
            m["truly_static_total_s"], m["truly_static_longest_s"]))
        print("  moving %s%% | still runs>0.5s: %d (longest %ss) | bursts %d, mean %ss | shapes %s | big spikes at %s" % (
            m["moving_pct"], m["still_runs_over_0.5s"], m["still_longest_s"], m["bursts"], m["burst_mean_dur_s"],
            m["shapes"], m["big_spikes_s"][:12]))
        if a.get("has_audio"):
            print("  sound: first %ss, peak %s dBFS, p10/p50/p95 %s, range %s dB, fade-out %s, onsets %d (%.1f/s), tempo ~%s bpm (strength %s)" % (
                a["first_sound_s"], a["peak_dbfs"], a["level_p10_p50_p95_dbfs"], a["level_range_db"], a["ends_with_fade"],
                a["onsets"], a["onsets_per_s"], a["tempo_bpm"], a["tempo_strength"]))
            print("  cuts: %d | within 60ms of a sound onset: %s%% (chance %s%%)" % (
                len(m["cuts_s"]), a["cuts_on_sound_pct"], a["cuts_on_sound_chance_pct"]))
            print("  sync: sound lands on %s%% of %d visual events (chance %s%%); visual event within 100ms of %s%% of sounds (chance %s%%)" % (
                a["sound_on_visual_event_pct"], len(m["events_s"]), a["sound_on_visual_event_chance_pct"],
                a["visual_event_on_sound_pct"], a["visual_event_on_sound_chance_pct"]))
    if not results:
        sys.exit("No readable videos.")
    with open(args.out, "w") as fh:
        json.dump(results, fh, indent=1)
    print("\nWrote %s" % args.out)


if __name__ == "__main__":
    main()
