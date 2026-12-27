"""Portable frame, cue and sample checks for the vertical shorts workflow."""

from __future__ import annotations

import array
import importlib.util
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))

import cinema_short as short


def sample_plan():
    return {
        "title": "试剪",
        "disclaimer": "虚构",
        "end_frames": 48,
        "fps": 24,
        "size": [1920, 1080],
        "active_y": [60, 1020],
        "frames": 120,
        "cover": {"id": "cover", "picture": 2, "views": [[960, 540, 960]]},
        "shots": [
            {
                "id": "clock",
                "audio": [60, 72],
                "picture": 14,
                "views": [[960, 540, 960]],
            },
            {
                "id": "reply",
                "audio": [72, 84],
                "views": [[580, 540, 960], [1360, 540, 960]],
            },
            {"id": "flashback", "audio": [0, 24], "views": [[1040, 540, 960]]},
        ],
        "cues": [[4, 19, "昨天", "Yesterday"], [65, 82, "现在", "Now"]],
        "english": {"title": "Cut", "tagline": "Sample", "disclaimer": "Fiction"},
    }


class TestCinemaShort(unittest.TestCase):
    def test_caption_position_applies_only_to_requested_shot(self):
        plan = sample_plan()
        plan["shots"][0]["caption_y"] = 392
        shots = short.compile_edit(plan)["shots"]
        self.assertEqual(shots[0]["caption_y"], 392)
        self.assertNotIn("caption_y", shots[1])
        for bad in (True, None, -2, 1, 5.5, 1766):
            plan["shots"][0]["caption_y"] = bad
            with self.subTest(y=bad), self.assertRaisesRegex(ValueError, "caption_y"):
                short.compile_edit(plan)

    def test_discontinuous_picture_keeps_audio_and_captions(self):
        edit = short.compile_edit(sample_plan())
        self.assertEqual(edit["endcard"], [48, 96])
        self.assertEqual(edit["total_frames"], 96)
        self.assertEqual(
            edit["audio_runs"],
            [{"in": 60, "out": 84, "start": 0}, {"in": 0, "out": 24, "start": 24}],
        )
        self.assertEqual([s["picture"] for s in edit["shots"]], [14, 72, 0])
        self.assertEqual(
            [(c["start"], c["end"], c["en"]) for c in edit["cues"]],
            [(5, 22, "Now"), (28, 43, "Yesterday")],
        )
        self.assertEqual(edit["shots"][0]["crops"], [(690, 60, 540, 960)])
        self.assertEqual(edit["shots"][1]["crops"], [(40, 60, 1080, 960), (820, 60, 1080, 960)])

    def test_unsafe_cut_and_overlay_rejected(self):
        for cue in ([55, 61], [81, 99], [70, 83], [0, 0], [True, 2]):
            with self.subTest(cue=cue):
                plan = sample_plan()
                plan["cues"].append([*cue, "测试", "Test"])
                with self.assertRaises(ValueError):
                    short.compile_edit(plan)

    def test_out_of_range_and_invalid_crops(self):
        for field, bad in (
            ("views", []),
            ("views", [[960, 539, 962]]),
            ("views", [[2, 540, 960]]),
            ("audio", [2, 122]),
            ("picture", 117),
            ("id", "reply"),
        ):
            plan = sample_plan()
            plan["shots"][0][field] = bad
            with self.subTest(field=field, bad=bad), self.assertRaises(ValueError):
                short.compile_edit(plan)
        for key, bad in (
            ("picture", 120),
            ("picture", False),
            ("views", [[960, 0, 960]]),
        ):
            plan = sample_plan()
            plan["cover"][key] = bad
            with self.subTest(key=key), self.assertRaises(ValueError):
                short.compile_edit(plan)

    def test_dry_run_can_localize_without_pillow_or_master(self):
        with tempfile.TemporaryDirectory() as directory:
            recipe = Path(directory) / "recipe.json"
            recipe.write_text(json.dumps(sample_plan()), encoding="utf-8")
            out = subprocess.check_output([sys.executable, short.__file__, str(recipe), "--lang", "en"], text=True)
            self.assertEqual(json.loads(out)["title"], "Cut")

    def test_caption_line_wrap_does_not_truncate(self):
        class Face:
            @staticmethod
            def getlength(text):
                return len(text) * 60

        self.assertEqual(short.subtitle_lines("Cut the red tape", Face()), ["Cut the", "red tape"])
        text = "天空还有最后一片淡红色的云"
        self.assertEqual("".join(short.subtitle_lines(text, Face())), text)
        with self.assertRaises(ValueError):
            short.subtitle_lines("NoBreakAllowed", Face())

    def test_master_lock_keeps_previous_export_and_inputs(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            movie, out = root / "source.mp4", root / "cut.mp4"
            recipe = root / "cut.board.json"
            movie.write_bytes(b"master")
            out.write_bytes(b"approved")
            recipe.write_text(json.dumps(sample_plan() | {"source": movie.name, "sha256": "stale"}))
            with self.assertRaisesRegex(ValueError, "hash"):
                short.render(recipe, root / "different.mp4")
            for name in (out, movie):
                with self.assertRaisesRegex(ValueError, "distinct"):
                    short.render(recipe, name)
            self.assertEqual(movie.read_bytes(), b"master")
            self.assertEqual(out.read_bytes(), b"approved")

    @unittest.skipUnless(
        shutil.which("ffmpeg") and shutil.which("ffprobe") and importlib.util.find_spec("PIL"),
        "requires FFmpeg and Pillow",
    )
    def test_real_portrait_render_moves_one_cue_across_two_shots(self):
        try:
            font, _ = short.font_path(True)
        except ValueError as exc:
            self.skipTest(str(exc))
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source, out, recipe = (
                root / "source.mp4",
                root / "cut.mp4",
                root / "edit.json",
            )
            subprocess.run(
                [
                    *short.FF,
                    "-f",
                    "lavfi",
                    "-i",
                    "color=black:s=320x192:r=8:d=1,setparams=range=limited:colorspace=bt709:color_primaries=bt709:color_trc=bt709",
                    "-f",
                    "lavfi",
                    "-i",
                    "sine=frequency=480:sample_rate=48000:duration=1",
                    "-c:v",
                    "libx264",
                    "-colorspace",
                    "bt709",
                    "-color_primaries",
                    "bt709",
                    "-color_trc",
                    "bt709",
                    "-c:a",
                    "aac",
                    str(source),
                ],
                check=True,
            )
            plan = sample_plan() | {
                "source": source.name,
                "sha256": short.sha256(source),
                "size": [320, 192],
                "active_y": [0, 192],
                "frames": 8,
                "fps": 8,
                "end_frames": 16,
                "label": "DRAFT",
                "cover": {"id": "cover", "picture": 4, "views": [[160, 96, 192]]},
                "shots": [
                    {"id": "a", "audio": [0, 4], "views": [[160, 96, 192]], "caption_y": 120},
                    {
                        "id": "b",
                        "audio": [4, 8],
                        "views": [[112, 96, 192], [208, 96, 192]],
                        "caption_y": 1390,
                    },
                ],
                "cues": [[1, 7, "回声", "Echo"]],
            }
            recipe.write_text(json.dumps(plan), encoding="utf-8")
            report = short.render(recipe, out, "en", Path(font))
            self.assertEqual(report["stream"]["nb_frames"], 24)
            self.assertEqual(report["fail_count"], 0)
            self.assertEqual(report["movie_sha256"], short.sha256(out))
            self.assertEqual(json.loads(out.with_suffix(".qc.json").read_bytes()), report)
            self.assertTrue(out.with_suffix(".cover.jpg").is_file())
            for suffix, text in ((".en.srt", "Echo"), (".zh.srt", "回声")):
                captions = out.with_suffix(suffix).read_text(encoding="utf-8")
                self.assertIn("00:00:00,125 --> 00:00:00,875", captions)
                self.assertIn(text, captions)
            # Two white captions on an otherwise black clip. Check the actual encoded location.
            raw = subprocess.check_output(
                [
                    *short.FF,
                    "-i",
                    str(out),
                    "-frames:v",
                    "8",
                    "-pix_fmt",
                    "gray",
                    "-f",
                    "rawvideo",
                    "-",
                ]
            )
            for i in range(8):
                for y, visible in ((120, 1 <= i < 4), (1390, 4 <= i < 7)):
                    offset = (i * 1920 + y) * 1080
                    with self.subTest(frame=i, y=y):
                        self.assertEqual(max(raw[offset : offset + 156 * 1080]) > 128, visible)

    @unittest.skipUnless(shutil.which("ffmpeg"), "FFmpeg unavailable")
    def test_pcm_has_no_fade_across_picture_insert_and_exact_silent_tail(self):
        edit = short.compile_edit(sample_plan())
        raw = subprocess.check_output(
            short.FF
            + [
                "-f",
                "lavfi",
                "-i",
                "aevalsrc=0.25:s=48000:d=5",
                "-filter_complex",
                short.audio_graph(edit),
                "-map",
                "[audio]",
                "-f",
                "f32le",
                "-",
            ],
        )
        mono = array.array("f", raw)
        self.assertEqual(len(mono), 4 * short.RATE)
        self.assertEqual(mono[24000], 0.25)
        self.assertLess(abs(mono[48000]), 0.001)
        self.assertEqual(max(abs(n) for n in mono[96000:]), 0)


if __name__ == "__main__":
    unittest.main()
