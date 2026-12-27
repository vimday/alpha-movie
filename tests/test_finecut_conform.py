"""Frame-accurate picture assembly on local, isolated media."""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tools import cinema_finecut as cut


def example():
    common = {"group": "scene", "source": "camera", "title": "小样"}
    return {
        "version": 1,
        "title": "短片",
        "after_label": "精剪",
        "reference": "before.mp4",
        "fps": 24,
        "canvas": [64, 48],
        "active_height": 32,
        "total_frames": 8,
        "anchors": [0, 4, 8],
        "sources": {
            "camera": {
                "path": "take #1.mp4",
                "width": 64,
                "height": 48,
                "frames": 249,
                "matrix": "bt709",
            }
        },
        "shots": [
            dict(common, id="A", start=0, end=4, src_in=2, crop=[0, 8, 64, 32]),
            dict(common, id="B", start=4, end=8, src_in=245, crop=[0, 0, 64, 48], full_frame=True),
        ],
    }


class TestFinecutPlan(unittest.TestCase):
    def test_source_out_is_exclusive_and_may_equal_media_end(self):
        board = cut.compile_board(example())
        self.assertEqual(
            (board["title"], board["fps"], board["total_frames"]), ("短片 · 精剪", 24, 8)
        )
        self.assertEqual(
            [(s["id"], s["src_in"], s["src_out"]) for s in board["shots"]],
            [("A", 2, 6), ("B", 245, 249)],
        )
        self.assertEqual(
            board["shots"][1]["edit"],
            {"start_frame": 4, "end_frame": 8, "frames": 4, "duration_s": 0.1667},
        )

    def test_bad_handles_crop_fade_or_missing_locked_edit(self):
        for change in (
            {"source": "missing"},
            {"src_in": -1},
            {"src_in": True},
            {"src_in": 246},
            {"crop": [0, 1, 64, 46]},
            {"crop": [2, 0, 64, 48]},
            {"crop": [0, 0, 64, 0]},
            {"crop": [0, 0, 64, 32]},
            {"fade_in": -1},
            {"fade_in": 3, "fade_out": 2},
            {"id": "A"},
            {"start": 3, "src_in": 0},
            {"start": 5},
            {"end": 7},
        ):
            plan = example()
            plan["shots"][1].update(change)
            with self.subTest(change=change), self.assertRaises(ValueError):
                cut.compile_board(plan)
        for change in (
            {"version": 2},
            {"fps": 0},
            {"canvas": [63, 48]},
            {"active_height": 46},
            {"anchors": [3]},
        ):
            with self.subTest(change=change), self.assertRaises(ValueError):
                cut.compile_board(example() | change)

    def test_filter_keeps_active_area_and_fades_in_record_frame_units(self):
        plan = example()
        plan["sources"]["camera"]["matrix"] = "bt601"
        active, full = plan["shots"]
        graph = cut.filters(plan, active | {"fade_in": 1, "fade_out": 2}, 32)
        for part in (
            "crop=64:32:0:8",
            "scale=32:16",
            "in_color_matrix=bt601",
            "out_color_matrix=bt709",
            "fade=t=in:s=0:n=1",
            "fade=t=out:s=2:n=2",
            "pad=32:24:0:4:black",
        ):
            self.assertIn(part, graph)
        self.assertIn("pad=32:24:0:0:black", cut.filters(plan, full, 32))
        for bad in (0, -32, 31, 36):
            with self.subTest(width=bad), self.assertRaises(ValueError):
                cut.filters(plan, active, bad)


