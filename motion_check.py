#!/usr/bin/env python3
"""Measure frame change and audio onsets in local motion graphics. See README for limits."""
import argparse
import array
from bisect import bisect_left
from collections import Counter
from pathlib import Path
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
STATIC_THR = 0.03        # near-static, even small visible changes may fall below it
MERGE_GAP = 4            # frames: bursts closer than this merge
POP_FRAMES = 3           # bursts at most this long are "pops"
EVENT_PEAK = 1.0         # a burst counts as a visual event if its peak is at least this
SYNC_WIN = 0.10          # seconds
CUT_RATIO = 3            # a cut is at least this many times larger than a busy neighbour
BLOCKS = "▁▂▃▄▅▆▇█"


def probe(path):
    out = subprocess.check_output([
        "ffprobe", "-v", "error", "-show_entries",
        "stream=codec_type,start_time:stream_disposition=attached_pic", "-of", "json", path])
    streams = json.loads(out)["streams"]
    for stream in streams:
        if stream.get("codec_type") == "video" and not stream.get("disposition", {}).get("attached_pic"):
            return float(stream.get("start_time", 0)), any(x.get("codec_type") == "audio" for x in streams)
    raise ValueError("no video stream")


FFMPEG = ["ffmpeg", "-nostdin", "-v", "error", "-xerror"]


def frame_energy(path):
    cmd = FFMPEG + ["-i", path, "-map", "0:V:0", "-vf",
                    f"fps={FPS},scale={W}:{H}:flags=area,format=gray",
                    "-threads", "1", "-f", "rawvideo", "-"]
    size = W * H
    energy = []
    with subprocess.Popen(cmd, stdout=subprocess.PIPE) as proc:
        prev = proc.stdout.read(size)
        while True:
            buf = proc.stdout.read(size)
            if not buf:
                break
            if len(buf) != size:
                raise ValueError("incomplete frame")
            energy.append(sum(map(abs, map(operator.sub, buf, prev))) / size)
            prev = buf
        if proc.wait():
            raise ValueError("video decode failed")
    if not energy:
        raise ValueError("need at least two frames at 30 fps")
    return energy


def smooth(xs):
    n = len(xs)
    return [(xs[max(0, i - 1)] + xs[i] + xs[min(n - 1, i + 1)]) / 3.0 for i in range(n)]


def bursts(es, cuts):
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
        if (merged and r[0] - merged[-1][1] <= MERGE_GAP
                and not any(i in cuts for i in range(merged[-1][1] + 1, r[0]))):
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


def still_runs(es, threshold=MOVE_THR, min_s=0.5):
    runs, start = [], None
    for i, v in enumerate(es):
        if v <= threshold and start is None:
            start = i
        elif v > threshold and start is not None:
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


def motion_curve(raw, thr=20.0):
    # A cut towers over both neighbours, even if the next scene is already moving.
    # It counts as one changed interval, without spreading the jump to adjacent
    # holds. Sustained high energy and fades stay in the curve.
    cuts = {i for i, v in enumerate(raw) if v > thr
            and (i == 0 or raw[i-1] <= max(thr, v / CUT_RATIO))
            and (i + 1 == len(raw) or raw[i+1] <= max(thr, v / CUT_RATIO))}
    es = smooth(raw)
    for i in cuts:
        es[i] = raw[i]
        for j in (i - 1, i + 1):
            if 0 <= j < len(raw) and j not in cuts:
                window = [raw[k] for k in range(max(0, j-1), min(len(raw), j+2)) if k not in cuts]
                es[j] = sum(window) / len(window)
    return es, cuts


