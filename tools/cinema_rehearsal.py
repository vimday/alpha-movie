"""Check a Chinese rehearsal script against an absolute-frame board and export a cast SRT."""

import argparse
import json
import re
from hashlib import sha256
from pathlib import Path


def verify_panels(show, folder, board):
    """Check cast continuity and sheet integrity before conforming a photo board."""
    meta = json.loads((folder / "panels.json").read_text(encoding="utf-8"))

    def check(path, expected):
        if sha256(path.read_bytes()).hexdigest() != expected:
            raise ValueError(f"Reference image changed: {path}")

    check(folder / "cast.jpg", meta["cast_sheet_sha256"])
    locks = meta["cast_lock"]
    if board["cast_reference"] != {role: spec["path"] for role, spec in locks.items()}:
        raise ValueError("Cast references differ from the selected stills")
    for spec in locks.values():
        path = show / spec["path"]
        # Legacy source portraits can be absent on a machine with only the cut sheets.
        if path.parent == folder or path.exists():
            check(path, spec["sha256"])
    panels = {}
    for group in meta["layout"]:
        name = group["name"]
        check(folder / (name + ".jpg"), group["sha256"])
        if len(group["quadrants"]) != 4:
            raise ValueError(f"{name}: expected four panels")
        for i, key in enumerate(group["quadrants"]):
            if key in panels:
                raise ValueError("Duplicate panel " + key)
            panels[key] = (name, i)
    return panels


def timestamp(frame, fps):
    seconds, ms = divmod(round(1000 * frame / fps), 1000)
    hours, seconds = divmod(seconds, 3600)
    minutes, seconds = divmod(seconds, 60)
    return f"{hours:02}:{minutes:02}:{seconds:02},{ms:03}"


def rehearsal(board, script):
    """One dialogue lane. Voice windows can straddle a picture cut in either direction."""
    fps = board["fps"]
    total = board["total_frames"]
    if (
        type(fps) is not int
        or type(total) is not int
        or fps <= 0
        or total <= 0
        or total != round(fps * board["target_duration_s"])
    ):
        raise ValueError("Check frame rate and program duration")
    # Cast lines use **name** followed by an ideographic space.
    lines = re.findall(r"^\*\*([^\s*]+)\*\*　(.+)$", script, flags=re.MULTILINE)
    seen = set()
    cues = []
    next_frame = last_voice = 0
    for shot in board["shots"]:
        name = shot["id"]
        edit = shot["edit"]
        start, end = edit["start_frame"], edit["end_frame"]
        if not isinstance(name, str) or not name.strip() or name in seen:
            raise ValueError(f"{name}: missing or duplicate shot ID")
        seen.add(name)
        if not (
            all(type(n) is int for n in (start, end, edit["frames"]))
            and start == next_frame < end <= total
            and end - start == edit["frames"]
        ):
            raise ValueError(f"{name}: picture gap, overlap or wrong frame count")
        if round(edit["duration_s"] * fps) != end - start:
            raise ValueError(f"{name}: duration does not match picture")
        next_frame = end
        speaker, text = shot["speaker"], shot["zh_sub"]
        if not (speaker or text or shot.get("voice")):
            continue
        if not speaker or not text or not shot.get("voice"):
            raise ValueError(f"{name}: incomplete dialogue cue")
        a, b = shot["voice"]
        if not (
            type(a) is int
            and type(b) is int
            and last_voice <= a < b <= total
            and a < end
            and b > start
        ):
            raise ValueError(f"{name}: voice overlaps another line or misses its shot")
        last_voice = b
        if len(cues) >= len(lines) or (speaker, text) != lines[len(cues)]:
            raise ValueError(f"{name}: script and storyboard disagree at cue {len(cues) + 1}")
        if f'"{text}"' not in shot["video_prompt"]:
            raise ValueError(f"{name}: spoken text missing from rehearsal prompt")
        cues.append(
            f"{len(cues) + 1}\n{timestamp(a, fps)} --> {timestamp(b, fps)}\n{speaker}　{text}\n"
        )
    if next_frame != total or len(lines) != len(cues):
        raise ValueError("Missing final picture or dialogue")
    return "\n".join(cues)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("storyboard", type=Path)
    parser.add_argument("--srt", type=Path, help="write rehearsal subtitles with speaker names")
    args = parser.parse_args()
    try:
        board = json.loads(args.storyboard.read_text(encoding="utf-8"))
        script = (args.storyboard.parent / board["source"]).read_text(encoding="utf-8")
        result = rehearsal(board, script)
        if args.srt:
            if args.srt.suffix.lower() != ".srt" or args.srt.exists() or args.srt.is_symlink():
                raise ValueError("请指定新的 .srt 文件，保留原文件")
            with args.srt.open("x", encoding="utf-8") as stream:
                stream.write(result)
    except (OSError, KeyError, ValueError, TypeError) as err:
        parser.error(str(err))
    print(
        f"{len(board['shots'])} shots, {board['total_frames']} frames, {result.count(' --> ')} cues"
    )


if __name__ == "__main__":
    main()
