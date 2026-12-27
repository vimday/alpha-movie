"""Conform 48 kHz stereo dialogue to a frame map, keeping untouched PCM sample-exact."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import wave
from pathlib import Path
from tempfile import TemporaryDirectory

if __package__:
    from .dialogue_timing import frame_map
else:
    from dialogue_timing import frame_map

RATE = 48_000
UNIT = 1 << 23


def _check(condition, message):
    if not condition:
        raise ValueError(message)


def parse_ebur128_summary(log: str) -> dict[str, float | None]:
    """Read only the final FFmpeg EBU R128 summary, ignoring running measurements."""
    summary = log.rpartition("Summary:")[2]

    def value(label, unit):
        match = re.search(rf"^\s*{label}:\s*(-?\d+(?:\.\d+)?)\s*{unit}\b", summary, re.MULTILINE)
        return float(match[1]) if match else None

    return {
        "integrated_lufs": value("I", "LUFS"),
        "lra_lu": value("LRA", "LU"),
        "true_peak_dbfs": value("Peak", "dBFS"),
    }


def _open_pcm(source: Path, work: Path):
    try:
        return wave.open(str(source), "rb")
    except wave.Error as exc:
        # Python 3.11 cannot open WAVE_FORMAT_EXTENSIBLE. Remux only verified PCM.
        if "65534" not in str(exc):
            raise
    info = json.loads(
        subprocess.check_output(
            [
                "ffprobe",
                "-v",
                "error",
                "-select_streams",
                "a:0",
                "-show_entries",
                "format=format_name:stream=codec_name,channels,sample_rate",
                "-of",
                "json",
                str(source.resolve()),
            ]
        )
    )
    stream = info["streams"][0]
    _check(
        info["format"]["format_name"] == "wav"
        and stream["codec_name"] == "pcm_s24le"
        and stream["channels"] == 2
        and int(stream["sample_rate"]) == RATE,
        "Expected 48 kHz stereo 24-bit PCM",
    )
    raw = work / "original.s24le"
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-nostdin",
            "-xerror",
            "-i",
            str(source.resolve()),
            "-map",
            "0:a:0",
            "-c:a",
            "copy",
            "-f",
            "s24le",
            str(raw),
        ],
        check=True,
    )
    _check(raw.stat().st_size % 6 == 0, "Truncated PCM")
    normalized = work / "input.pcm.wav"
    with wave.open(str(normalized), "wb") as dst, raw.open("rb") as data:
        dst.setparams((2, 3, RATE, raw.stat().st_size // 6, "NONE", ""))
        while chunk := data.read(6 * 65536):
            dst.writeframesraw(chunk)
    raw.unlink()
    return wave.open(str(normalized), "rb")


def _layout(timing, count):
    fps = timing["fps"]
    _check(type(fps) is int and fps > 0 and RATE % fps == 0, "Expected integer samples per frame")
    spf = RATE // fps
    _check(spf >= 480, "Use a frame rate up to 100 fps")
    mapping = timing["frames"]
    _check(
        len(mapping) > 1 and (len(mapping) - 1) * spf == count,
        "Timeline does not match source duration",
    )
    _check(all(type(v) is int for v in mapping) and mapping[0] == 0, "Invalid frame map")
    _check(mapping == frame_map(len(mapping) - 1, timing["segments"]), "Inconsistent frame map")
    return spf


def _pause(x, n):
    """Leave both handles intact and hide the excision under a smooth central overlap."""
    import numpy as np

    width = min(3840, n // 2)
    first = (n - width) // 2
    out = x[:n].copy()
    t = np.linspace(0, np.pi / 2, width)
    left = out[first : first + width]
    right = x[len(x) - n + first : len(x) - n + first + width]
    power = float(np.sum(left * left) * np.sum(right * right))
    corr = float(np.sum(left * right)) / max(1e-12, power**0.5)
    # Equal power for diffuse room tone, unity for coherent signals.
    factor = np.sqrt(1 + max(0, corr) * np.sin(2 * t))
    left[:] = left * (np.cos(t) / factor)[:, None] + right * (np.sin(t) / factor)[:, None]
    out[first + width :] = x[len(x) - n + first + width :]
    return out


def _speech(x, n):
    """Stereo-linked waveform-similarity overlap-add. Anchor both ends to source samples."""
    import numpy as np
    from scipy.signal import correlate

    # 20 ms hop. Search within 11 ms of the nominal source time for matching phase.
    steps = max(2, round(n / 960))
    ticks = np.rint(np.linspace(0, n, steps + 1)).astype(int)
    y = x[:n].copy()
    guide = x.mean(axis=1).astype("d")
    if np.dot(guide, guide) < 1e-8 * np.sum(x * x):
        guide = x[:, 0].astype("d")
    power = np.concatenate(([0.0], np.cumsum(guide * guide)))
    previous = 0
    for i in range(1, steps):
        a, b = ticks[i : i + 2]
        w = b - a
        desired = round(a * (len(x) - n) / ticks[-2])
        low = max(a + previous, a + desired - 528)
        high = min(a + desired + 528, a + len(x) - n)
        if i == steps - 1:
            offset = len(x) - n
        else:
            ref = guide[a + previous : b + previous]
            den = power[low + w : high + w + 1] - power[low : high + 1]
            corr = correlate(guide[low : high + w], ref, mode="valid", method="fft")
            similarity = 2 * corr / (den + np.dot(ref, ref) + 1e-12)
            delta = np.arange(low, high + 1) - a - desired
            offset = low + int(np.argmax(similarity - 0.12 * (delta / 528) ** 2)) - a
        fade = np.sin(np.linspace(0, np.pi / 2, w))[:, None] ** 2
        y[a:b] = x[a + previous : b + previous] * (1 - fade) + x[a + offset : b + offset] * fade
        previous = offset
    return y


def _protect(x):
    """Reduce only new intersample peaks, with channel-linked control and unity edges."""
    import numpy as np
    from scipy import ndimage, signal

    peak = np.max(np.abs(signal.resample_poly(x, 4, 1, axis=0)).reshape(len(x), -1), axis=1)
    threshold = 10 ** (-1.45 / 20)
    if peak.max() > threshold:
        control = np.minimum(1, threshold / np.maximum(peak, 1e-9))
        control = ndimage.minimum_filter1d(control, 960)
        control = ndimage.uniform_filter1d(control, 480)
        k = min(240, len(x) // 4)
        fade = np.linspace(0, 1, k)
        for side in (control, control[::-1]):
            side[:k] = 1 + (side[:k] - 1) * fade
        x *= control[:, None]
    return x


def _edit(raw, frames, mode):
    import numpy as np

    if len(raw) == 6 * frames:
        return raw
    values = np.frombuffer(raw, dtype=np.uint8).reshape(-1, 3).astype(np.int32)
    values = values[:, 0] + (values[:, 1] << 8) + (values[:, 2] << 16)
    x = (((values ^ UNIT) - UNIT) / UNIT).reshape(-1, 2).astype("f")
    y = _protect((_pause if mode == "pause" else _speech)(x, frames))
    pcm = np.rint(y * UNIT).astype("<i4")
    _check(np.all((pcm >= -UNIT) & (pcm < UNIT)), "Edited PCM clipped")
    return pcm.view(np.uint8).reshape(-1, 4)[:, :3].tobytes()


def conform(source: Path, dest: Path, timing: dict) -> dict:
    """Return a verified mix report, atomically installing the destination only on success."""
    source, dest = Path(source), Path(dest)
    _check(
        source.resolve() != dest.resolve() and dest.suffix.lower() == ".wav",
        "Choose a separate WAV output",
    )
    dest.parent.mkdir(exist_ok=True, parents=True)
    with TemporaryDirectory(dir=dest.parent) as tmp:
        target = Path(tmp) / "output.wav"
        with _open_pcm(source, Path(tmp)) as reader:
            _check(reader.getparams()[:3] == (2, 3, RATE), "Expected 48 kHz stereo 24-bit PCM")
            spf = _layout(timing, reader.getnframes())
            samples = timing["frames"][-1] * spf
            with wave.open(str(target), "wb") as writer:
                writer.setparams((2, 3, RATE, samples, "NONE", "not compressed"))
                for segment in timing["segments"]:
                    start, end = segment["start"] * spf, segment["end"] * spf
                    writer.writeframesraw(reader.readframes(start - reader.tell()))
                    raw = reader.readframes(end - start)
                    _check(len(raw) == (end - start) * 6, "Truncated input")
                    writer.writeframesraw(_edit(raw, segment["frames"] * spf, segment["mode"]))
                writer.writeframesraw(reader.readframes(reader.getnframes() - reader.tell()))
                _check(writer.tell() == samples, "Output duration mismatch")
        report = subprocess.run(
            [
                "ffmpeg",
                "-nostdin",
                "-i",
                str(target),
                "-af",
                "ebur128=peak=true:framelog=quiet",
                "-f",
                "null",
                "-",
            ],
            capture_output=True,
            text=True,
            check=True,
        )
        loudness = parse_ebur128_summary(report.stderr)
        if loudness["true_peak_dbfs"] is None and re.search(r"Peak:\s*-inf\s*dBFS", report.stderr):
            loudness["true_peak_dbfs"] = -120.0
        _check(
            loudness["true_peak_dbfs"] is not None and loudness["true_peak_dbfs"] <= -1,
            "True peak exceeds ceiling",
        )
        with target.open("rb") as f:
            sha = hashlib.file_digest(f, "sha256").hexdigest()
        target.replace(dest)
    return dict(
        samples=samples,
        sha256=sha,
        rate=RATE,
        channels=2,
        bit_depth=24,
        fps=timing["fps"],
        loudness=loudness,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="48 kHz stereo 24-bit PCM WAV")
    parser.add_argument("timing", type=Path, help="JSON from dialogue_timing.py")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    try:
        report = conform(args.source, args.out, json.loads(args.timing.read_bytes()))
    except (
        ImportError,
        ValueError,
        KeyError,
        IndexError,
        TypeError,
        OSError,
        EOFError,
        wave.Error,
        subprocess.CalledProcessError,
    ) as exc:
        parser.error(str(exc))
    print(json.dumps(report))


if __name__ == "__main__":
    main()
