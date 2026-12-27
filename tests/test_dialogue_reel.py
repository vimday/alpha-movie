"""Frame and sample observations for back-to-back A/B dialogue exports."""

import hashlib
import importlib.util
import json
import shutil
import subprocess
import tempfile
import unittest
from array import array
from pathlib import Path

from tools import dialogue_reel

MEDIA = bool(
    shutil.which("ffmpeg") and shutil.which("ffprobe") and (shutil.which("magick") or importlib.util.find_spec("PIL"))
)


def report():
    return dict(
        before_label="First",
        after_label="Edit",
        reference="exports/release/A/old.mp4",
        after="exports/release/B/new.mp4",
        fps=24,
        reference_frames=96,
        total_frames=72,
        frame_map=[round(i * 0.75) for i in range(97)],
        segments=[dict(start=0, end=96, frames=72, mode="pause")],
    )


class DialogueReelTests(unittest.TestCase):
    def test_mapping_is_half_open_and_alternates_in_input_order(self):
        rows = dialogue_reel.plan(report(), "56-72, 8-32")
        self.assertEqual(
            [(r["pair"], r["side"], r["start"], r["end"]) for r in rows],
            [(1, "A", 56, 72), (1, "B", 42, 54), (2, "A", 8, 32), (2, "B", 6, 24)],
        )
        rows = dialogue_reel.plan(dict(fps=24, total_frames=72, before_label="v1", after_label="v2"), "0-72")
        self.assertEqual([r["frames"] for r in rows], [72, 72])

    def test_bad_mapping_ranges_and_speech_splits_fail_before_render(self):
        for text in ["", "10-12,", "1:10", "2-2", "-2-20", "9-97", "2-1", "2-3"]:
            with self.subTest(text=text), self.assertRaises(ValueError):
                dialogue_reel.plan(report(), text)
        for mapping in [
            None,
            [0, 1],
            [i // 2 for i in range(97)],
            [0] * 96 + [72],
            [False] + report()["frame_map"][1:],
        ]:
            with self.assertRaisesRegex(ValueError, "frame_map"):
                dialogue_reel.plan(report() | {"frame_map": mapping}, "0-96")
        data = report()
        data["segments"][0]["mode"] = "speech"
        with self.assertRaisesRegex(ValueError, "截断"):
            dialogue_reel.plan(data, "0-54")

    def test_hash_and_directory_checks_protect_existing_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data = report()
            old, new = [root / data[k] for k in ["reference", "after"]]
            for path in [old, new]:
                path.parent.mkdir(parents=True)
                path.write_bytes(b"source")
            spec = new.with_suffix(".finecut.json")
            out = root / "previous.mp4"
            out.write_bytes(b"keep")
            data.update(reference_sha256=hashlib.sha256(old.read_bytes()).hexdigest(), after_sha256="bad")
            spec.write_text(json.dumps(data))
            with self.assertRaisesRegex(ValueError, "SHA-256"):
                dialogue_reel.export(spec, "0-96", out)
            data["after_sha256"] = data["reference_sha256"]
            spec.write_text(json.dumps(data))
            with self.assertRaisesRegex(ValueError, "覆盖"):
                dialogue_reel.export(spec, "0-96", old)
            data["reference"] = "../old.mp4"
            spec.write_text(json.dumps(data))
            with self.assertRaisesRegex(ValueError, "相对路径"):
                dialogue_reel.export(spec, "0-96", out)
            self.assertEqual(out.read_bytes(), b"keep")
            self.assertEqual(old.read_bytes(), b"source")

    @unittest.skipUnless(MEDIA, "needs FFmpeg, ffprobe and Pillow or ImageMagick")
    def test_synthetic_sources_keep_picture_order_and_original_audio(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data = report()
            for key, color, frequency, seconds in [("reference", "red", 420, 4), ("after", "blue", 810, 3)]:
                video = root / data[key]
                video.parent.mkdir(parents=True)
                subprocess.run(
                    [
                        "ffmpeg",
                        "-v",
                        "error",
                        "-f",
                        "lavfi",
                        "-i",
                        f"color={color}:s=320x180:r=24:d={seconds}",
                        "-f",
                        "lavfi",
                        "-i",
                        f"sine=frequency={frequency}:duration={seconds}:sample_rate=48000",
                        "-c:v",
                        "libx264",
                        "-pix_fmt",
                        "yuv420p",
                        "-c:a",
                        "aac",
                        str(video),
                    ],
                    check=True,
                )
                data[key + "_sha256"] = hashlib.sha256(video.read_bytes()).hexdigest()
            spec = video.with_suffix(".finecut.json")
            spec.write_text(json.dumps(data))
            out = root / "preview.mp4"
            video.with_suffix(".bilingual.srt").write_text("1\n00:00:00,500 --> 00:00:00,750\n完整台词\nDialogue\n")
            with self.assertRaisesRegex(ValueError, "截断"):
                dialogue_reel.export(spec, "20-32", out)
            self.assertFalse(out.exists())
            result = dialogue_reel.export(spec, "8-32,56-72", out)
            self.assertEqual(result["frames"], 70)
            self.assertEqual(result["sha256"], hashlib.sha256(out.read_bytes()).hexdigest())
            # Check every actual video frame, including the exact two sides of each cut.
            rgb = subprocess.check_output(
                [
                    "ffmpeg",
                    "-v",
                    "error",
                    "-i",
                    str(out),
                    "-an",
                    "-vf",
                    "crop=16:16:640:360,scale=1:1,format=rgb24",
                    "-f",
                    "rawvideo",
                    "-",
                ]
            )
            self.assertEqual(len(rgb), 70 * 3)
            self.assertEqual(
                "".join("A" if red > blue else "B" for red, blue in zip(rgb[0::3], rgb[2::3], strict=True)),
                "A" * 24 + "B" * 18 + "A" * 16 + "B" * 12,
            )
            pcm = array(
                "h",
                subprocess.check_output(
                    ["ffmpeg", "-v", "error", "-i", str(out), "-vn", "-ac", "1", "-ar", "48000", "-f", "s16le", "-"]
                ),
            )
            for frame, hz in [(4, 420), (27, 810), (45, 420), (60, 810)]:
                samples = pcm[frame * 2000 : frame * 2000 + 12000]
                crossings = sum(a < 0 <= b for a, b in zip(samples[:-1], samples[1:], strict=True))
                self.assertAlmostEqual(crossings * 4, hz, delta=6)
