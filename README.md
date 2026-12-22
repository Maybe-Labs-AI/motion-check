# motion-check

Find the stretches of a motion graphic where the picture barely changes. Run one Python file on a local export. No account, uploads or Python packages.

We run [Maybe Labs](https://maybelabs.ai), a paid tool for making launch videos. Some of our early films felt like slideshows. When we changed the animation, we wanted to see where the timing had actually changed. We use this script to pick the seconds to watch again.

## Try it

Put Python 3.9+ and [FFmpeg](https://ffmpeg.org/download.html) on your PATH. Check that both `ffmpeg -version` and `ffprobe -version` work. Download [motion_check.py](motion_check.py) or clone the repo.

```sh
git clone https://github.com/Maybe-Labs-AI/motion-check.git
cd motion-check
python3 motion_check.py film.mp4
```

On Windows use `py -3 motion_check.py film.mp4` or `python motion_check.py film.mp4`.

```sh
python3 motion_check.py before.mp4 after.mp4
python3 motion_check.py ./films --out results.json
```

A folder picks up MP4s directly inside it and skips hidden files. The script prints a summary and replaces `analysis.json` unless you choose a different output path. A failed input gives a nonzero exit code. If some files succeed, you still get their results. If only the audio can't be decoded, you still get the motion results, with a note in `audio.error`. If all fail, any old report stays in place. Duplicate filenames use absolute paths in the report, so check before sharing it.

## Where would you cut?

Our 30-second invoice demo came back with this line.

```text
intervals: 52.2% motion, 19.7% drift, 28.1% near-static | near-static runs>=0.5s: 6 (total 7.6s, longest 2.3s)
```

The last two entries in `motion.static_ranges_s` are especially useful.

| Start–end (seconds) | What's on screen | Editing decision |
|---|---|---|
| 19.800–21.900 | The empty inbox after approval | Try trimming this pause if the result is already clear. |
| 27.667–29.967 | The headline and call to action | Leave time to read. |

Both register as near-static. We'd keep the second hold. The 28.1% includes even brief pauses, while the 7.6 seconds only counts stretches lasting at least half a second.

## How to read the measurements

FFmpeg samples the first regular video stream at 30 fps in 128×72 grayscale. For each adjacent pair we average the absolute change in brightness across all 9,216 pixels, on a 0–255 scale. We smooth over three intervals. A raw jump above 20 counts as one changed interval when each neighbor is either 20 or less, or no more than a third of its size. It is left out of the surrounding averages and animation bursts. It might be a cut or a flash. Fades and other runs of similar large changes stay in the curve.

| Mean change | Label | JSON field under `motion` |
|---|---|---|
| At most 0.03 | Near-static | `static_pct` |
| Above 0.03 through 0.25 | Drift | `slow_drift_pct` |
| Above 0.25 | Motion | `moving_pct` |

These are shares of time intervals. A 30-frame sample has 29 comparisons. The JSON keeps the older name `frames` for comparisons and uses `sampled_frames` for actual samples. Duration comes from the sampled video. The two terminal graphs show average change and audio level in roughly one-second blocks.

- `static_ranges_s` lists near-static spans of at least 0.5 seconds as start/end pairs. The older `truly_static_*` fields summarize these. The `still_*` fields include drift too.
- `burst_list` groups motion across gaps shorter than four intervals. A pop lasts at most three intervals. Ease labels describe where change peaks across the whole picture. They can't tell you which easing curve an animator used.
- `cuts_s` lists possible cuts. A visual event is a possible cut or the start of a burst peaking at 1.0 or higher after rounding.
- The first audio track is mixed to mono at 16 kHz. A hit is a level peak above −55 dBFS that rose at least 6 dB in 50 ms, with 80 ms between hits. We look within 100 ms of visual events and 60 ms of possible cuts. The `chance` fields average nine time shifts with wraparound. That's a rough comparison, especially on short clips. Missing denominators give JSON `null`.
- Tempo is a best guess from repeating level changes between 80 and 180 BPM. Speech and clicks can produce a number too. A quieter last half-second can trigger the fade flag even on an abrupt stop.

If you only need freeze start and end times, try FFmpeg's [freezedetect](https://ffmpeg.org/ffmpeg-filters.html#freezedetect). It uses a noise tolerance and minimum duration. We also want to compare low-level change, bursts and sound timing across edits.

## What we measured

One export each from seven Maybe Labs films. Percentages are rounded independently.

| Film | Motion | Drift | Near-static |
|---|---:|---:|---:|
| Developer tool | 34.4% | 31.1% | 34.4% |
| Sleep app | 35.7% | 58.6% | 5.7% |
| Invoice approval | 52.2% | 19.7% | 28.1% |
| Coffee dripper | 18.7% | 81.3% | 0.0% |
| Email for agents | 26.2% | 35.8% | 38.0% |
| Invoice approval, brand rules | 48.3% | 22.1% | 29.6% |
| Invoice approval, detailed prompt | 53.5% | 38.2% | 8.3% |

The detailed invoice film had 19.8 percentage points less near-static time than the first one. Most of that difference went into drift. Motion rose by just 1.3 points. One run each tells us little about what caused the difference.

### Why these thresholds?

We chose them by hand for motion graphics. At this resolution one pixel flipping from black to white contributes 0.0277 to the mean. Two contribute 0.0553 and ten contribute 0.277. That's the scale of the three bands when the change repeats across the smoothing window. A small moving cursor can slip through. A full-screen fade can score high.

We halved and doubled each cutoff on the same seven exports, keeping the other fixed.

| Median share across seven films | Half cutoff | Default | Double cutoff |
|---|---:|---:|---:|
| Near-static (0.015 / 0.03 / 0.06) | 25.9% | 28.1% | 32.5% |
| Motion (0.125 / 0.25 / 0.50) | 53.8% | 35.7% | 24.8% |

The coffee film went from 18.7% motion to 53.8% at the lower motion cutoff. We kept the original settings so we can compare edits consistently. We have no independent human labels to establish an optimal cutoff. To repeat the check, change `STATIC_THR` or `MOVE_THR` near the top of the file and rerun with a fresh output name.

Only motion graphics were benchmarked. Color changes at equal brightness can disappear. Grain, compression, camera shake and frame rate conversion can affect the measurements. Compare similar exports and watch the flagged sections before changing an edit.

## Testing

[Clean-install checks](https://github.com/Maybe-Labs-AI/motion-check/actions/workflows/test.yml) run with Python 3.12 on macOS, Ubuntu Linux and Windows. We ran the seven exports on macOS with Python 3.9.6 and FFmpeg 9.0.1.

Run `python -m unittest discover -s tests -v` from the repository root. Tests use synthetic inputs and need no project files.

If a measurement surprises you, [file an issue](https://github.com/Maybe-Labs-AI/motion-check/issues) with your FFmpeg version, the relevant numbers and what you saw at that timestamp. You can keep your video private.

MIT licensed.
