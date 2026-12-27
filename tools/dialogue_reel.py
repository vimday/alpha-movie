# /// script
# requires-python = ">=3.11"
# dependencies = ["pillow>=10.1"]
# ///
"""Export local A/B dialogue pairs from an approved finecut report and its two MP4s.

Ranges are half-open frame intervals on A. Each plays A then B at native speed.
Rendering needs ffmpeg, ffprobe and Pillow or ImageMagick. No split screen or end card.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import subprocess
from itertools import pairwise
from pathlib import Path
from tempfile import TemporaryDirectory

if __package__:
    from .cinema_review import verify_movie
    from .dialogue_timing import frame_map
else:
    from cinema_review import verify_movie
    from dialogue_timing import frame_map

FF = ["ffmpeg", "-nostdin", "-v", "error", "-xerror", "-threads", "2"]
RATE = 48000


def _sha(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _movies(report: Path, data: dict) -> list[Path]:
    # Published reports sit beside B, with both media paths relative to the production.
    rel = Path(data["after"])
    if rel.is_absolute() or ".." in rel.parts or not rel.name:
        raise ValueError("after 必须是片内相对路径")
    root = report.parent
    if rel.parent.parts and root.parts[-len(rel.parent.parts) :] == rel.parent.parts:
        root = root.parents[len(rel.parent.parts) - 1]
    movies = []
    for key in ("reference", "after"):
        rel = Path(data[key])
        path = root / rel
        if rel.is_absolute() or ".." in rel.parts or path.resolve() != path or path.suffix.lower() != ".mp4":
            raise ValueError(f"{key} 必须是片内 MP4 相对路径")
        if not path.is_file() or _sha(path) != data[key + "_sha256"]:
            raise ValueError(f"{key} 影片缺失或 SHA-256 与审片记录不符")
        movies.append(path)
    return movies


def _cues(movie: Path, fps: int) -> list[tuple[int, int]]:
    def frame(stamp: str) -> int:
        h, m, s, ms = map(int, re.split("[:,.]", stamp))
        return round(((h * 3600 + m * 60 + s) * 1000 + ms) * fps / 1000)

    for suffix in (".bilingual.srt", ".zh.srt", ".srt", ".en.srt"):
        path = movie.with_suffix(suffix)
        if not path.is_file() or path.is_symlink():
            continue
        times = [line.split() for line in path.read_text(encoding="utf-8-sig").splitlines() if "-->" in line]
        if not times or any(len(t) < 3 or t[1] != "-->" for t in times):
            raise ValueError(f"字幕时间码无效 {path.name}")
        return [(frame(t[0]), frame(t[2])) for t in times]
    return []


def plan(data: dict, ranges: str) -> list[dict]:
    fps, total = data["fps"], data["total_frames"]
    base = data.get("reference_frames", total)
    if not all(type(n) is int and n > 0 for n in (fps, total, base)) or RATE % fps:
        raise ValueError("片长或帧率无效")
    mapping = data.get("frame_map")
    if mapping is None and base == total:
        mapping = list(range(total + 1))
    if (
        not isinstance(mapping, list)
        or len(mapping) != base + 1
        or mapping[0] != 0
        or mapping[-1] != total
        or any(type(n) is not int for n in mapping)
        or any(b - a not in (0, 1) for a, b in pairwise(mapping))
        or data.get("segments")
        and frame_map(base, data["segments"]) != mapping
    ):
        raise ValueError("frame_map 与片长或节奏记录不符")
    runs = []
    for index, value in enumerate(ranges.split(","), 1):
        match = re.fullmatch(r"\s*(\d+)\s*-\s*(\d+)\s*", value)
        if not match:
            raise ValueError("请按旧版起止帧填写 --ranges，如 24-72,120-192")
        a, b = map(int, match.groups())
        if not 0 <= a < b <= base or mapping[a] >= mapping[b]:
            raise ValueError(f"区间 {value} 越界或映射为空")
        for seg in data.get("segments", []):
            if seg["mode"] == "speech" and any(seg["start"] < n < seg["end"] for n in (a, b)):
                raise ValueError(f"{value} 会截断台词，请避开旧版 {seg['start']}-{seg['end']} 内部")
        for side, key, start, end in [("A", "before_label", a, b), ("B", "after_label", mapping[a], mapping[b])]:
            label = data[key]
            if not isinstance(label, str) or not label.strip() or not label.isprintable():
                raise ValueError("需要可显示的版本名")
            runs.append(dict(pair=index, side=side, label=label, start=start, end=end, frames=end - start))
    return runs


def _header(dest: Path, run: dict, pairs: int, fps: int) -> None:
    tone = "#a6cdff" if run["side"] == "A" else "#ffca82"
    label = run["label"]
    if len(label) > 14:
        label = label[:13] + "…"
    fields = [
        (40, 32, tone, f"{run['side']}  /  {label}"),
        (474, 29, "#f5f1e9", f"{run['pair']:02d} / {pairs:02d}      {run['frames'] / fps:.2f} s"),
        (1070, 24, "#b8bec7", "A/B REVIEW"),
    ]
    fonts = [
        "/System/Library/Fonts/STHeiti Medium.ttc"
        if not label.isascii()
        else "/System/Library/Fonts/HelveticaNeue.ttc",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "C:/Windows/Fonts/arial.ttf",
    ]
    font = next((f for f in fonts if Path(f).is_file()), None)
    try:
        from PIL import Image, ImageDraw, ImageFont
    except ImportError:
        if not shutil.which("magick") or font is None:
            raise RuntimeError("制作版本标记需 Pillow 或 ImageMagick 和系统字体") from None
        cmd = ["magick", "-size", "1280x64", "xc:black", "-gravity", "West", "-font", font]
        for x, size, color, text in fields:
            cmd.extend(["-pointsize", str(size), "-fill", color, "-annotate", f"+{x}+0", text.replace("%", "%%")])
        subprocess.run([*cmd, str(dest)], check=True)
        return
    image = Image.new("RGB", (1280, 64))
    draw = ImageDraw.Draw(image)
    for x, size, color, text in fields:
        face = ImageFont.truetype(font, size) if font else ImageFont.load_default(size=size)
        draw.text((x, 32), text, fill=color, font=face, anchor="lm")
    image.save(dest)


def _scale(movie: Path, offset: int, first: int, last: int) -> str:
    """Use the existing black matte only when it is clear throughout the selected cut."""
    scale = "scale=1280:720:force_original_aspect_ratio=decrease:force_divisible_by=2,pad=1280:720:(ow-iw)/2:(oh-ih)/2"
    crop = f"trim=start_frame={first}:end_frame={last},{scale},crop=1280:64:0:0"
    probe = subprocess.run(
        [
            *FF,
            "-ss",
            str(offset),
            "-i",
            str(movie),
            "-an",
            "-vf",
            crop + ",signalstats,metadata=print:key=lavfi.signalstats.YMAX:file=-",
            "-f",
            "null",
            "-",
        ],
        stdout=subprocess.PIPE,
        text=True,
        check=True,
    )
    peaks = re.findall(r"YMAX=(\d+)", probe.stdout)
    if len(peaks) == last - first and max(map(int, peaks)) <= 28:
        return scale
    return (
        "scale=1280:656:force_original_aspect_ratio=decrease:force_divisible_by=2,pad=1280:720:(ow-iw)/2:64+(656-ih)/2"
    )


def _render(movies: list[Path], runs: list[dict], fps: int, target: Path) -> None:
    inputs, filters = [], []
    spf = RATE // fps
    for i, run in enumerate(runs):
        movie = movies[i % 2]
        header = target.parent / f"{i}.png"
        _header(header, run, len(runs) // 2, fps)
        # Seek to an earlier whole second, then trim by actual decoded frames and PCM samples.
        offset = max(0, run["start"] // fps - 1)
        a, b = run["start"] - offset * fps, run["end"] - offset * fps
        scale = _scale(movie, offset, a, b)
        inputs.extend(["-ss", str(offset), "-threads", "2", "-i", str(movie), "-i", str(header)])
        filters.extend(
            [
                f"[{2 * i}:v:0]trim=start_frame={a}:end_frame={b},setpts=PTS-STARTPTS,{scale},setsar=1[base{i}]",
                f"[base{i}][{2 * i + 1}:v]overlay=0:0:eof_action=repeat[v{i}]",
                f"[{2 * i}:a:0]aresample={RATE},atrim=start_sample={a * spf}:end_sample={b * spf},"
                f"aformat=channel_layouts=stereo,asetpts=N/SR/TB[a{i}]",
            ]
        )
    count = len(runs)
    # Separate concatenation avoids adding silence to make up per-cut timestamp rounding.
    filters.append("".join(f"[v{i}]" for i in range(count)) + f"concat=n={count}:v=1:a=0,setpts=N/{fps}/TB[v]")
    filters.append("".join(f"[a{i}]" for i in range(count)) + f"concat=n={count}:v=0:a=1,asetpts=N/SR/TB[a]")
    subprocess.run(
        [
            *FF,
            *inputs,
            "-filter_complex_threads",
            "2",
            "-filter_complex",
            ";".join(filters),
            "-map",
            "[v]",
            "-map",
            "[a]",
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-crf",
            "17",
            "-pix_fmt",
            "yuv420p",
            "-r",
            str(fps),
            "-colorspace",
            "bt709",
            "-color_primaries",
            "bt709",
            "-c:a",
            "aac",
            "-b:a",
            "224k",
            "-movie_timescale",
            str(RATE),
            "-movflags",
            "+faststart",
            str(target),
        ],
        check=True,
    )


def export(report: Path, ranges: str, out: Path) -> dict:
    report = report.resolve(strict=True)
    data = json.loads(report.read_bytes())
    runs = plan(data, ranges)
    movies = _movies(report, data)
    if (
        out.suffix.lower() != ".mp4"
        or out.is_symlink()
        or any(out.exists() and out.samefile(p) for p in [report, *movies])
    ):
        raise ValueError("需要独立的 MP4 输出路径，不能覆盖输入")
    fps = data["fps"]
    for i, movie in enumerate(movies):
        total = data["total_frames"] if i else data.get("reference_frames", data["total_frames"])
        verify_movie(movie, fps, total)
        cues = _cues(movie, fps)
        for run in runs[i::2]:
            for start, end in cues:
                if any(start < boundary < end for boundary in (run["start"], run["end"])):
                    raise ValueError(f"第 {run['pair']} 段会截断 {run['label']} 第 {start}-{end} 帧的对白字幕")
    frames = sum(run["frames"] for run in runs)
    out.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=out.parent) as tmp:
        target = Path(tmp) / "reel.mp4"
        _render(movies, runs, fps, target)
        verify_movie(target, fps, frames)
        probe = subprocess.check_output(
            [
                "ffprobe",
                "-v",
                "error",
                "-select_streams",
                "a:0",
                "-show_entries",
                "stream=duration_ts,time_base,start_pts",
                "-of",
                "json",
                str(target),
            ]
        )
        stream = json.loads(probe)["streams"][0]
        if (
            stream["time_base"] != "1/48000"
            or stream["start_pts"] != 0
            or stream["duration_ts"] != frames * RATE // fps
        ):
            raise ValueError("复听片音频长度与剪辑表不符")
        digest = _sha(target)
        target.replace(out)
    return dict(out=str(out), sha256=digest, fps=fps, frames=frames, duration_s=round(frames / fps, 3), cuts=runs)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path)
    parser.add_argument("--ranges", required=True, help="旧版帧号，从 0 开始，含起点不含终点")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    try:
        result = export(args.report, args.ranges, args.out)
    except (OSError, ValueError, TypeError, KeyError, IndexError, RuntimeError, subprocess.CalledProcessError) as exc:
        parser.error(str(exc))
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