class TestFinecutSources(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.prod = Path(temp.name).resolve()
        self.plan = example()
        self.src = self.plan["sources"]["camera"]
        self.take = self.prod / self.src["path"]
        self.take.write_bytes(b"locked footage")
        self.src["sha256"] = hashlib.sha256(self.take.read_bytes()).hexdigest()
        self.reference = self.prod / self.plan["reference"]
        self.reference.write_bytes(b"reference")
        self.out = self.prod / "previous.mp4"
        self.out.write_bytes(b"published cut")
        self.meta = dict(
            width=64, height=48, nb_frames="249", avg_frame_rate="24/1", r_frame_rate="24/1"
        )

    def test_source_lock_checks_content_and_stream_geometry_for_each_alias(self):
        with patch.object(
            cut.subprocess, "check_output", return_value=json.dumps({"streams": [self.meta]})
        ):
            cut.verify_sources(self.prod, self.plan)
            self.plan["sources"]["second"] = self.src | {"sha256": "stale"}
            with self.assertRaises(ValueError):
                cut.verify_sources(self.prod, self.plan)
        for change in (
            {"width": 66},
            {"height": 50},
            {"nb_frames": "248"},
            {"avg_frame_rate": "25/1"},
            {"r_frame_rate": "30/1"},
        ):
            meta = self.meta | change
            with (
                self.subTest(change=change),
                patch.object(
                    cut.subprocess, "check_output", return_value=json.dumps({"streams": [meta]})
                ),
                self.assertRaises(ValueError),
            ):
                cut.verify_sources(self.prod, example() | {"sources": {"camera": self.src}})

    def test_stale_lock_cannot_replace_previous_cut(self):
        self.take.write_bytes(b"new footage")
        with (
            patch.object(
                cut.subprocess, "check_output", return_value=json.dumps({"streams": [self.meta]})
            ),
            self.assertRaises(ValueError),
        ):
            cut.picture(self.prod, self.plan, self.out)
        self.assertEqual(self.out.read_bytes(), b"published cut")

    def test_reference_and_source_are_protected_and_paths_cannot_escape(self):
        with patch.object(
            cut.subprocess, "check_output", return_value=json.dumps({"streams": [self.meta]})
        ):
            for bad in (self.reference, self.take, self.prod / "wrong.mov"):
                with self.subTest(bad=bad), self.assertRaises(ValueError):
                    cut.picture(self.prod, self.plan, bad)
            for rel in ("../other/take.mp4", str(self.take)):
                self.src["path"] = rel
                with self.subTest(rel=rel), self.assertRaises(PermissionError):
                    cut.verify_sources(self.prod, self.plan)
        self.assertEqual(self.take.read_bytes(), b"locked footage")
        self.assertEqual(self.reference.read_bytes(), b"reference")

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "requires FFmpeg")
    def test_real_short_trim_long_seek_letterbox_and_atomic_validation(self):
        # Eight marked frames make a one-frame seek error visible even when the output length is correct.
        levels = {2: 48, 3: 192, 4: 80, 5: 160, 245: 100, 246: 220, 247: 120, 248: 60}
        raw = b"".join(
            bytes([levels.get(i, 16)]) * (64 * 48) + bytes([128]) * (64 * 24) for i in range(249)
        )
        subprocess.run(
            [
                *cut.FF,
                "-y",
                "-f",
                "rawvideo",
                "-pix_fmt",
                "yuv420p",
                "-s",
                "64x48",
                "-framerate",
                "24",
                "-i",
                "-",
                "-c:v",
                "libx264",
                "-crf",
                "0",
                "-g",
                "249",
                "-sc_threshold",
                "0",
                str(self.take),
            ],
            input=raw,
            check=True,
        )
        self.src["sha256"] = cut.digest(self.take)
        cut.picture(self.prod, self.plan, self.out, width=32)
        sidecar = self.out.with_suffix(".board.json")
        self.assertEqual(json.loads(sidecar.read_bytes()), cut.compile_board(self.plan))
        cut.verify_movie(self.out, 24, 8)
        tags = json.loads(
            subprocess.check_output(
                [
                    "ffprobe",
                    "-v",
                    "error",
                    "-select_streams",
                    "v:0",
                    "-show_entries",
                    "stream=color_primaries,color_space,color_transfer",
                    "-of",
                    "json",
                    str(self.out),
                ]
            )
        )["streams"][0]
        self.assertEqual(
            tags,
            {"color_space": "bt709", "color_primaries": "bt709", "color_transfer": "iec61966-2-1"},
        )
        pixels = subprocess.check_output(
            [*cut.FF, "-i", str(self.out), "-pix_fmt", "yuv420p", "-f", "rawvideo", "-"]
        )
        stride = 32 * 24 * 3 // 2
        self.assertEqual(len(pixels), 8 * stride)
        for index, level in enumerate(levels.values()):
            with self.subTest(index=index):
                self.assertAlmostEqual(pixels[index * stride + 12 * 32 + 16], level, delta=4)
                self.assertAlmostEqual(
                    pixels[index * stride + 16], 16 if index < 4 else level, delta=4
                )
        saved = self.out.read_bytes()
        sidecar.write_text("previous board", encoding="utf-8")
        with (
            patch.object(cut, "verify_movie", side_effect=ValueError("bad timestamps")),
            self.assertRaisesRegex(ValueError, "bad timestamps"),
        ):
            cut.picture(self.prod, self.plan, self.out)
        self.assertEqual(self.out.read_bytes(), saved)
        self.assertEqual(sidecar.read_text(encoding="utf-8"), "previous board")
        self.assertEqual(cut.digest(self.take), self.src["sha256"])
        self.assertEqual(self.reference.read_bytes(), b"reference")


if __name__ == "__main__":
    unittest.main()