def analyse_motion(path):
    es, indices = motion_curve(frame_energy(path))
    cuts = [round((i + 1) / FPS, 3) for i in sorted(indices)]
    bs = bursts([0 if i in indices else v for i, v in enumerate(es)], indices)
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
    static = still_runs(es, STATIC_THR)
    return {
        "static_pct": static_pct,
        "slow_drift_pct": slow_pct,
        "truly_static_runs": len(static),
        "truly_static_total_s": round(sum(d for _, d in static), 2),
        "truly_static_longest_s": round(max((d for _, d in static), default=0), 2),
        "static_ranges_s": [[round(t, 3), round(t+d, 3)] for t, d in static],
        "sampled_frames": len(es) + 1,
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
def load_audio(path, start, duration, rate=16000):
    # Place audio on the video timeline, including delayed starts and short tracks.
    raw = subprocess.check_output(FFMPEG + [
        "-copyts", "-i", path, "-map", "0:a:0", "-af",
        f"asetpts=PTS-({start})/TB,aresample={rate}:first_pts=0,apad",
        "-t", str(duration), "-ac", "1", "-ar", str(rate), "-f", "s16le", "-"])
    a = array.array("h")
    a.frombytes(raw[:len(raw) // 2 * 2])
    if sys.byteorder == "big":
        a.byteswap()
    return a, rate


def envelope(samples, rate, hop_ms=10, win_ms=20):
    hop, win = int(rate * hop_ms / 1000), int(rate * win_ms / 1000)
    env = []
    for i in range(0, max(0, len(samples) - win + 1), hop):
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


def sync(events, aud, shift_seconds, duration, win=SYNC_WIN):
    def hit(xs, ys):
        if not xs:
            return None
        count = 0
        for x in xs:
            i = bisect_left(ys, x - win - 1e-9)
            count += i < len(ys) and ys[i] <= x + win + 1e-9
        return count / len(xs)

    def average(values):
        return sum(values) / len(values) if values and values[0] is not None else None

    cv, ca = [], []
    for shift in shift_seconds:
        shifted = sorted((t + shift) % duration for t in aud)
        cv.append(hit(events, shifted))
        ca.append(hit(shifted, events))
    return hit(events, aud), average(cv), hit(aud, events), average(ca)


def analyse_audio(path, events, duration, cuts, start):
    samples, rate = load_audio(path, start, duration)
    if not len(samples):
        return {"has_audio": False}
    env, step = envelope(samples, rate)
    on = onsets(env, step)
    per_sec = []
    for s in range(math.ceil(duration)):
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
    real_v, chance_v, real_a, chance_a = sync(events, on, shifts, duration)
    cut_real, cut_chance, _, _ = sync(cuts or [], on, shifts, duration, win=0.06)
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
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(errors="replace")
    files = []
    for path in map(Path, args.paths):
        if path.is_dir():
            files.extend(sorted(f for f in path.iterdir() if f.is_file() and not f.name.startswith(".")
                                and f.suffix.lower() == ".mp4"))
        else:
            files.append(path)
    if not files:
        sys.exit("No MP4 files found.")
    out = Path(args.out)
    if any(out.resolve() == f.resolve() or (out.exists() and f.exists() and out.samefile(f)) for f in files):
        sys.exit("Output must differ from every input.")
    names = Counter(f.name for f in files)
    results = {}
    failed = False
    for f in dict.fromkeys(files):
        name = f.name if names[f.name] == 1 else str(f.absolute())
        try:
            path = str(f.absolute())
            start, has_audio = probe(path)
            m = analyse_motion(path)
            dur = m["sampled_frames"] / FPS
        except (ValueError, OSError, subprocess.CalledProcessError) as exc:
            print(f"Skipping {f}: {exc}", file=sys.stderr)
            failed = True
            continue
        a = {"has_audio": False}
        if has_audio:
            try:
                a = analyse_audio(path, m["events_s"], dur, m["cuts_s"], start)
            except (ValueError, OSError, subprocess.CalledProcessError) as exc:
                print(f"Audio not measured for {f}: {exc}", file=sys.stderr)
                a["error"] = "audio could not be decoded"
                failed = True
        results[name] = {"duration_s": round(dur, 2), "motion": m, "audio": a}
        print("== %s (%.1fs)" % (name, dur))
        print("  motion  %s" % m["sparkline"])
        sound = "(decode failed)" if "error" in a else a.get("sparkline", "(none)")
        print("  sound   %s" % sound)
        print("  intervals: %s%% motion, %s%% drift, %s%% near-static | near-static runs>=0.5s: %d (total %ss, longest %ss)" % (
            m["moving_pct"], m["slow_drift_pct"], m["static_pct"], m["truly_static_runs"],
            m["truly_static_total_s"], m["truly_static_longest_s"]))
        print("  moving %s%% | low-change runs>=0.5s: %d (longest %ss) | bursts %d, mean %ss | shapes %s | big spikes at %s" % (
            m["moving_pct"], m["still_runs_over_0.5s"], m["still_longest_s"], m["bursts"], m["burst_mean_dur_s"],
            m["shapes"], m["big_spikes_s"][:12]))
        if a.get("has_audio"):
            print(f"  sound: {a['onsets']} onsets, peak {a['peak_dbfs']} dBFS")
            if a["tempo_bpm"]:
                print(f"  tempo estimate: {a['tempo_bpm']} bpm (strength {a['tempo_strength']})")
            if m["events_s"]:
                print(f"  events within 100ms of an onset: {a['sound_on_visual_event_pct']}% "
                      f"(shifted audio {a['sound_on_visual_event_chance_pct']}%)")
    if not results:
        sys.exit("No readable videos.")
    try:
        with out.open("w", encoding="utf-8") as fh:
            json.dump(results, fh, indent=1)
    except OSError as exc:
        sys.exit(str(exc))
    print("\nWrote %s" % args.out)
    if failed:
        sys.exit(1)


if __name__ == "__main__":
    main()
