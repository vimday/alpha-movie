"""Measure shot-local changes and audio peaks on a CFR movie. No acting or speech inference."""

from __future__ import annotations

import argparse
import json
import math
import re
import statistics
import subprocess
import sys
from array import array
from fractions import Fraction
from pathlib import Path

FF = ["ffmpeg", "-nostdin", "-v", "error", "-xerror"]
RATE = 48000
W, H = 288, 162
STAMP = r"(\d+):([0-5]\d):([0-5]\d)[,.](\d{3})"
TIMING = re.compile(rf"{STAMP}\s*-->\s*{STAMP}(?:\s+.*)?")


def _layout(movie, board):
    fps = Fraction(str(board["fps"]))
    total = board["total_frames"]
    if not 0 < fps <= RATE or type(total) is not int or total <= 0:
        raise ValueError("Invalid fps or total_frames")
    rows = []
    ids = set()
    cursor = 0
    for shot in board["shots"]:
        sid, edit = shot["id"], shot["edit"]
        start, end = edit["start_frame"], edit["end_frame"]
        if not isinstance(sid, str) or not sid.strip() or sid in ids:
            raise ValueError(f"Invalid or duplicate shot id {sid}")
        if type(start) is not int or type(end) is not int or not cursor == start < end <= total:
            raise ValueError(f"{sid} has a gap, overlap or invalid frame range")
        if edit.get("frames", end - start) != end - start:
            raise ValueError(f"{sid} frame count mismatch")
        samples = [start + round((end - start - 1) * i / 4) for i in range(5)]
        rows.append(
            dict(
                id=sid, start_frame=start, end_frame=end, frames=end - start, sample_frames=samples
            )
        )
        cursor = end
        ids.add(sid)
    if cursor != total:
        raise ValueError("Board must cover the movie")
    streams = json.loads(
        subprocess.check_output(
            [
                "ffprobe",
                "-v",
                "error",
                "-show_entries",
                "stream=codec_type,avg_frame_rate,r_frame_rate,nb_frames,start_time,channels",
                "-of",
                "json",
                str(movie.resolve()),
            ]
        )
    )["streams"]
    video = next((s for s in streams if s["codec_type"] == "video"), None)
    if not video or any(
        abs(Fraction(video[key]) - fps) > 0.0001 for key in ("r_frame_rate", "avg_frame_rate")
    ):
        raise ValueError("Expected CFR video matching board fps")
    if int(video.get("nb_frames", total)) != total:
        raise ValueError("Movie frame count differs from board")
    audio = next((s for s in streams if s["codec_type"] == "audio"), None)
    channels = int(audio["channels"]) if audio else 0
    if audio and channels < 1:
        raise ValueError("Invalid channel count for first audio track")
    return rows, fps, float(video.get("start_time", 0)) if audio else None, channels


def _mask(srt, fps, total):
    """Exclude every video frame overlapping a cue, allowing SRT millisecond rounding."""

    def pos(fields):
        h, m, s, ms = map(int, fields)
        t = ((h * 3600 + m * 60 + s) * 1000 + ms) * fps / 1000
        return round(t) if abs(t - round(t)) <= fps / 2000 else t

    mask = bytearray(total)
    for block in re.split(r"\n[ \t]*\n+", srt.read_text(encoding="utf-8-sig").strip()):
        lines = block.strip().splitlines()
        if lines and lines[0].strip().isdigit():
            lines.pop(0)
        match = TIMING.fullmatch(lines[0].strip()) if len(lines) > 1 else None
        if not match:
            raise ValueError(f"Invalid dialogue cue in {srt}")
        start, end = pos(match.groups()[:4]), pos(match.groups()[4:])
        if not 0 <= start < end <= total:
            raise ValueError(f"Dialogue cue outside movie in {srt}")
        a, b = math.floor(start), math.ceil(end)
        mask[a:b] = b"\x01" * (b - a)
    return mask


def _motion(movie, rows):
    # Compare consecutive decoded frames only within the same cut. MAD uses 8-bit luma.
    cmd = [
        *FF,
        "-i",
        str(movie.resolve()),
        "-map",
        "0:v:0",
        "-vf",
        "scale=96:54:flags=area,format=gray",
        "-fps_mode",
        "passthrough",
        "-f",
        "rawvideo",
        "-",
    ]
    with subprocess.Popen(cmd, stdout=subprocess.PIPE) as proc:
        if proc.stdout is None:
            raise RuntimeError("FFmpeg video probe did not expose stdout pipe")
        try:
            for row in rows:
                changes = []
                previous = None
                for frame in range(row["start_frame"], row["end_frame"]):
                    raw = proc.stdout.read(96 * 54)
                    if len(raw) != 96 * 54:
                        raise ValueError(f"Missing video frame {frame}")
                    if previous is not None:
                        diff = sum(abs(x - y) for x, y in zip(raw, previous, strict=True)) / len(
                            raw
                        )
                        changes.append((diff, frame))
                    previous = raw
                peak, at = max(changes, key=lambda v: v[0], default=(0, None))
                med = statistics.median(v for v, _ in changes) if changes else 0
                threshold = max(8, 4 * med)
                row.update(
                    motion_peak_frame=at if peak else None,
                    motion_peak_mad=round(peak, 3),
                    motion_median_mad=round(med, 3),
                    jump_frames=[f for v, f in changes if v >= threshold],
                )
            if proc.stdout.read(1):
                raise ValueError("Video longer than board")
        finally:
            proc.stdout.close()
        if proc.wait():
            raise ValueError("Video decode failed")


