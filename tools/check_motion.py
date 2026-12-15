"""只读局部帧差检查。按解码顺序取 [start,end)，只提示节奏，不能判定表演或原生帧率。"""

import argparse
import itertools
import json
import math
import re
import subprocess
from collections import Counter
from hashlib import sha256
from pathlib import Path


def review_area(path, board_path, notes_path, frame):
    """Resolve a single director mark to its shot. Never analyze through a cut."""
    if __package__:
        from .cinema_review import checked_notes, timeline
    else:
        from cinema_review import checked_notes, timeline

    raw = Path(board_path).read_bytes()
    board = timeline(json.loads(raw))
    digest = sha256()
    with path.open("rb") as video:
        for chunk in iter(lambda: video.read(1024 * 1024), b""):
            digest.update(chunk)
    lock = {"movie_sha256": digest.hexdigest(), "board_sha256": sha256(raw).hexdigest()}
    notes = checked_notes(json.loads(Path(notes_path).read_bytes()), lock, board["total"])
    marks = [n for n in notes if n["frame"] == int(frame) and n.get("rect")]
    if len(marks) != 1:
        raise ValueError("指定帧须有唯一的矩形批注。多个框请分别使用 --roi")
    shot = next(s for s in board["shots"] if s["start"] <= int(frame) < s["end"])
    return shot, marks[0]["rect"]


def decode(path, start, end, roi):
    info = subprocess.check_output(
        [
            "ffprobe",
            "-v",
            "error",
            "-select_streams",
            "v:0",
            "-show_entries",
            "stream=width,height,avg_frame_rate,r_frame_rate",
            "-of",
            "json",
            str(path),
        ],
        text=True,
    )
    streams = json.loads(info)["streams"]
    if not streams:
        raise ValueError("文件没有视频流")
    video = streams[0]
    width, height = video["width"], video["height"]
    if isinstance(roi, list):
        # The review page includes letterbox bars. Round outwards to cover edge pixels.
        left, top, rw, rh = roi
        x, y = math.floor(left * width), math.floor(top * height)
        right = min(width, math.ceil((left + rw) * width))
        bottom = min(height, math.ceil((top + rh) * height))
        rect = [x, y, right - x, bottom - y]
    else:
        rect = list(map(int, roi.split(","))) if roi else [0, 0, width, height]
    if len(rect) != 4:
        raise ValueError("ROI 应为 x,y,w,h")
    x, y, w, h = rect
    if min(x, y) < 0 or min(w, h) < 1 or x + w > width or y + h > height:
        raise ValueError(f"ROI 超出原始画面 {width}×{height}")

    # No fps filter or output resampling. YDIF is mean absolute luma difference
    # against the previous decoded frame. Reset timestamps only after trimming.
    trim = f"trim=start_frame={start}" + (f":end_frame={end}" if end is not None else "")
    filters = (
        f"{trim},setpts=PTS-STARTPTS,crop={w}:{h}:{x}:{y}:exact=1,"
        "format=yuv420p,signalstats,metadata=print:key=lavfi.signalstats.YDIF:file=-"
    )
    output = subprocess.check_output(
        [
            "ffmpeg",
            "-nostdin",
            "-v",
            "error",
            "-xerror",
            "-noautorotate",
            "-i",
            str(path),
            "-map",
            "0:v:0",
            "-vf",
            filters,
            "-fps_mode",
            "passthrough",
            "-f",
            "null",
            "-",
        ],
        text=True,
    )
    samples = re.findall(
        r"frame:(\d+)\s+pts:\S+\s+pts_time:(\S+)\s+lavfi.signalstats.YDIF=(\S+)", output
    )
    if len(samples) < 2 or (end is not None and start + len(samples) != end):
        raise ValueError(f"检查区间至少需要两帧且不能越界，实际读到 {len(samples)} 帧")
    if any(int(n) != i for i, (n, _, _) in enumerate(samples)):
        raise ValueError("解码帧差记录不连续")
    return (
        video,
        rect,
        [float(t) for _, t, _ in samples],
        [float(d) for _, _, d in samples],
    )


