"""Exercise the CLI with a tiny, local, frame-addressable master."""

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "needs ffmpeg and ffprobe")
class HookCutTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        directory = tempfile.TemporaryDirectory()
        cls.addClassCleanup(directory.cleanup)
        cls.work = Path(directory.name)
        # The selected body starts at frame 51. Frame 50 is still blue, frame 51 is yellow.
        subprocess.run(
            [
                "ffmpeg",
                "-v",
                "error",
                "-f",
                "lavfi",
                "-i",
                (
                    "color=red:s=160x90:r=24:d=1[a];color=blue:s=160x90:r=24:d=1.125[b];"
                    "color=yellow:s=160x90:r=24:d=0.875[c];[a][b][c]concat=n=3:v=1:a=0"
                ),
                "-f",
                "lavfi",
                "-i",
                "sine=frequency=440:sample_rate=48000:duration=3",
                "-c:v",
                "libx264",
                "-c:a",
                "aac",
                str(cls.work / "film.mp4"),
            ],
            check=True,
        )
        segments = [
            {"shot_id": s, "start_frame": i * 24, "end_frame": (i + 1) * 24, "frames": 24}
            for i, s in enumerate("XYZ")
        ]
        (cls.work / "film.json").write_text(json.dumps({"frames": 72, "segments": segments}))
        (cls.work / "film.srt").write_text("1\n00:00:02,250 --> 00:00:02,750\n你好\nHello\n")

    def setUp(self):
        self.plan = json.loads((ROOT / "templates/audience/experiment.json").read_text())
        self.cut = {
            "master": "film.mp4",
            "edl": "film.json",
            "srt": "film.srt",
            "fps": 24,
            "hook_frames": 12,
            "hook_audio": {"shot": "X"},
            "openings": {
                "A": {"shot": "X", "crop": [20, 12, 120, 66]},
                "B": {"shot": "Y", "offset": 3},
            },
            "body": [{"shot": "Z", "offset": 3, "frames": 21}],
        }
        self.plan["cut"] = self.cut

    def invoke(self, *args):
        path = self.work / "plan.json"
        path.write_text(json.dumps(self.plan))
        return subprocess.run(
            [sys.executable, str(ROOT / "tools/cut-hooks.py"), str(path), *args],
            check=False,
            capture_output=True,
            text=True,
            cwd=ROOT,
        )

    def test_decode_output(self):
        out = self.work / "preview"
        proc = self.invoke("--out", out)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        tracks = {}
        for name in "AB":
            file = out / f"{name}.mp4"
            frames = subprocess.check_output(
                [
                    "ffmpeg",
                    "-v",
                    "error",
                    "-i",
                    file,
                    "-vf",
                    "scale=1:1",
                    "-pix_fmt",
                    "rgb24",
                    "-f",
                    "rawvideo",
                    "-",
                ]
            )
            self.assertEqual(len(frames), 33 * 3)
            self.assertGreater(frames[0 if name == "A" else 2], 200)
            self.assertGreater(frames[36], 200)
            self.assertGreater(frames[37], 200)
            audio = subprocess.check_output(
                ["ffmpeg", "-v", "error", "-i", file, "-f", "s16le", "-"]
            )
            self.assertTrue(any(audio))
            tracks[name] = (frames[36:], audio)
            text = (out / f"{name}.srt").read_text()
            self.assertIn("00:00:00,625 --> 00:00:01,125\n你好\nHello", text)
            edl = json.loads((out / f"{name}.edl.json").read_text())
            self.assertEqual(edl["segments"][1]["source_frame"], 51)
        self.assertEqual(tracks["A"], tracks["B"])
        proc = subprocess.run(
            [
                sys.executable,
                str(ROOT / "tools/audience.py"),
                "review",
                self.work / "plan.json",
                out / "releases.csv",
                "--json",
            ],
            check=True,
            capture_output=True,
            text=True,
        )
        self.assertEqual(json.loads(proc.stdout)["rounds"], [])
        self.assertNotEqual(self.invoke("--out", out).returncode, 0)

    def test_dry_run_then_bad_cuts_do_not_publish(self):
        self.assertEqual(self.invoke().returncode, 0)
        out = self.work / "invalid"
        for changes in (
            {"hook_frames": 26},
            {"fps": 25},
            {"master_sha256": "stale"},
            {"openings": {"A": {"shot": "X"}}},
            {"hook_audio": {"shot": "Z"}},
            {"body": [{"shot": "Z", "offset": 7, "frames": 16}]},
            {"body": [{"shot": "Z", "frames": 22, "crop": [20, 0, 160, 90]}]},
        ):
            self.plan["cut"] = self.cut | changes
            with self.subTest(changes=changes):
                proc = self.invoke("--out", out)
                self.assertNotEqual(proc.returncode, 0)
                self.assertNotIn("Traceback", proc.stderr)
                self.assertFalse(out.exists())

    def test_distinct_offsets_with_identical_decoded_openings_are_rejected(self):
        self.cut["openings"] = {"A": {"shot": "X"}, "B": {"shot": "X", "offset": 2}}
        out = self.work / "duplicates"
        proc = self.invoke("--out", out)
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("开场画面与其他版本重复", proc.stderr)
        self.assertFalse(out.exists())
