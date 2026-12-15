"""Check screen replacement on a temporary green rectangle with a foreground occluder."""

import importlib.util
import json
import shutil
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

TOOL = Path(__file__).resolve().parents[1] / "tools/screen-composite.py"


@unittest.skipUnless(
    shutil.which("ffmpeg") and shutil.which("ffprobe") and importlib.util.find_spec("numpy"),
    "needs FFmpeg, ffprobe and NumPy",
)
class ScreenTests(unittest.TestCase):
    def test_opaque_foreground_survives(self):
        with TemporaryDirectory() as tmp:
            plate, ui, out = [Path(tmp) / name for name in ("plate.png", "ui.png", "out.png")]
            frame = bytearray(100 * 80 * 3)
            for y in range(10, 70):
                for x in range(10, 90):
                    pos = 3 * (y * 100 + x)
                    if 45 <= x < 55 and y >= 45:
                        frame[pos] = 255
                    else:
                        frame[pos + 1] = 255
            for name, data in ((plate, frame), (ui, bytes([0, 0, 255]) * (100 * 80))):
                subprocess.run(
                    [
                        "ffmpeg",
                        "-v",
                        "error",
                        "-f",
                        "rawvideo",
                        "-pix_fmt",
                        "rgb24",
                        "-s",
                        "100x80",
                        "-i",
                        "-",
                        "-frames:v",
                        "1",
                        name,
                    ],
                    input=data,
                    check=True,
                )
            report = json.loads(subprocess.check_output([sys.executable, TOOL, plate, ui, out]))
            self.assertEqual(report["screen_px"], 80 * 60 - 10 * 25)
            pixels = subprocess.check_output(
                ["ffmpeg", "-v", "error", "-i", out, "-pix_fmt", "rgb24", "-f", "rawvideo", "-"]
            )

            def sample(x, y):
                start = 3 * (y * 100 + x)
                return list(pixels[start : start + 3])

            self.assertEqual(sample(5, 5), [0, 0, 0])
            self.assertEqual(sample(50, 55), [255, 0, 0])
            self.assertGreaterEqual(sample(40, 30)[2], 254)
