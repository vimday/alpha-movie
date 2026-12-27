"""Audio conformance tests using only generated stereo PCM."""

from __future__ import annotations

import hashlib
import importlib.util
import shutil
import subprocess
import tempfile
import unittest
import wave
from pathlib import Path
from unittest.mock import patch

from tools.dialogue_audio import _open_pcm, conform, parse_ebur128_summary
from tools.dialogue_timing import frame_map

MEDIA = shutil.which("ffmpeg") and all(importlib.util.find_spec(lib) for lib in ("numpy", "scipy"))
SPF = 2000


def timing(total, *edits):
    return dict(fps=24, segments=edits, frames=frame_map(total, edits))


def segment(a, b, n, mode):
    return dict(start=a, end=b, frames=n, mode=mode, note="对白")


class WAVTests(unittest.TestCase):
    def test_read_only_final_summary(self):
        result = parse_ebur128_summary(
            "Peak: -6.0 dBFS\nSummary:\n I: -19.2 LUFS\n LRA: 4.3 LU\n Peak: -2.0 dBFS\n"
        )
        self.assertEqual(result, {"integrated_lufs": -19.2, "lra_lu": 4.3, "true_peak_dbfs": -2.0})

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "requires FFmpeg")
    def test_legacy_wave_reader_preserves_pcm(self):
        pcm = bytes(range(256)) * 48
        subprocess.run(
            [
                "ffmpeg",
                "-v",
                "error",
                "-f",
                "s24le",
                "-ar",
                "48000",
                "-ac",
                "2",
                "-i",
                "-",
                "-c:a",
                "pcm_s24le",
                str(self.source),
            ],
            input=pcm,
            check=True,
        )
        original = wave.open

        def legacy(path, mode):
            if Path(path) == self.source:
                raise wave.Error("unknown format: 65534")
            return original(path, mode)

        with (
            patch.object(wave, "open", legacy),
            _open_pcm(self.source, self.source.parent) as reader,
        ):
            self.assertEqual(reader.readframes(reader.getnframes()), pcm)

    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.source = Path(root.name) / "录音.wav"
        self.dest = self.source.with_name("试听.wav")
        self.dest.write_bytes(b"previous")

    def write(self, pcm, width=3):
        with wave.open(str(self.source), "wb") as f:
            f.setparams((2, width, 48000, 0, "NONE", ""))
            f.writeframes(pcm)

    def read(self):
        with wave.open(str(self.dest), "rb") as f:
            self.assertEqual(f.getparams()[:3], (2, 3, 48000))
            return f.readframes(f.getnframes())

    def test_rejects_wrong_source_duration_map_mode_and_overlapping_trims(self):
        self.write(bytes(16 * SPF * 6))
        t = timing(16, segment(2, 8, 4, "speech"))
        wrong = t["frames"].copy()
        wrong[5] += 1
        for bad in (
            timing(17),
            t | {"fps": 0},
            t | {"frames": wrong},
            t | {"segments": [segment(2, 8, 4, "bad")]},
            t | {"segments": [*t["segments"], segment(7, 9, 1, "pause")]},
        ):
            with self.subTest(case=bad), self.assertRaises(ValueError):
                conform(self.source, self.dest, bad)
        with self.assertRaises(ValueError):
            conform(self.source, self.source, t)
        self.write(bytes(16 * SPF * 4), width=2)
        with self.assertRaises(ValueError):
            conform(self.source, self.dest, t)
        self.assertEqual(self.dest.read_bytes(), b"previous")

    @unittest.skipUnless(MEDIA, "Requires NumPy, SciPy and FFmpeg")
    def test_pitch_handles_channel_relationship_tail_and_repeatability(self):
        import numpy as np

        tone = 0.38 * np.sin(2 * np.pi * 230 * np.arange(48 * SPF) / 48000)
        sig = np.stack((tone, -tone), axis=1)
        pcm = np.rint(sig * 2**23).astype("<i4").view(np.uint8).reshape(-1, 4)[:, :3].tobytes()
        self.write(pcm + bytes(60 * SPF * 6))
        t = timing(108, segment(4, 36, 27, "speech"), segment(36, 45, 1, "pause"))
        report = conform(self.source, self.dest, t)
        self.assertEqual(report["samples"], 95 * SPF)
        self.assertEqual(report["sha256"], hashlib.sha256(self.dest.read_bytes()).hexdigest())
        self.assertLessEqual(report["loudness"]["true_peak_dbfs"], -1)
        out = self.read()
        self.assertEqual(out[: 4 * SPF * 6], pcm[: 4 * SPF * 6])
        self.assertEqual(out[32 * SPF * 6 :], pcm[45 * SPF * 6 :] + bytes(60 * SPF * 6))
        wave32 = np.zeros((35 * SPF * 2, 4), dtype="u1")
        wave32[:, 1:] = np.frombuffer(out[: 35 * SPF * 6], "u1").reshape(-1, 3)
        signal = wave32.view("<i4").reshape(-1, 2) / 2**31
        self.assertLess(np.max(np.abs(signal.sum(axis=1))), 2e-7)
        body = signal[4 * SPF : 31 * SPF, 0]
        peak = np.argmax(abs(np.fft.rfft(body * np.hanning(len(body))))) * 48000 / len(body)
        self.assertAlmostEqual(peak, 230, delta=1.5)
        self.assertLess(np.max(np.abs(np.diff(signal[:, 0]))), 0.04)
        self.assertEqual(conform(self.source, self.dest, t), report)

    @unittest.skipUnless(MEDIA, "Requires NumPy, SciPy and FFmpeg")
    def test_digital_silence_stays_silent(self):
        self.write(bytes(36 * SPF * 6))
        conform(
            self.source,
            self.dest,
            timing(36, segment(0, 18, 1, "pause"), segment(18, 36, 16, "speech")),
        )
        self.assertEqual(self.read(), bytes(17 * SPF * 6))

    @unittest.skipUnless(MEDIA, "Requires NumPy, SciPy and FFmpeg")
    def test_refuse_hot_untouched_pcm_and_keep_previous_output(self):
        self.write(bytes([255, 255, 127]) * 2 * SPF * 24)
        with self.assertRaisesRegex(ValueError, "ceiling"):
            conform(self.source, self.dest, timing(24))
        self.assertEqual(self.dest.read_bytes(), b"previous")
