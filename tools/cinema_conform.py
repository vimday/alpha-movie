"""OTIO and CMX 3600 interchange for a single, already mixed CFR master."""

from pathlib import Path


def _time(frame: int, fps: int) -> dict:
    return {"OTIO_SCHEMA": "RationalTime.1", "rate": float(fps), "value": float(frame)}


def _range(start: int, duration: int, fps: int) -> dict:
    return {
        "OTIO_SCHEMA": "TimeRange.1",
        "start_time": _time(start, fps),
        "duration": _time(duration, fps),
    }


def build_otio_dict(movie: Path, board: dict, notes: dict[str, dict]) -> dict:
    """Picture cuts reference the full master. The mix stays continuous across cuts."""
    fps, total = board["fps"], board["total_frames"]
    reference = {
        "OTIO_SCHEMA": "ExternalReference.1",
        "name": movie.name,
        "target_url": movie.resolve().as_uri(),
        "available_range": _range(0, total, fps),
        "metadata": {},
    }

    def clip(name, start, duration):
        return {
            "OTIO_SCHEMA": "Clip.2",
            "name": name,
            "source_range": _range(start, duration, fps),
            "media_references": {"DEFAULT_MEDIA": reference},
            "active_media_reference_key": "DEFAULT_MEDIA",
            "effects": [],
            "markers": [],
            "enabled": True,
            "metadata": {},
        }

    picture = []
    for shot in board["shots"]:
        sid = shot["id"]
        start, end = shot["edit"]["start_frame"], shot["edit"]["end_frame"]
        item = clip(f"{sid}_{shot['title']}", start, end - start)
        # The take coordinates describe the prior edit, never a second crop on playback.
        fields = ("group", "source_key", "src_in", "src_out", "crop", "skip")
        item["metadata"]["alpha_movie"] = {
            "shot_id": sid,
            **{k: shot[k] for k in fields if k in shot},
        }
        if sid in notes:
            note = notes[sid]
            item["markers"].append(
                {
                    "OTIO_SCHEMA": "Marker.2",
                    "name": f"{sid}: {note['decision'][:42]}",
                    "comment": note["decision"],
                    "color": "CYAN",
                    "marked_range": _range(note["focus_frame"], 1, fps),
                    "metadata": {},
                }
            )
        picture.append(item)

    def track(name, kind, children):
        return {
            "OTIO_SCHEMA": "Track.1",
            "name": name,
            "kind": kind,
            "children": children,
            "enabled": True,
            "metadata": {},
        }

    return {
        "OTIO_SCHEMA": "Timeline.1",
        "name": board["title"],
        "global_start_time": _time(fps * 3600, fps),
        "tracks": {
            "OTIO_SCHEMA": "Stack.1",
            "name": "tracks",
            "children": [
                track("V1_Picture", "Video", picture),
                track("A1_Master", "Audio", [clip(movie.name, 0, total)]),
            ],
            "effects": [],
            "markers": [],
            "metadata": {},
        },
        "metadata": {"alpha_movie": {"fps": fps, "total_frames": total}},
    }


def export_edl(movie: Path, board: dict, out: Path) -> Path:
    """Picture-only, non-drop EDL. Master starts at zero, record starts at one hour."""
    fps = board["fps"]

    def tc(frame, offset=0):
        seconds, frames = divmod(frame, fps)
        minutes, seconds = divmod(seconds, 60)
        hours, minutes = divmod(minutes, 60)
        return f"{hours + offset:02}:{minutes:02}:{seconds:02}:{frames:02}"

    if not movie.name.isprintable():
        raise ValueError("EDL 片名须为单行可显示文字")
    lines = [f"TITLE: {movie.stem}", "FCM: NON-DROP FRAME", ""]
    for number, shot in enumerate(board["shots"], 1):
        a, b = shot["edit"]["start_frame"], shot["edit"]["end_frame"]
        lines.extend(
            [
                f"{number:03}  MASTER   V     C        {tc(a)} {tc(b)} {tc(a, 1)} {tc(b, 1)}",
                f"* FROM CLIP NAME: {movie.name}",
                "",
            ]
        )
    out.write_text("\n".join(lines), encoding="utf-8")
    return out
