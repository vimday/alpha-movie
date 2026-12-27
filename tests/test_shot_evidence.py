"""Check measurements against generated CFR samples, no user media or network."""

from __future__ import annotations

import json
import math
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tools import shot_evidence as se


def board(*cuts):
    return {
        "fps": 10,
        "total_frames": cuts[-1],
        "shots": [
            {"id": f"S{i}", "edit": {"start_frame": a, "end_frame": b, "frames": b - a}}
            for i, (a, b) in enumerate(zip(cuts[:-1], cuts[1:], strict=True))
        ],
    }


class TestValidation(unittest.TestCase):
    def test_bad_timeline_rejected_before_probing(self):
        duplicate = board(0, 10, 20)
        duplicate["shots"][1]["id"] = "S0"
        bad_count = board(0, 10)
        bad_count["shots"][0]["edit"]["frames"] = 9
        for invalid in (duplicate, bad_count, board(0, 5, 4), board(1, 3), board(False, 3)):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                se.analyze(Path("absent.mp4"), invalid)

    def test_millisecond_rounding_and_partial_frame_overlap(self):
        with tempfile.TemporaryDirectory() as tmp:
            srt = Path(tmp) / "test.srt"
            srt.write_text(
                "1\n00:00:00,042 --> 00:00:00,083\na\n\n2\n00:00:00,130 --> 00:00:00,180\nb\n"
            )
            self.assertEqual(list(se._mask(srt, 24, 6)), [0, 1, 0, 1, 1, 0])
            srt.write_text("not a cue")
            with self.assertRaises(ValueError):
                se._mask(srt, 24, 6)


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg unavailable")
class TestMeasurements(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        cls.movie = Path(temp.name) / "source.mkv"
        cls.mute = Path(temp.name) / "mute.mkv"
        # A one-frame flash at 4, then an intentional board cut to white at 10.
        video = "color=black:s=96x54:r=10:d=2,drawbox=color=white:t=fill:enable='eq(n,4)+gte(n,10)'"
        audio = "aevalsrc='if(eq(n,12000),0.8,if(eq(n,36000),-0.4,0))':s=48000:d=2"
        subprocess.run(
            [
                *se.FF,
                "-f",
                "lavfi",
                "-i",
                video,
                "-f",
                "lavfi",
                "-i",
                audio,
                "-c:v",
                "ffv1",
                "-c:a",
                "pcm_s16le",
                str(cls.movie),
            ],
            check=True,
        )
        subprocess.run(
            [*se.FF, "-i", str(cls.movie), "-an", "-c:v", "copy", str(cls.mute)], check=True
        )
        cls.movie.with_suffix(".zh.srt").write_text(
            "1\n00:00:00,100 --> 00:00:00,500\n对白\n", encoding="utf-8"
        )

    def test_detect_flash_ignore_cut_and_keep_peaks_outside_dialogue(self):
        result = se.analyze(self.movie, board(0, 10, 20))
        self.assertEqual(result["audio_channels"], 1)
        first, second = result["shots"]
        self.assertEqual(first["jump_frames"], [4, 5])
        self.assertEqual(first["motion_peak_frame"], 4)
        self.assertEqual(second["jump_frames"], [])
        self.assertIsNone(second["motion_peak_frame"])
        self.assertEqual(first["sample_frames"], [0, 2, 4, 7, 9])
        self.assertEqual(first["audio"]["peak_frame"], 2)
        self.assertEqual(first["audio"]["peak_s"], 0.25)
        self.assertEqual(first["outside_dialogue"]["frames"], 6)
        self.assertEqual(first["outside_dialogue"]["peak_frame"], 7)
        self.assertAlmostEqual(first["outside_dialogue"]["peak_dbfs"], -7.96, places=2)
        self.assertIsNone(second["audio"]["peak_dbfs"])
        self.assertEqual(second["audio"]["peaks"], [])
        json.dumps(result, allow_nan=False)

    def test_stereo_peaks_and_power_retain_phase_independent_levels_and_timing(self):
        target = self.movie.with_name("stereo.mkv")
        # In phase, opposite polarity, a right-only impulse, then a genuine float over.
        left = "if(lt(n,4800),0.9,if(lt(n,9600),0.8,if(eq(n,36000),1.1,0)))"
        right = "if(lt(n,4800),0.9,if(lt(n,9600),-0.8,if(eq(n,12000),-0.75,0)))"
        subprocess.run(
            [
                *se.FF,
                "-i",
                str(self.movie),
                "-f",
                "lavfi",
                "-i",
                f"aevalsrc='{left}|{right}':s=48000:d=2",
                "-map",
                "0:v:0",
                "-map",
                "1:a:0",
                "-c:v",
                "copy",
                "-c:a",
                "pcm_f32le",
                str(target),
            ],
            check=True,
        )
        result = se.analyze(
            target, board(0, 1, 2, 3, 20), dialogue=self.movie.with_suffix(".zh.srt")
        )
        self.assertEqual(result["audio_channels"], 2)
        same, opposite, right_only, over = [row["audio"] for row in result["shots"]]
        for level, amplitude in ((same, 0.9), (opposite, 0.8)):
            expected = round(20 * math.log10(amplitude), 2)
            self.assertEqual(level["peak_dbfs"], expected)
            self.assertEqual(level["rms_dbfs"], expected)
        self.assertEqual(result["shots"][0]["outside_dialogue"], same)
        self.assertIsNone(result["shots"][1]["outside_dialogue"])
        self.assertEqual(right_only["peak_s"], 0.25)
        self.assertEqual(right_only["peaks"][0]["sample"], 12000)
        self.assertEqual(right_only["peaks"][0]["channel"], 2)
        self.assertEqual(right_only["peak_dbfs"], -2.5)
        self.assertEqual(right_only["rms_dbfs"], round(10 * math.log10(0.75**2 / (4800 * 2)), 2))
        self.assertEqual(over["peak_dbfs"], 0.83)
        self.assertEqual(over["peaks"][0]["channel"], 1)
        self.assertEqual(over["peak_s"], 0.75)

    def test_explicit_dialogue_can_exclude_an_entire_shot(self):
        cues = self.movie.with_suffix(".other.srt")
        cues.write_text("1\n00:00:00,000 --> 00:00:01,200\nline\n")
        first, second = se.analyze(self.movie, board(0, 10, 20), dialogue=cues)["shots"]
        self.assertIsNone(first["outside_dialogue"])
        self.assertEqual(second["outside_dialogue"]["frames"], 8)

    def test_no_audio_and_single_frame_shot_without_pillow(self):
        plan = board(0, 1, 20)
        result = se.analyze(self.mute, plan)
        self.assertEqual(result["audio_channels"], 0)
        self.assertIsNone(result["dialogue"])
        self.assertIsNone(result["shots"][0]["motion_peak_frame"])
        self.assertIsNone(result["shots"][1]["audio"])
        output = self.mute.with_suffix(".png")
        with patch.dict(sys.modules, {"PIL": None}):
            self.assertEqual(se.sheet(self.mute, plan, output), output)
        self.assertEqual(output.read_bytes()[:8], b"\x89PNG\r\n\x1a\n")
        raw = subprocess.check_output(
            [
                *se.FF,
                "-i",
                str(output),
                "-vf",
                "scale=5:2:flags=area",
                "-pix_fmt",
                "gray",
                "-f",
                "rawvideo",
                "-",
            ]
        )
        self.assertLess(max(raw[:5]), 10)
        self.assertGreater(raw[-1], 220)

    def test_frame_rate_and_decoded_length(self):
        for spec in (board(0, 19), board(0, 21), dict(board(0, 20), fps=20)):
            with self.subTest(spec=spec), self.assertRaises(ValueError):
                se.analyze(self.mute, spec)

    def test_cli_writes_contact_sheet_and_evidence(self):
        source = self.movie.with_suffix(".board.json")
        source.write_text(json.dumps(board(0, 10, 20)))
        report = self.movie.with_suffix(".evidence.json")
        output = self.movie.with_suffix(".jpg")
        subprocess.run(
            [
                sys.executable,
                se.__file__,
                str(self.movie),
                str(source),
                "--out",
                str(report),
                "--sheet",
                str(output),
            ],
            check=True,
        )
        self.assertEqual(json.loads(report.read_bytes())["audio_frames"], 20)
        self.assertGreater(output.stat().st_size, 100)


if __name__ == "__main__":
    unittest.main()
