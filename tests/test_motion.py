import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import motion_check as mc


class Measurements(unittest.TestCase):
    def measure(self, values):
        with patch.object(mc, "frame_energy", return_value=values):
            return mc.analyse_motion("test")

    def test_strong_sustained_change(self):
        m = self.measure([80] * 30)
        self.assertEqual(m["moving_pct"], 100)
        self.assertEqual(m["cuts_s"], [])

    def test_two_holds(self):
        m = self.measure([0] * 29 + [200] + [0] * 30)
        self.assertEqual(m["cuts_s"], [1])
        self.assertEqual(m["static_ranges_s"], [[0, 0.967], [1, 2]])
        self.assertEqual(m["bursts"], 0)
        self.assertEqual(m["moving_pct"], 1.7)

    def test_bursts_stop_at_cut(self):
        self.assertEqual(self.measure([1]*10 + [99] + [2]*10)["bursts"], 2)

    def test_cut_into_moving_scene(self):
        for before, after in ([0] * 10, [27, 17, 10, 6, 3]), ([3, 6, 10, 17, 27], [0] * 10):
            m = self.measure(before + [197] + after)
            self.assertEqual(m["cuts_s"], [round((len(before) + 1) / 30, 3)])
            self.assertLess(max(b["peak"] for b in m["burst_list"]), 30)

    def test_fade_is_not_a_cut(self):
        self.assertEqual(self.measure([0, 7, 17, 27, 37, 50, 64, 15, 7, 0])["cuts_s"], [])

    def test_thresholds(self):
        for pixels, key in [(1, "static_pct"), (2, "slow_drift_pct"),
                            (9, "slow_drift_pct"), (10, "moving_pct")]:
            m = self.measure([pixels * 255 / (128 * 72)] * 30)
            self.assertEqual(m[key], 100)

    def test_shift_wraps(self):
        self.assertEqual(mc.sync([0.1], [0.9], [0.2], 1), (0, 1, 0, 1))
        self.assertEqual(mc.sync([], [], [1], 2), (None,) * 4)


class CleanInstall(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.clip = self.root / "sample test.MP4"
        self.encode(self.clip)

    def encode(self, dest, *audio):
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i",
                        "color=black:s=128x72:r=30:d=1", *audio, "-c:v", "mpeg4",
                        str(dest)], check=True)

    def cli(self, *args, status=0, expected_sound=None):
        proc = subprocess.run([sys.executable, "-I", str(Path(mc.__file__).resolve()), *args],
                              cwd=self.root, capture_output=True, timeout=30)
        self.assertEqual(proc.returncode, status, proc.stderr)
        if expected_sound is not None:
            self.assertIn(b"  sound   " + expected_sound, proc.stdout.splitlines())
        if not status:
            self.assertNotIn(b"None%", proc.stdout)
        out = self.root / "analysis.json"
        if out.exists():
            return json.loads(out.read_text())

    def test_folder(self):
        result = self.cli(".", expected_sound=b"(none)")[self.clip.name]
        self.assertEqual(result["motion"]["static_pct"], 100)
        self.assertEqual(result["motion"]["sampled_frames"], 30)
        self.assertFalse(result["audio"]["has_audio"])

    def test_bad_input_and_name_collision(self):
        other = self.root / "other"
        other.mkdir()
        (other / self.clip.name).write_bytes(self.clip.read_bytes())
        (other / "bad.mp4").write_bytes(b"broken")
        self.assertEqual(len(self.cli(".", "other", status=1)), 2)

    def test_folder_skips_hidden_files(self):
        (self.root / "._sample test.MP4").write_bytes(b"not a video")
        self.assertEqual(list(self.cli(".")), [self.clip.name])

    def test_damaged_audio_keeps_motion(self):
        clip, out = self.root / "sound.mp4", self.root / "sound.json"
        self.encode(clip, "-f", "lavfi", "-i", "sine=duration=1")
        error = subprocess.CalledProcessError(1, "ffmpeg")
        with patch.object(mc, "load_audio", side_effect=error), \
                patch.object(sys, "argv", ["motion_check.py", str(clip), "--out", str(out)]), \
                patch("builtins.print") as output, \
                self.assertRaises(SystemExit) as stop:
            mc.main()
        self.assertEqual(stop.exception.code, 1)
        output.assert_any_call("  sound   (decode failed)")
        result = json.loads(out.read_text())["sound.mp4"]
        self.assertEqual(result["motion"]["static_pct"], 100)
        self.assertEqual(result["audio"], {"has_audio": False, "error": "audio could not be decoded"})

    def test_audio_offset(self):
        self.encode(self.root / "offset.mp4", "-itsoffset", "0.5", "-f", "lavfi",
                    "-i", "sine=duration=1")
        result = self.cli("offset.mp4")["offset.mp4"]
        self.assertEqual(result["duration_s"], 1)
        self.assertAlmostEqual(result["audio"]["first_sound_s"], 0.5, delta=0.05)

    def test_no_overwrite(self):
        original = self.clip.read_bytes()
        self.cli(".", "--out", self.clip.name, status=1)
        self.assertEqual(original, self.clip.read_bytes())


if __name__ == "__main__":
    unittest.main()
