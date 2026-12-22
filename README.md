# motion-check

Measure how much of a video moves, drifts or sits still.

We build [Maybe Labs](https://maybelabs.ai), a paid AI tool that makes product launch videos. Our own early films felt like slideshows, and "feels like a slideshow" is hard to fix or track. This script puts numbers on it, so you can compare two versions of a video and see which seconds to look at.

It is one Python file. It runs on your computer and uploads nothing.

## Quick start

You need Python 3.9 or later and [ffmpeg](https://ffmpeg.org/download.html) (which includes `ffprobe`) on your PATH. There is nothing to `pip install`.

```bash
git clone https://github.com/Maybe-Labs-AI/motion-check.git
cd motion-check
python3 motion_check.py yourfilm.mp4
```

Check several files, or every `.mp4` in a folder:

```bash
python3 motion_check.py before.mp4 after.mp4
python3 motion_check.py ./films --out results.json
```

Results are printed and also saved as JSON (`analysis.json` by default, replaced on each run).

## Example

A 30-second launch film for an invoice approval product, shortened to the main lines:

```text
== ledgerly.mp4 (30.1s)
  motion  ▄▄▅▅▄▄▆▆▂▃▅▁▅▄▂▄▂▃▃▄▁▂▅▃▂▃▅▂▁▁
  sound   ▇▇▇▇▇▇▇▆▆▆█▇▇▇▇▇▇▇▇▇▇▇▇▇▇▇▇▇▇▇
  frames: 51.9% motion, 19.7% slow drift, 28.4% static | truly static runs>0.5s: 6 (total 7.6s, longest 2.3s)
```

Each block in the `motion` and `sound` rows is about one second. Low blocks in the motion row are the quiet seconds. Here the film sits completely still for 7.6 seconds across six stretches.

## Reading the results

| Output | Meaning |
|---|---|
| `motion` | Share of frames with clear movement |
| `slow drift` | Share with slight movement, such as a slow zoom on a still image |
| `static` | Share where nothing visibly changes |
| `truly static runs` | Stretches of 0.5 seconds or more with no visible change |
| `still runs` | Stretches of 0.5 seconds or more without clear movement, so slow drift counts too |
| `bursts`, `shapes` | Separate bits of movement, and whether each speeds up, slows down or stays even |
| `big spikes` | Times of likely hard cuts, in seconds |
| `tempo` | Estimated music tempo, from 80 to 180 BPM. Ignore it when `strength` is low |
| `cuts`, `sync` | How often sound lands on cuts and movement, next to what chance would give. `None%` means there was nothing to compare |

## Using it to improve a video

| If you see | Check |
|---|---|
| High `static` | Do elements animate in and then freeze? Go to the low blocks in the motion row |
| Low `static`, very high `slow drift` | Is it mostly slow zooms over still images? That can still feel like a slideshow |
| One long static run | Is it a deliberate hold, such as time to read, or a gap? |
| `sync` close to chance | Cuts and music are probably not lined up |
| The same `tempo` on every film | Is your template or prompt choosing the music for you? |

There is no correct score, and holding still is often the right choice. The numbers work best for comparing versions of the same video.

## What we found in our own films

Seven AI-generated films, one run each:

| Film | Motion | Slow drift | Static |
|---|---|---|---|
| Developer tool | 34.3% | 31.2% | 34.4% |
| Sleep app | 35.7% | 58.6% | 5.7% |
| Invoice approval | 51.9% | 19.7% | 28.4% |
| Coffee dripper | 18.7% | 81.3% | 0.0% |
| Email for agents | 25.9% | 35.8% | 38.3% |
| Invoice approval, with brand rules | 47.9% | 22.1% | 29.9% |
| Invoice approval, long detailed prompt | 53.5% | 38.2% | 8.3% |

- **The detailed prompt had far less dead time.** For the same product, static time was 28.4% with a short prompt and 8.3% with a long, specific one. That is a single pair of films, so treat it as a hint, not proof.
- **Zero static does not mean lively.** The coffee film never fully stops, but 81.3% of it is slow drift.
- **Our prompt was picking the music.** The first, third, fifth and sixth films all came out at 119 to 124 BPM, because our own instructions asked for roughly that tempo.

## Use it in a script

This fails if any film is static for 30% or more of its length. It needs [jq](https://jqlang.org), and 30 is only an example:

```bash
python3 motion_check.py ./films --out results.json
jq -e 'all(.[]; .motion.static_pct < 30)' results.json
```

## How it works

1. ffmpeg decodes the video to 128x72 greyscale at 30 fps.
2. The script takes the average pixel change between each pair of frames, on a 0 to 255 scale.
3. Very large one-frame jumps are set aside as hard cuts, and the rest is lightly smoothed.
4. Above 0.25 counts as motion, 0.03 or below as static, and anything between as slow drift.

The thresholds are constants near the top of `motion_check.py`.

ffmpeg's own `freezedetect` filter finds frozen stretches and may be all you need. This script also separates slow drift from real movement, describes each burst, and compares movement with sound.

## Limits

- It measures the whole frame, so several things moving at once blend together.
- Small movements, such as a cursor or a line of text, may barely register at 128x72.
- We picked the thresholds by hand using our own motion graphics. Live footage may need different ones, since grain and camera shake also count as change.
- It cannot tell you whether a video or its music is any good.

## Feedback

If it gives a number that doesn't match what you see, please [open an issue](https://github.com/Maybe-Labs-AI/motion-check/issues) with the output and a short description of the clip.

MIT licensed.
