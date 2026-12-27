"""Frame-accurate dialogue trims shared by picture, audio, captions and the review tools."""

from __future__ import annotations

import argparse
import json
from bisect import bisect_right
from pathlib import Path


def frame_map(total, segments):
    if type(total) is not int or total <= 0:
        raise ValueError("Invalid source duration")
    frames = [0]
    for segment in segments:
        a, b, duration = (segment[key] for key in ("start", "end", "frames"))
        if (
            not all(type(n) is int for n in (a, b, duration))
            or not len(frames) - 1 <= a < b <= total
            or not 0 < duration <= b - a
            or segment.get("mode") not in ("pause", "speech")
        ):
            raise ValueError(f"Invalid or overlapping dialogue interval {a}..{b}")
        _extend(frames, a)
        at = frames[-1]
        frames.extend(at + round(i * duration / (b - a)) for i in range(1, b - a + 1))
    _extend(frames, total)
    return frames


def _extend(frames, end):
    count = end - (len(frames) - 1)
    frames.extend(range(frames[-1] + 1, frames[-1] + 1 + count))


def source_frames(shot):
    """Source frame offsets relative to the start of the take, in presentation order."""
    n = shot["end"] - shot["start"]
    skip = shot.get("skip", [])
    stop = n + len(skip)
    if not all(type(i) is int and 0 <= i < stop for i in skip) or skip != sorted(set(skip)):
        raise ValueError("Invalid skipped source frames")
    excluded = set(skip)
    return [shot["src_in"] + i for i in range(stop) if i not in excluded]


def splice(shot, chosen):
    """Encode selected source frames as an in point plus relative omissions."""
    if not chosen:
        raise ValueError(f"{shot['id']}: a timing change removed the entire shot")
    if not all(type(i) is int and i >= 0 for i in chosen) or any(b <= a for a, b in zip(chosen, chosen[1:], strict=False)):
        raise ValueError("Source frames must increase strictly")
    used = set(chosen)
    start = chosen[0]
    result = dict(shot, src_in=start)
    result.pop("skip", None)
    skip = [v - start for v in range(start, chosen[-1] + 1) if v not in used]
    if skip:
        result["skip"] = skip
    return result


def retime(plan, timing):
    frames = frame_map(plan["total_frames"], timing["segments"])
    if timing["fps"] != plan["fps"] or frames != timing["frames"] or not all(type(i) is int for i in timing["frames"]):
        raise ValueError("Dialogue timing table does not match its segments")
    shots = []
    for shot in plan["shots"]:
        a, b = shot["start"], shot["end"]
        src = source_frames(shot)
        chosen = [src[i - a] for i in range(a, b) if frames[i + 1] > frames[i]]
        row = splice(shot, chosen)
        row.update(start=frames[a], end=frames[b])
        shots.append(row)
    return dict(
        plan,
        shots=shots,
        total_frames=frames[-1],
        frame_map=frames,
        segments=timing["segments"],
        anchors=[frames[x] for x in plan.get("anchors", [])],
    )


def remap_cues(cues, frames):
    result = []
    for cue in cues:
        a, b = cue["start"], cue["end"]
        if not (type(a) is int and type(b) is int and 0 <= a < b < len(frames) and frames[a] < frames[b]):
            raise ValueError(f"Invalid or collapsed subtitle at {a}")
        result.append(dict(cue, start=frames[a], end=frames[b]))
    return result


def source_position(frames, output_frame):
    if type(output_frame) is not int or not 0 <= output_frame < frames[-1]:
        raise ValueError("Output frame outside movie")
    return bisect_right(frames, output_frame) - 1


def build(config, total):
    fps = config["fps"]
    if type(fps) is not int or fps < 1:
        raise ValueError("Expected positive integer FPS")
    segments = config["segments"]
    frames = frame_map(total, segments)
    if "frames" in config and frames != config["frames"]:
        raise ValueError("Stale frame map. Remove the old frames array after editing the segments.")
    stats = {
        mode: sum(s["end"] - s["start"] - s["frames"] for s in segments if s["mode"] == mode)
        for mode in ("pause", "speech")
    }
    return dict(fps=fps, segments=segments, frames=frames), dict(
        source_frames=total,
        frames=frames[-1],
        duration_s=round(frames[-1] / fps, 3),
        saved_s=round((total - frames[-1]) / fps, 3),
        saved_frames=stats,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("config", type=Path, help="JSON containing fps and non-overlapping pause/speech segments")
    parser.add_argument("--frames", type=int, help="Original frame count, required for new timings")
    parser.add_argument("--out", type=Path, help="Write a separate timing map")
    args = parser.parse_args()
    try:
        config = json.loads(args.config.read_bytes())
        total = args.frames if args.frames is not None else len(config.get("frames", [])) - 1
        clock, stats = build(config, total)
        if args.out:
            target = args.out.resolve()
            if target == args.config.resolve() or target.suffix != ".json" or args.out.is_symlink():
                raise ValueError("Choose a new .json path")
            target.parent.mkdir(parents=True, exist_ok=True)
            text = json.dumps(clock, ensure_ascii=False, indent=2)
            target.write_text(text + "\n", encoding="utf-8")
        print(json.dumps(stats))
    except (KeyError, TypeError, ValueError, OSError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
