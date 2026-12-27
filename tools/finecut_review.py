"""Export a local A/B review with frame mapping and optional SRT-based dialogue loops."""

import argparse
import json
import os
import re
from bisect import bisect_left, bisect_right
from itertools import pairwise
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.parse import quote, urlsplit

if __package__:
    from .cinema_review import verify_movie
    from .shot_evidence import TIMING
else:
    from cinema_review import verify_movie
    from shot_evidence import TIMING

TEMPLATE = Path(__file__).resolve().parents[1] / "templates/review/finecut.html"
SHOT_TEXT = ("id", "title", "story", "acting", "cut", "sound", "rhythm", "decision")


def _text(value: object, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} 必须为非空文字")
    return value


def _report(report: dict) -> dict:
    """Expose only the review fields, never other project metadata."""
    if not isinstance(report, dict) or not isinstance(report.get("shots"), list) or not report["shots"]:
        raise ValueError("审片报告须包含非空 shots 数组")
    labels = {key: _text(report.get(key), key) for key in ("title", "before_label", "after_label")}
    fps, total = report.get("fps"), report.get("total_frames")
    if type(fps) is not int or type(total) is not int or fps <= 0 or total <= 0:
        raise ValueError("fps 和 total_frames 必须为正整数")
    shots, ids, cursor = [], set(), 0
    for row in report["shots"]:
        if not isinstance(row, dict) or not row:
            raise ValueError("镜头数据必须为非空对象")
        text = {key: _text(row.get(key), key) for key in SHOT_TEXT}
        name = text["id"]
        if name in ids:
            raise ValueError(f"镜号重复 {name}")
        ids.add(name)
        start, end, focus = (row.get(key) for key in ("start_frame", "end_frame", "focus_frame"))
        if type(start) is not int or type(end) is not int or not cursor == start < end <= total:
            raise ValueError(f"{name} 帧区间不连续或越界")
        if type(focus) is not int or not start <= focus < end:
            raise ValueError(f"{name} focus_frame 不在本镜头内")
        changes = row.get("changes")
        if not isinstance(changes, list) or any(not isinstance(c, str) or not c.strip() for c in changes):
            raise ValueError(f"{name} changes 必须为文字数组")
        shots.append(dict(text, start_frame=start, end_frame=end, focus_frame=focus, changes=changes))
        cursor = end
    if cursor != total:
        raise ValueError("镜头未覆盖全片")
    data = dict(labels, fps=fps, total_frames=total, shots=shots)
    reference = report.get("reference_frames", total)
    if type(reference) is not int or reference < 1:
        raise ValueError("reference_frames 必须为正整数")
    if reference == total and "frame_map" not in report:
        return data
    mapping = report.get("frame_map")
    if (
        not isinstance(mapping, list)
        or len(mapping) != reference + 1
        or mapping[0] != 0
        or mapping[-1] != total
        or any(type(n) is not int for n in mapping)
        or any(b - a not in (0, 1) for a, b in pairwise(mapping))
    ):
        raise ValueError("frame_map 须覆盖两版完整时间线，逐帧持平或递增一帧")
    cursor = 0
    for row, shot in zip(report["shots"], shots, strict=True):
        a = row.get("reference_start", cursor)
        b = row.get(
            "reference_end", reference if shot["end_frame"] == total else bisect_left(mapping, shot["end_frame"])
        )
        if type(a) is not int or type(b) is not int or not cursor == a < b <= reference:
            raise ValueError("原版镜头范围不连续")
        # The frame that advances the conform clock survives the trim.
        point = min(b - 1, max(a, bisect_right(mapping, shot["focus_frame"]) - 1))
        shot.update(reference_start=a, reference_end=b, reference_focus=point)
        cursor = b
    if cursor != reference:
        raise ValueError("镜头未覆盖原版全片")
    segments = []
    for segment in report.get("segments", []):
        a, b = segment["start"], segment["end"]
        if type(a) is not int or type(b) is not int or not 0 <= a < b <= reference:
            raise ValueError("变速区间越界")
        segments.append(
            {"start": a, "end": b, "frames": mapping[b] - mapping[a], "mode": _text(segment["mode"], "mode")}
        )
    return dict(data, reference_frames=reference, frame_map=mapping, segments=segments)