def _audio_frames(movie, fps, total, start, channels):
    # Retain interleaved channels. FFmpeg's float mono fold can boost centre material
    # by 3 dB or cancel opposite-polarity signals. Sample offsets count time, not channels.
    cmd = [
        *FF,
        "-copyts",
        "-i",
        str(movie.resolve()),
        "-map",
        "0:a:0",
        "-af",
        f"asetpts=PTS-({start})/TB,aresample={RATE}:first_pts=0",
        "-ac",
        str(channels),
        "-f",
        "f32le",
        "-",
    ]
    frames = []
    with subprocess.Popen(cmd, stdout=subprocess.PIPE) as proc:
        if proc.stdout is None:
            raise RuntimeError("FFmpeg audio probe did not expose stdout pipe")
        for frame in range(total):
            lo, hi = round(frame * RATE / fps), round((frame + 1) * RATE / fps)
            samples = array("f", proc.stdout.read(4 * channels * (hi - lo)))
            if sys.byteorder != "little":
                samples.byteswap()
            if not samples:
                break
            if len(samples) % channels:
                raise ValueError("Incomplete PCM sample frame")
            peak = max(samples, key=abs)
            offset, channel = divmod(samples.index(peak), channels)
            # Counting every channel in both the numerator and denominator averages power.
            frames.append(
                (
                    frame,
                    len(samples),
                    math.fsum(x * x for x in samples),
                    abs(peak),
                    lo + offset,
                    channel + 1,
                )
            )
        # AAC padding and other audio tails are outside the video timeline.
        while proc.stdout.read(65536):
            pass
        if proc.wait():
            raise ValueError("Audio decode failed")
    return frames


def _db(value):
    return round(20 * math.log10(value), 2) if value else None


