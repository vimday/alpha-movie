"""Exercise the local motion CLI on lossless synthetic plates."""

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from hashlib import sha256
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "tools" / "check_motion.py"


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "needs ffmpeg and ffprobe")
class MotionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        directory = tempfile.TemporaryDirectory()
        cls.addClassCleanup(directory.cleanup)
        cls.video = Path(directory.name) / "motion sample.mkv"
        # All three panels share the same stream metadata and presentation times.
        panels = (
            "testsrc2=s=160x90:r=24:d=2,fps=60[a];"
            "testsrc2=s=160x90:r=60:d=2[b];"
            "color=black:s=80x90:r=60:d=2[c];"
            "[a][b][c]hstack=inputs=3"
        )
        subprocess.run(
            [
                "ffmpeg",
                "-v",
                "error",
                "-f",
                "lavfi",
                "-i",
                panels,
                "-c:v",
                "ffv1",
                str(cls.video),
            ],
            check=True,
        )

    def cli(self, *args):
        return subprocess.run(
            [sys.executable, str(SCRIPT), str(self.video), *args],
            check=False,
            capture_output=True,
            text=True,
        )

    def report(self, *args):
        result = self.cli(*args)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_local_repeats_hidden_by_full_frame_motion(self):
        full = self.report("--threshold", "0.2")
        self.assertEqual(full["cadence"], "frame_updates")
        local = self.report("--roi", "0,0,160,90")
        self.assertEqual(local["stream"]["avg_frame_rate"], "60/1")
        self.assertAlmostEqual(local["decoded_fps"], 60, delta=0.1)
        self.assertEqual(local["range"], [0, 120])
        self.assertEqual(local["changed_pairs"], 47)
        self.assertAlmostEqual(local["updates_per_second"], 24, delta=0.5)
        self.assertEqual(set(local["update_gap_histogram_frames"]), {"2", "3"})
        self.assertEqual(local["cadence"], "possible_2_3_repeat")

    def test_review_box_is_bound_to_exact_cut_and_uses_picture_boundaries(self):
        board = self.video.with_name("board.json")
        marks = self.video.with_name("notes.json")
        shots = [
            {
                "id": str(i),
                "title": "测试",
                "edit": {"start_frame": i, "end_frame": i + 60},
            }
            for i in (0, 60)
        ]
        board.write_text(json.dumps({"fps": 60, "total_frames": 120, "shots": shots}))
        notes = {
            "movie_sha256": sha256(self.video.read_bytes()).hexdigest(),
            "board_sha256": sha256(board.read_bytes()).hexdigest(),
            "notes": [{"frame": 60, "text": "手", "rect": [0, 0, 0.4, 1]}],
        }
        marks.write_text(json.dumps(notes))
        args = ["--review", board, marks, "60"]
        result = self.report(*args)
        self.assertEqual(result["range"], [60, 120])
        self.assertEqual(result["roi"], [0, 0, 160, 90])
        self.assertEqual(result["cadence"], "possible_2_3_repeat")
        self.assertNotEqual(self.cli(*args, "--start", "3").returncode, 0)
        board.write_text(board.read_text() + " ")
        self.assertIn("版本不符", self.cli(*args).stderr)

    def test_native_motion_at_sixty(self):
        moving = self.report("--roi", "160,0,160,90", "--start", "21", "--end", "60")
        self.assertEqual(moving["frames"], 39)
        self.assertEqual(moving["changed_pairs"], 38)
        self.assertEqual(moving["longest_near_still_ranges"], [])
        self.assertEqual(moving["cadence"], "frame_updates")

    def test_static_is_a_hold_with_absolute_frame_numbers(self):
        still = self.report("--roi", "321,1,79,89", "--start", "35")
        self.assertEqual(still["cadence"], "still_or_hold")
        self.assertEqual(still["updates_per_second"], 0)
        self.assertEqual(still["longest_near_still_ranges"], [[35, 120]])

    def test_missing_timestamp_is_not_filled_with_a_duplicate(self):
        source = self.video
        self.video = source.with_name("variable.mkv")
        subprocess.run(
            [
                "ffmpeg",
                "-v",
                "error",
                "-i",
                str(source),
                "-vf",
                "select='not(eq(n,61))'",
                "-fps_mode",
                "passthrough",
                "-c:v",
                "ffv1",
                str(self.video),
            ],
            check=True,
        )
        moving = self.report("--roi", "160,0,160,90")
        self.assertEqual(moving["frames"], 119)
        self.assertFalse(moving["regular_pts"])
        self.assertEqual(moving["cadence"], "variable_timing")

    def test_out_of_bounds_is_not_silently_clamped(self):
        for args in [
            ("--roi", "321,1,80,89"),
            ("--start", "-1"),
            ("--end", "121"),
            ("--threshold", "nan"),
        ]:
            with self.subTest(args=args):
                bad = self.cli(*args)
                self.assertNotEqual(bad.returncode, 0)
                self.assertFalse(bad.stdout)
                self.assertNotIn("Traceback", bad.stderr)


if __name__ == "__main__":
    unittest.main()
