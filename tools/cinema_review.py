"""把 H.264 MP4、逐帧分镜和可选批注打包为单文件离线审片页。"""

import argparse
import base64
import json
import subprocess
from fractions import Fraction
from hashlib import sha256
from pathlib import Path

TEMPLATE = Path(__file__).resolve().parents[1] / "templates/review/director.html"


def timeline(board):
    """Only expose the cut list, never the prompts, cast paths or other production data."""
    fps, total = board["fps"], board["total_frames"]
    if not all(type(n) is int and n > 0 for n in (fps, total)):
        raise ValueError("fps 和 total_frames 必须是正整数")
    shots = []
    ids = set()
    cursor = 0
    for shot in board["shots"]:
        name, edit = shot["id"], shot["edit"]
        start, end = edit["start_frame"], edit["end_frame"]
        if not isinstance(name, str) or not name.strip() or name in ids:
            raise ValueError(f"镜号无效或重复 {name}")
        if type(start) is not int or type(end) is not int or not cursor == start < end <= total:
            raise ValueError(f"{name} 镜头帧区间不连续或越界")
        ids.add(name)
        shots.append({"id": name, "title": shot["title"], "start": start, "end": end})
        cursor = end
    if cursor != total:
        raise ValueError("分镜未覆盖全片")
    return {"title": board.get("title", ""), "fps": fps, "total": total, "shots": shots}


def verify_movie(path, fps, total):
    # Packet presentation order differs from decode order for B frames.
    probe = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-select_streams",
            "v:0",
            "-show_entries",
            "stream=codec_name,time_base,avg_frame_rate:packet=pts",
            "-of",
            "json",
            str(path.resolve()),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if probe.returncode:
        raise ValueError(probe.stderr.strip() or "ffprobe 无法读取影片")
    info = json.loads(probe.stdout)
    if not info.get("streams") or info["streams"][0]["codec_name"] != "h264":
        raise ValueError("请提供 H.264 MP4 审片副本")
    stream = info["streams"][0]
    pts = sorted(packet["pts"] for packet in info["packets"])
    if len(pts) != total or Fraction(stream["avg_frame_rate"]) != fps:
        raise ValueError("影片帧数或帧率与分镜不符")
    tick = Fraction(stream["time_base"]) * fps
    if any(abs(t * tick - n) >= Fraction(1, 2) for n, t in enumerate(pts)):
        raise ValueError("影片须从零开始，且每个帧区间只含一帧")


def checked_notes(data, lock, total):
    if not isinstance(data, dict) or any(data.get(k) != v for k, v in lock.items()):
        raise ValueError("批注与影片或分镜版本不符")
    if not isinstance(data["notes"], list):
        raise TypeError("notes 必须为数组")
    notes = []
    for item in data["notes"]:
        frame, text = item["frame"], item["text"]
        if (
            type(frame) is not int
            or not 0 <= frame < total
            or not isinstance(text, str)
            or not text.strip()
        ):
            raise ValueError("批注帧号越界或正文为空")
        note = {"frame": frame, "text": text.strip()}
        if "rect" in item:
            rect = item["rect"]
            if not (
                isinstance(rect, list)
                and len(rect) == 4
                and all(type(x) in (float, int) and 0 <= x <= 1 for x in rect)
                and all(
                    0 < size and pos + size <= 1 + 1e-9 for pos, size in zip(rect[:2], rect[2:])
                )
            ):
                raise ValueError("rect 应为画面内的 [左, 上, 宽, 高] 归一化坐标")
            note["rect"] = rect
        notes.append(note)
    return notes


def build(movie, board, out, notes=None):
    if out.suffix.lower() != ".html" or movie.suffix.lower() != ".mp4":
        raise ValueError("输入影片须为 .mp4，输出须为 .html")
    for path in (movie, board, notes, TEMPLATE):
        if path and (out.resolve() == path.resolve() or out.exists() and out.samefile(path)):
            raise ValueError("不能覆盖输入文件")
    raw = board.read_bytes()
    meta = timeline(json.loads(raw))
    verify_movie(movie, meta["fps"], meta["total"])
    video = movie.read_bytes()
    lock = {"movie_sha256": sha256(video).hexdigest(), "board_sha256": sha256(raw).hexdigest()}
    initial = checked_notes(json.loads(notes.read_bytes()), lock, meta["total"]) if notes else []
    payload = json.dumps(dict(meta, lock=lock, notes=initial, movie=movie.name)).replace(
        "<", r"\u003c"
    )
    before, after = TEMPLATE.read_bytes().split(b"@@VIDEO@@")
    out.parent.mkdir(exist_ok=True, parents=True)
    with out.open("wb") as html:
        html.write(before.replace(b"@@META@@", payload.encode()))
        html.write(base64.b64encode(video))
        html.write(after)
    return lock


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("movie", type=Path)
    parser.add_argument("board", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--notes", type=Path, help="同一影片和分镜导出的批注 JSON")
    args = parser.parse_args()
    try:
        lock = build(args.movie, args.board, args.out, args.notes)
    except (OSError, KeyError, ValueError, TypeError, ZeroDivisionError) as exc:
        parser.error(str(exc))
    print(json.dumps({"out": str(args.out), **lock}, ensure_ascii=False))


if __name__ == "__main__":
    main()