def _media_url(movie: Path, folder: Path) -> str:
    source = movie.resolve(strict=True)
    if not source.is_file() or source.suffix.lower() != ".mp4":
        raise ValueError("请提供本机 MP4 审片副本")
    if source.parent != folder and source.parent.parent != folder.parent:
        raise ValueError("影片应位于审片页所在目录或相邻版本目录")
    return quote(Path(os.path.relpath(source, folder)).as_posix(), safe="/")


def _cue_times(movie: Path, fps: int, total: int) -> list[tuple[int, int]]:
    """Read one local dialogue track. Only millisecond ranges travel with the review."""
    preferred = [movie.with_suffix(ext) for ext in (".zh.srt", ".srt", ".en.srt", ".bilingual.srt")]
    language = re.compile(re.escape(movie.stem) + r"\.[A-Za-z]{2,3}(?:[-_][A-Za-z0-9]{2,8})*\.srt$")
    others = sorted(p for p in movie.parent.iterdir() if language.fullmatch(p.name))
    sidecar = next((p for p in preferred + others if not p.is_symlink() and p.is_file()), None)
    if sidecar is None:
        return []

    def milliseconds(fields):
        hours, minutes, seconds, ms = map(int, fields)
        return (hours * 3600 + minutes * 60 + seconds) * 1000 + ms

    cues = []
    content = sidecar.read_text(encoding="utf-8-sig").strip()
    for block in re.split(r"\n[ \t]*\n+", content) if content else []:
        lines = block.strip().splitlines()
        if lines and lines[0].strip().isdigit():
            lines.pop(0)
        match = TIMING.fullmatch(lines[0].strip()) if len(lines) > 1 else None
        if not match:
            raise ValueError(f"{sidecar.name} 字幕格式有误")
        start = milliseconds(match.groups()[:4])
        end = milliseconds(match.groups()[4:])
        if not start < end <= round(total * 1000 / fps) or (cues and start < cues[-1][0]):
            raise ValueError(f"{sidecar.name} 字幕时间倒序或越界")
        cues.append((start, end))
    return cues


def page(report: dict, before_url: str, after_url: str, *, movies: tuple[Path, Path] | None = None) -> str:
    """Render a standalone page without disclosing unrelated fields or subtitle text."""
    data = _report(report)
    for name, url in (("before", before_url), ("after", after_url)):
        parts = urlsplit(_text(url, name))
        if parts.scheme or parts.netloc or not parts.path or url.lstrip().startswith("//") or "\\" in url:
            raise ValueError(f"{name} 只允许本机相对路径或站内地址")
        data[name] = url
    if movies is not None:
        lengths = (data.get("reference_frames", data["total_frames"]), data["total_frames"])
        data["cues"] = [_cue_times(movie, data["fps"], n) for movie, n in zip(movies, lengths, strict=True)]
    # The JSON script is inert, but a literal closing tag would still end it.
    payload = json.dumps(data, ensure_ascii=False, separators=(",", ":")).replace("<", r"\u003c")
    return TEMPLATE.read_text(encoding="utf-8").replace("@@META@@", payload)


def build(before: Path, after: Path, report: dict, out: Path) -> Path:
    """Write a portable local review. Frame intervals are zero-based and half-open."""
    if out.suffix.lower() != ".html":
        raise ValueError("输出须为 .html")
    if out.is_symlink() or any(out.exists() and out.samefile(path) for path in (before, after, TEMPLATE)):
        raise ValueError("不能覆盖输入文件或链接")
    folder = out.parent.resolve()
    html = page(
        report, _media_url(before, folder), _media_url(after, folder), movies=(before.resolve(), after.resolve())
    )
    verify_movie(before, report["fps"], report.get("reference_frames", report["total_frames"]))
    verify_movie(after, report["fps"], report["total_frames"])
    folder.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=folder, suffix=".html", delete=False) as tmp:
        temp = Path(tmp.name)
    try:
        temp.write_text(html, encoding="utf-8")
        temp.replace(out)
    finally:
        temp.unlink(missing_ok=True)
    return out


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("before", type=Path)
    parser.add_argument("after", type=Path)
    parser.add_argument("report", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    try:
        if args.out.resolve() == args.report.resolve() or args.out.exists() and args.out.samefile(args.report):
            raise ValueError("不能覆盖审片报告")
        build(args.before, args.after, json.loads(args.report.read_bytes()), args.out)
    except (OSError, ValueError, KeyError, TypeError, ZeroDivisionError) as exc:
        parser.error(str(exc))
    print(json.dumps({"out": str(args.out)}, ensure_ascii=False))


if __name__ == "__main__":
    main()
