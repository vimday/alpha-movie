"""Reopen a finished movie as editable picture cuts with one uninterrupted master mix."""

import json
from itertools import groupby
from pathlib import Path
from tempfile import TemporaryDirectory

if __package__:
    from . import cinema_conform
    from .cinema_review import timeline
else:
    import cinema_conform
    from cinema_review import timeline


def _notes(board: dict, report: dict) -> dict:
    timeline(board)  # Require unique shot IDs and gapless half-open edit intervals.
    if board["fps"] != report["fps"] or board["total_frames"] != report["total_frames"]:
        raise ValueError("审片记录与成片时基或帧数不符")
    cuts = board["shots"]
    notes = {}
    groups = [(key, list(items)) for key, items in groupby(cuts, key=lambda c: c["group"])]
    if [key for key, _ in groups] != [row["id"] for row in report["shots"]]:
        raise ValueError("镜头组与审片记录不符")
    for (key, clips), row in zip(groups, report["shots"], strict=True):
        ids = [clip["id"] for clip in clips]
        if ids != row.get("clip_ids", ids):
            raise ValueError(f"{key} 组内剪点与审片记录不符")
        start = clips[0]["edit"]["start_frame"]
        end = clips[-1]["edit"]["end_frame"]
        if (start, end) != (row["start_frame"], row["end_frame"]):
            raise ValueError(f"{key} 镜头组范围与审片记录不符")
        focus = row["focus_frame"]
        if type(focus) is not int or not start <= focus < end:
            raise ValueError(f"{key} 观察帧越界")
        if not isinstance(row["decision"], str) or not row["decision"].strip():
            raise ValueError(f"{key} 缺少精修决定")
        for clip in clips:
            edit = clip["edit"]
            a, b = edit["start_frame"], edit["end_frame"]
            if a <= focus < b:
                notes[clip["id"]] = row
    return notes


def export(movie: Path, report: dict) -> tuple[Path, Path]:
    """Write an OTIO picture/mix timeline and CMX 3600 picture EDL beside the master."""
    if movie.suffix.lower() != ".mp4" or not movie.is_file():
        raise ValueError("需要本机 MP4 成片")
    board = json.loads(movie.with_suffix(".board.json").read_bytes())
    doc = cinema_conform.build_otio_dict(movie, board, _notes(board, report))
    otio, edl = movie.with_suffix(".otio"), movie.with_suffix(".edl")
    with TemporaryDirectory(dir=movie.parent) as tmp:
        staged = Path(tmp) / otio.name
        staged.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        events = cinema_conform.export_edl(movie, board, Path(tmp) / edl.name)
        staged.replace(otio)
        events.replace(edl)
    return otio, edl