def _level(stats):
    if not stats:
        return None
    peaks = []
    for frame, _, _, peak, sample, channel in sorted(stats, key=lambda x: -x[3]):
        if peak and all(abs(sample - p["sample"]) >= RATE // 4 for p in peaks):
            peaks.append(
                dict(
                    frame=frame,
                    sample=sample,
                    s=round(sample / RATE, 6),
                    channel=channel,
                    dbfs=_db(peak),
                )
            )
            if len(peaks) == 3:
                break
    best = peaks[0] if peaks else {}
    rms = math.sqrt(sum(v[2] for v in stats) / sum(v[1] for v in stats))
    return dict(
        frames=len(stats),
        rms_dbfs=_db(rms),
        peak_dbfs=best.get("dbfs"),
        peak_frame=best.get("frame"),
        peak_s=best.get("s"),
        peaks=peaks,
    )


def analyze(movie: Path, board: dict, *, dialogue: Path | None = None) -> dict:
    """Report zero-based absolute frame measurements. End frames are exclusive."""
    rows, fps, start, channels = _layout(movie, board)
    total = board["total_frames"]
    if dialogue is None:
        paths = (movie.with_suffix(s) for s in (".zh.srt", ".srt", ".en.srt", ".bilingual.srt"))
        dialogue = next((p for p in paths if p.is_file()), None)
    mask = _mask(dialogue, fps, total) if dialogue else None
    _motion(movie, rows)
    audio = _audio_frames(movie, fps, total, start, channels) if channels else []
    for row in rows:
        frames = audio[row["start_frame"] : row["end_frame"]]
        row["audio"] = _level(frames)
        row["outside_dialogue"] = (
            _level([f for f in frames if not mask[f[0]]]) if mask is not None else None
        )
    return {
        "movie": movie.name,
        "fps": board["fps"],
        "total_frames": total,
        "shots": rows,
        "dialogue": dialogue.name if dialogue else None,
        "audio_frames": len(audio),
        "audio_channels": channels,
        "method": {
            "frames": "Zero-based [start_frame, end_frame). Motion is assigned to the later frame.",
            "motion": "96x54 mean absolute luma difference (0-255). Jump candidates >= max(8, 4x shot median). "
            "Cuts, flashes, captions and camera movement can all change luma. Review manually.",
            "audio": "48 kHz sample peaks in dBFS, maximum absolute value across channels (1-based). "
            "RMS in dBFS uses mean power over all samples and channels. No downmix or true-peak interpolation. "
            "Sample positions count 48 kHz sample frames from zero. Up to three peaks >=250ms apart. "
            "Null dBFS means digital silence. No samples means null measurement.",
            "outside_dialogue": "Excludes SRT-covered frames only. Null without a cue list or remaining audio. "
            "No speech detection or performance scoring.",
        },
    }


def selection_expression(numbers):
    # FFmpeg limits the nesting of long, left-associative sums.
    if len(numbers) == 1:
        return f"eq(n\\,{numbers[0]})"
    mid = len(numbers) // 2
    return f"({selection_expression(numbers[:mid])}+{selection_expression(numbers[mid:])})"


def sheet(movie: Path, board: dict, out: Path) -> Path:
    """One row per shot, from first through last frame. Pillow adds optional labels."""
    if out.suffix.lower() not in {".jpg", ".jpeg", ".png"} or out.resolve() == movie.resolve():
        raise ValueError("Choose a separate JPG or PNG contact sheet")
    rows, _, _, _ = _layout(movie, board)
    indices = sorted({f for r in rows for f in r["sample_frames"]})
    vf = f"select={selection_expression(indices)},scale={W}:{H}:force_original_aspect_ratio=decrease,pad={W}:{H}:(ow-iw)/2:(oh-ih)/2"
    raw = subprocess.check_output(
        [
            *FF,
            "-i",
            str(movie.resolve()),
            "-map",
            "0:v:0",
            "-vf",
            vf,
            "-fps_mode",
            "passthrough",
            "-pix_fmt",
            "rgb24",
            "-f",
            "rawvideo",
            "-",
        ]
    )
    stride = W * H * 3
    if len(raw) != len(indices) * stride:
        raise ValueError("Cannot extract all contact-sheet frames")
    clips = {
        frame: memoryview(raw)[i * stride : (i + 1) * stride] for i, frame in enumerate(indices)
    }
    out.parent.mkdir(parents=True, exist_ok=True)
    try:
        from PIL import Image, ImageDraw, ImageFont
    except ImportError:
        # Duplicate samples for shots shorter than five frames to keep subsequent rows aligned.
        cells = b"".join(clips[f] for row in rows for f in row["sample_frames"])
        subprocess.run(
            [
                *FF,
                "-f",
                "rawvideo",
                "-pix_fmt",
                "rgb24",
                "-s",
                f"{W}x{H}",
                "-i",
                "-",
                "-vf",
                f"tile=5x{len(rows)}:padding=3:margin=3",
                "-frames:v",
                "1",
                "-q:v",
                "2",
                "-y",
                str(out.resolve()),
            ],
            check=True,
            input=cells,
        )
    else:
        canvas = Image.new("RGB", (5 * (W + 4) + 4, len(rows) * (H + 26) + 4), "#15191d")
        draw = ImageDraw.Draw(canvas)
        try:
            font = ImageFont.load_default(size=14)
        except TypeError:  # Pillow before 10.1
            font = ImageFont.load_default()
        for i, row in enumerate(rows):
            for j, frame in enumerate(row["sample_frames"]):
                x, y = 4 + j * (W + 4), 4 + i * (H + 26)
                canvas.paste(Image.frombytes("RGB", (W, H), clips[frame].tobytes()), (x, y))
                draw.text(
                    (x + 3, y + H + 3), f"{row['id']}   /   f{frame}", font=font, fill="#cbd7df"
                )
        canvas.save(out, quality=92)
    return out


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("movie", type=Path)
    parser.add_argument("board", type=Path)
    parser.add_argument(
        "--dialogue", type=Path, help="Dialogue SRT, otherwise use a matching sidecar"
    )
    parser.add_argument("--out", type=Path, help="JSON measurements, otherwise stdout")
    parser.add_argument("--sheet", type=Path, help="Optional JPG or PNG contact sheet")
    args = parser.parse_args()
    try:
        paths = [
            p.resolve() for p in (args.movie, args.board, args.dialogue, args.sheet, args.out) if p
        ]
        if len(set(paths)) != len(paths) or args.out and args.out.suffix.lower() != ".json":
            raise ValueError("Use distinct paths and a .json report")
        board = json.loads(args.board.read_bytes())
        data = analyze(args.movie, board, dialogue=args.dialogue)
        if args.sheet:
            sheet(args.movie, board, args.sheet)
        report = json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False)
        if args.out:
            args.out.parent.mkdir(exist_ok=True, parents=True)
            args.out.write_text(report + "\n", encoding="utf-8")
        else:
            print(report)
    except (
        OSError,
        KeyError,
        TypeError,
        ValueError,
        ZeroDivisionError,
        subprocess.CalledProcessError,
    ) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
