"""Frame mapping and offline review identity, using a tiny generated source."""

import base64
import json
import re
import shutil
import subprocess
import tempfile
import unittest
from hashlib import sha256
from pathlib import Path

from tools.cinema_review import build, checked_notes, timeline, verify_movie


def board():
    return {
        "fps": 24,
        "total_frames": 24,
        "title": "短片</script>",
        "shots": [
            {
                "id": "A",
                "title": "反应",
                "edit": {"start_frame": 0, "end_frame": 11},
                "video_prompt": "private",
            },
            {"id": "B", "title": "签字", "edit": {"start_frame": 11, "end_frame": 24}},
        ],
    }


class ReviewTests(unittest.TestCase):
    def test_cut_list_rejects_gaps_overlaps_and_reused_ids(self):
        self.assertEqual(timeline(board())["shots"][1]["start"], 11)
        for start, end in [(10, 24), (12, 24), (11, 23), (11, 25), (11.0, 24)]:
            data = board()
            data["shots"][1]["edit"].update(start_frame=start, end_frame=end)
            with self.assertRaises(ValueError):
                timeline(data)
        duplicate = board()
        duplicate["shots"][1]["id"] = "A"
        with self.assertRaises(ValueError):
            timeline(duplicate)

    def test_notes_bound_to_both_files_and_full_frame(self):
        lock = {"movie_sha256": "m", "board_sha256": "b"}
        note = {"frame": 23, "text": " 签字 ", "rect": [0, 0.2, 1, 0.8], "shot": "outdated"}
        data = dict(lock, notes=[note])
        self.assertEqual(
            checked_notes(data, lock, 24), [{"frame": 23, "text": "签字", "rect": [0, 0.2, 1, 0.8]}]
        )
        for key in lock:
            with self.assertRaisesRegex(ValueError, "版本"):
                checked_notes({**data, key: "stale"}, lock, 24)
        for change in [
            {"frame": True},
            {"frame": -1},
            {"frame": 24},
            {"text": "  "},
            {"rect": None},
            {"rect": [0, 0, 1]},
            {"rect": [0.3, 0.1, 0.8, 0.8]},
            {"rect": [0, 0, 0, 0.5]},
            {"rect": [0, 0, True, 0.5]},
            {"rect": [0, 0, float("nan"), 0.5]},
        ]:
            with self.assertRaises(ValueError):
                checked_notes(dict(lock, notes=[{**note, **change}]), lock, 24)

    def test_html_cannot_replace_inputs_through_a_link(self):
        with tempfile.TemporaryDirectory() as tmp:
            src, out = Path(tmp) / "cut.mp4", Path(tmp) / "review.html"
            src.write_bytes(b"source")
            out.symlink_to(src)
            with self.assertRaisesRegex(ValueError, "覆盖"):
                build(src, Path(tmp) / "board.json", out)
            self.assertEqual(src.read_bytes(), b"source")

    @unittest.skipUnless(
        shutil.which("ffmpeg") and shutil.which("ffprobe"), "needs ffmpeg and ffprobe"
    )
    def test_offline_page_round_trip_and_frame_lock(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            movie, script, page, notes = [
                root / f for f in ("cut.mp4", "board.json", "index.html", "notes.json")
            ]
            subprocess.run(
                [
                    "ffmpeg",
                    "-v",
                    "error",
                    "-f",
                    "lavfi",
                    "-i",
                    "color=blue:s=160x90:r=24:d=1",
                    "-c:v",
                    "libx264",
                    str(movie),
                ],
                check=True,
            )
            script.write_text(json.dumps(board()))
            lock = build(movie, script, page)
            self.assertEqual(lock["movie_sha256"], sha256(movie.read_bytes()).hexdigest())
            self.assertEqual(lock["board_sha256"], sha256(script.read_bytes()).hexdigest())
            entries = [{"frame": 11, "text": "</script><script>bad()</script>"}]
            notes.write_text(json.dumps(dict(lock, notes=entries)))
            build(movie, script, page, notes)
            html = page.read_text()
            self.assertNotIn("private", html)
            self.assertNotIn(entries[0]["text"], html)
            self.assertIn("default-src 'none'", html)
            meta = json.loads(re.search(r'id="meta">(.*?)</script>', html)[1])
            self.assertEqual(meta["notes"], entries)
            self.assertEqual(
                base64.b64decode(re.search(r'id="clip">(.*?)</script>', html)[1]),
                movie.read_bytes(),
            )
            for fps, total in [(24, 25), (25, 24)]:
                with self.assertRaisesRegex(ValueError, "帧率"):
                    verify_movie(movie, fps, total)
            script.write_text(json.dumps(board(), indent=2))
            with self.assertRaisesRegex(ValueError, "版本"):
                build(movie, script, page, notes)
            self.assertEqual(page.read_text(), html)
