"""Black-box checks for the local screening kit; no project media or model required."""

import base64
import hashlib
import json
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

TOOL = Path(__file__).resolve().parents[1] / "tools/screen_openings.py"


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


class ScreeningTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.plan = self.root / "plan.json"
        self.data = {
            "experiment": "blind",
            "variable": "visual_hook",
            "control": "A",
            "pilot_per_variant": 1,
            "variants": {"A": {"shot": "X"}, "B": {"shot": "Z"}},
        }
        self.plan.write_text(json.dumps(self.data))

    def run_tool(self, *args, ok=True):
        result = subprocess.run(
            [sys.executable, str(TOOL), str(self.plan), *args],
            check=False,
            text=True,
            capture_output=True,
        )
        if ok:
            self.assertEqual(result.returncode, 0, result.stderr)
        else:
            self.assertNotEqual(result.returncode, 0)
            self.assertNotIn("Traceback", result.stderr)
        return result

    def test_review_preserves_early_exits_but_not_duplicates_or_known_viewers(self):
        r = {
            "experiment": "blind",
            "revision": digest(self.plan),
            "id": "one",
            "variant": "A",
            "known": False,
            "stages": 1,
            "answers": {"first": "不清楚", "interest": "no"},
        }
        full = dict(
            r,
            id="two",
            stages=3,
            answers={"first": "手机", "interest": "yes", "request": "约定", "ending": "椅子"},
        )
        for i, row in enumerate(
            (r, r, full, dict(full, id="seen", known=True), dict(full, revision="other"))
        ):
            (self.root / f"screening-{i}.json").write_text(json.dumps(row))
        d = json.loads(self.run_tool("--review", self.root).stdout)
        self.assertEqual(
            d["counts"]["A"], {"first": 2, "yes": 1, "no": 1, "unsure": 0, "scene": 1, "full": 1}
        )
        self.assertEqual(d["below_pilot"], ["B"])
        self.assertEqual(sum(d["excluded"].values()), 3)
        (self.root / "screening-1.json").write_text(json.dumps(dict(r, variant="B")))
        self.run_tool("--review", self.root, ok=False)
        (self.root / "screening-1.json").write_text(json.dumps(dict(r, stages=3)))
        self.run_tool("--review", self.root, ok=False)

    @unittest.skipUnless(
        shutil.which("ffmpeg") and shutil.which("ffprobe"), "needs ffmpeg and ffprobe"
    )
    def test_branch_has_same_audio_and_caption_band_and_identical_rest(self):
        film = self.root / "master.mp4"
        board = self.root / "board.json"
        out = self.root / "out"
        subprocess.run(
            [
                "ffmpeg",
                "-v",
                "error",
                "-f",
                "lavfi",
                "-i",
                (
                    "color=red:s=160x90:r=24:d=1[x];color=blue:s=160x90:r=24:d=1[y];"
                    "color=green:s=160x90:r=24:d=1[z];[x][y][z]concat=n=3:v=1:a=0"
                ),
                "-f",
                "lavfi",
                "-i",
                "sine=frequency=440:sample_rate=48000:duration=3",
                "-c:v",
                "libx264",
                "-c:a",
                "aac",
                str(film),
            ],
            check=True,
        )
        shots = [
            {"id": k, "edit": {"start_frame": i * 24, "end_frame": (i + 1) * 24, "frames": 24}}
            for i, k in enumerate("XYZ")
        ]
        for start, stop, valid in ((18, 26, False), (9, 23, True)):
            shots[0]["voice"] = [start, stop]
            board.write_text(json.dumps({"shots": shots, "fps": 24, "total_frames": 72}))
            self.data.update(
                master=film.name,
                master_sha256=digest(film),
                board=board.name,
                board_sha256=digest(board),
                first_scene_end="Y",
                matte=10,
            )
            self.plan.write_text(json.dumps(self.data))
            self.run_tool("--out", out, ok=valid)
            self.assertEqual(out.exists(), valid)
        qc = json.loads((out / "qc.json").read_text())
        a, b = qc["decoded"].values()
        self.assertNotEqual(a["hook"], b["hook"])
        self.assertEqual([a["body"], a["audio"]], [b["body"], b["audio"]])
        html = (out / "screening.html").read_text()
        data = json.loads(
            re.search(r'<script id="data" type="application/json">(.*?)</script>', html)[1]
        )
        self.assertEqual(data["revision"], digest(self.plan))
        self.assertNotIn("__PACK__", html)
        frame = subprocess.check_output(
            [
                "ffmpeg",
                "-v",
                "error",
                "-i",
                "pipe:0",
                "-frames:v",
                "1",
                "-vf",
                "scale=16:9",
                "-f",
                "rawvideo",
                "-pix_fmt",
                "rgb24",
                "-",
            ],
            input=base64.b64decode(data["heads"]["B"]),
        )
        self.assertGreater(frame[0], 200)  # red matte on the green variant
        self.assertGreater(frame[4 * 16 * 3 + 1], 100)
        self.run_tool("--out", out, ok=False)
        board.write_text("{}")
        self.run_tool(ok=False)