def cadence(gaps, trailing, regular):
    if not gaps:
        return "still_or_hold"
    if not regular:
        return "variable_timing"
    if len(gaps) < 8:
        return "few_updates"
    # Require repeated alternation, not just a mean near 2.5. A long hold
    # surrounding a burst should not be mistaken for a clip-wide conversion.
    alternations = sum((a, b) in ((2, 3), (3, 2)) for a, b in itertools.pairwise(gaps))
    longest = max(max(gaps), trailing)
    if alternations >= 0.8 * (len(gaps) - 1) and longest <= 4:
        return "possible_2_3_repeat"
    spacing, count = Counter(gaps).most_common(1)[0]
    if count >= 0.9 * len(gaps) and longest <= 2 * spacing:
        return "frame_updates" if spacing == 1 else "regular_repeats"
    return "mixed"


def analyze(start, times, diffs, threshold):
    intervals = [b - a for a, b in itertools.pairwise(times)]
    if min(intervals) <= 0:
        raise ValueError("时间戳未严格递增")
    dt = (times[-1] - times[0]) / len(intervals)
    regular = all(abs(delta - dt) <= 0.1 * dt for delta in intervals)
    # Frame zero is the baseline, not an observed change. Exclude the final
    # unfinished interval from the histogram, keep it for locating holds.
    changes = [i for i in range(1, len(diffs)) if diffs[i] > threshold]
    boundaries = [0, *changes, len(diffs)]
    runs = list(itertools.pairwise(boundaries))
    gaps = [b - a for a, b in runs[:-1]]
    holds = sorted(((a, b) for a, b in runs if b - a >= 2), key=lambda p: p[0] - p[1])
    return {
        "frames": len(diffs),
        "decoded_fps": round(1 / dt, 3),
        "regular_pts": regular,
        "ydif_threshold": threshold,
        "changed_pairs": len(changes),
        "near_still_pairs": len(intervals) - len(changes),
        "updates_per_second": round(len(changes) / (times[-1] - times[0]), 3),
        "update_gap_histogram_frames": dict(sorted(Counter(gaps).items())),
        "longest_near_still_ranges": [[start + a, start + b] for a, b in holds[:5]],
        "cadence": cadence(gaps, len(diffs) - boundaries[-2], regular),
        "note": "帧区间左闭右开。亮度变化包括镜头运动、噪声和剪切。静帧可能是留白，重复节奏须对照全画面回看。",
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("video", type=Path)
    parser.add_argument("--start", type=int, default=None, help="起帧，首帧为 0")
    parser.add_argument("--end", type=int, help="结束帧，不含该帧，默认至片尾")
    parser.add_argument("--roi", help="编码画面左上角为原点的 x,y,w,h 像素，默认全画面")
    parser.add_argument(
        "--threshold", type=float, default=0.5, help="8 位平均绝对亮度差阈值，默认 0.5"
    )
    parser.add_argument(
        "--review",
        nargs=3,
        metavar=("BOARD", "NOTES", "FRAME"),
        help="读取批注框，检查所在镜全段",
    )
    args = parser.parse_args()
    if args.review and any(x is not None for x in (args.start, args.end, args.roi)):
        parser.error("--review 自动选择范围，不能同时指定 --start、--end 或 --roi")
    args.start = args.start or 0
    if args.start < 0 or (args.end is not None and args.end <= args.start + 1):
        parser.error("检查区间起点须非负且至少需要两帧")
    if not 0 <= args.threshold < 255:
        parser.error("阈值应在 [0,255) 内")
    try:
        path = args.video.resolve(strict=True)
        if args.review:
            shot, args.roi = review_area(path, *args.review)
            args.start, args.end = shot["start"], shot["end"]
        video, rect, times, diffs = decode(path, args.start, args.end, args.roi)
        result = analyze(args.start, times, diffs, args.threshold)
    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
        subprocess.CalledProcessError,
    ) as exc:
        parser.error(str(exc))
    report = {
        "video": str(args.video),
        "stream": video,
        "range": [args.start, args.start + len(times)],
        "roi": rect,
        **result,
    }
    if args.review:
        report.update(shot=shot["id"], annotation_frame=int(args.review[2]))
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
