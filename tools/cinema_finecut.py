"""Frame-locked picture conform, review coverage and A/B playback for one production."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
import tempfile
from fractions import Fraction
from pathlib import Path

if __package__:
    from . import dialogue_timing as timing
    from .cinema_review import timeline, verify_movie
    from .shot_evidence import selection_expression
else:
    import dialogue_timing as timing
    from cinema_review import timeline, verify_movie
    from shot_evidence import selection_expression

FF = ["ffmpeg", "-nostdin", "-v", "error", "-xerror"]
AXES = ("story", "acting", "cut", "sound", "rhythm")


def local_path(root: Path, relative: str) -> Path:
    """Keep plans, clips and review files inside the indicated local directory."""
    path = root.resolve() / relative
    if (
        not relative
        or Path(relative).is_absolute()
        or ".." in Path(relative).parts
        or path.resolve() != path
    ):
        raise PermissionError("只能使用本目录内的相对路径")
    return path


def digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def require(ok, why):
    if not ok:
        raise ValueError(why)


def integer(n):
    return type(n) is int and n >= 0


def compile_board(plan: dict) -> dict:
    """Half-open source and record intervals with one frame in for every frame out."""
    require(plan.get("version") == 1, "Unknown fine-cut format")
    fps, total = plan["fps"], plan["total_frames"]
    width, height = plan["canvas"]
    active = plan["active_height"]
    require(
        all(integer(n) and n > 0 for n in [fps, total, width, height, active]),
        "Invalid timebase or canvas",
    )
    require(
        not (width % 2 or active % 2 or (height - active) % 4) and active <= height,
        "Invalid 4:2:0 canvas",
    )
    board = {
        "title": plan["title"] + " · " + plan["after_label"],
        "fps": fps,
        "total_frames": total,
        "shots": [],
    }
    boundaries = {total}
    for shot in plan["shots"]:
        key, sid = shot["source"], shot["id"]
        require(key in plan["sources"], f"{sid}: unknown source")
        src = plan["sources"][key]
        a, b, offset = shot["start"], shot["end"], shot["src_in"]
        require(
            all(integer(n) for n in [a, b, offset, src["frames"]]) and b > a, f"{sid}: invalid trim"
        )
        n = b - a
        span = n + len(shot.get("skip", []))
        require(offset + span <= src["frames"], f"{sid}: insufficient source handles")
        if shot.get("skip"):
            timing.source_frames(shot)
        require(src["matrix"] in ("bt601", "bt709"), f"{sid}: unsupported color matrix")
        x, y, w, h = shot["crop"]
        require(
            all(integer(i) and i % 2 == 0 for i in [x, y, w, h]),
            f"{sid}: crop must use even pixels",
        )
        require(
            w and h and x + w <= src["width"] and y + h <= src["height"],
            f"{sid}: crop outside source",
        )
        target = height if shot.get("full_frame") else active
        require(abs(w / h * target / width - 1) < 0.004, f"{sid}: crop distorts aspect")
        fades = [shot.get("fade_in", 0), shot.get("fade_out", 0)]
        require(all(integer(i) for i in fades) and sum(fades) <= n, f"{sid}: invalid fade")
        boundaries.add(a)
        board["shots"].append(
            {
                "id": sid,
                "title": shot["title"],
                "group": shot["group"],
                "source_key": key,
                "src_in": offset,
                "src_out": offset + span,
                **({"skip": shot["skip"]} if shot.get("skip") else {}),
                "crop": shot["crop"],
                "edit": {
                    "start_frame": a,
                    "end_frame": b,
                    "frames": n,
                    "duration_s": round(n / fps, 4),
                },
            }
        )
    timeline(board)
    anchors = plan.get("anchors", [])
    require(all(integer(i) and i in boundaries for i in anchors), "A locked cut disappeared")
    return board


def verify_sources(prod: Path, plan: dict) -> None:
    checked = {}
    for key, src in plan["sources"].items():
        file = local_path(prod, src["path"])
        if file not in checked:
            info = subprocess.check_output(
                [
                    "ffprobe",
                    "-v",
                    "error",
                    "-select_streams",
                    "v:0",
                    "-show_entries",
                    "stream=width,height,avg_frame_rate,r_frame_rate,nb_frames",
                    "-of",
                    "json",
                    str(file),
                ]
            )
            streams = json.loads(info).get("streams")
            require(
                streams and str(streams[0].get("nb_frames", "")).isdecimal(),
                f"{key}: no counted video stream",
            )
            checked[file] = streams[0], digest(file)
        meta, sha = checked[file]
        require(sha == src["sha256"], f"{key}: source hash changed")
        require(
            all(Fraction(meta[k]) == plan["fps"] for k in ("avg_frame_rate", "r_frame_rate")),
            f"{key}: FPS mismatch",
        )
        require(
            (meta["width"], meta["height"], int(meta["nb_frames"]))
            == (src["width"], src["height"], src["frames"]),
            f"{key}: source bounds changed",
        )


def filters(plan, shot, width):
    src = plan["sources"][shot["source"]]
    height = round(width * plan["canvas"][1] / plan["canvas"][0])
    target = (
        height
        if shot.get("full_frame")
        else round(width * plan["active_height"] / plan["canvas"][0])
    )
    require(
        width > 0 and not (width % 2 or target % 2 or (height - target) % 4),
        "Inexact preview width",
    )
    x, y, w, h = shot["crop"]
    parts = [
        f"crop={w}:{h}:{x}:{y}",
        f"scale={width}:{target}:flags=lanczos:in_color_matrix={src['matrix']}:out_color_matrix=bt709",
        "setsar=1",
        "format=yuv420p",
    ]
    for side in ("in", "out"):
        fade = shot.get("fade_" + side)
        if fade:
            start = 0 if side == "in" else shot["end"] - shot["start"] - fade
            parts.append(f"fade=t={side}:s={start}:n={fade}")
    return ",".join([*parts, f"pad={width}:{height}:0:{(height - target) // 2}:black"])


def picture(prod: Path, plan: dict, out: Path, *, width: int | None = None):
    """Decode native handles, stream planar frames, then verify timing before replacing a cut."""
    board = compile_board(plan)
    verify_sources(prod, plan)
    out = out.resolve()
    protected = {local_path(prod, item["path"]) for item in plan["sources"].values()}
    protected.add(local_path(prod, plan["reference"]))
    require(out.suffix == ".mp4" and out not in protected, "Choose a distinct .mp4 destination")
    fps = plan["fps"]
    width = plan["canvas"][0] if width is None else width
    require(integer(width) and width > 0, "Invalid output width")
    height = round(width * plan["canvas"][1] / plan["canvas"][0])
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out.parent) as tmp:
        dest = Path(tmp) / out.name
        cmd = FF + [
            "-f",
            "rawvideo",
            "-pix_fmt",
            "yuv420p",
            "-s",
            f"{width}x{height}",
            "-framerate",
            str(fps),
            "-i",
            "pipe:0",
            "-an",
            "-vf",
            "setparams=range=limited:color_primaries=bt709:color_trc=iec61966-2-1:colorspace=bt709",
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-crf",
            "14" if width >= 1920 else "17",
            "-color_primaries",
            "bt709",
            "-colorspace",
            "bt709",
            "-color_trc",
            "iec61966-2-1",
            "-movflags",
            "+faststart",
            str(dest),
        ]
        with subprocess.Popen(cmd, stdin=subprocess.PIPE) as enc:
            if enc.stdin is None:
                raise RuntimeError("Missing video encoder input")
            with enc.stdin as pipe:
                for shot in plan["shots"]:
                    src = local_path(prod, plan["sources"][shot["source"]]["path"])
                    frames = shot["end"] - shot["start"]
                    print(
                        f"{shot['id']}  [{shot['start']}, {shot['end']})",
                        file=sys.stderr,
                        flush=True,
                    )
                    # Select decoded frames, not keyframes. Long sources get a timestamp seek first.
                    start = shot["src_in"]
                    seek = ["-ss", f"{start / fps:.9f}"] if start >= fps * 10 else []
                    select = ""
                    if shot.get("skip"):
                        terms = selection_expression(shot["skip"])
                        select = f"select=not({terms}),settb=1/{fps},setpts=N,"
                    vf = (
                        ("" if seek else f"trim=start_frame={start},")
                        + (select or "setpts=PTS-STARTPTS,")
                        + filters(plan, shot, width)
                    )
                    subprocess.run(
                        [
                            *FF,
                            *seek,
                            "-i",
                            str(src),
                            "-map",
                            "0:v:0",
                            "-vf",
                            vf,
                            "-frames:v",
                            str(frames),
                            "-pix_fmt",
                            "yuv420p",
                            "-f",
                            "rawvideo",
                            "pipe:1",
                        ],
                        stdout=pipe,
                        check=True,
                    )
            if enc.wait():
                raise RuntimeError("Picture encode failed")
        verify_movie(dest, fps, plan["total_frames"])
        sidecar = dest.with_suffix(".board.json")
        sidecar.write_text(json.dumps(board, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(dest, out)
        os.replace(sidecar, out.with_suffix(".board.json"))


def assemble_report(plan: dict, before: dict, notes: list[dict], choices: dict) -> dict:
    """One decision per source shot, including holds. A new cut may contain multiple angles."""
    ref = timeline(before)
    board = compile_board(plan)
    frames = plan.get("frame_map")
    require(
        ref["fps"] == plan["fps"]
        and ref["total"] == (len(frames) - 1 if frames else plan["total_frames"]),
        "Comparison timebase changed",
    )
    ids = [s["id"] for s in ref["shots"]]
    require(
        ids == [n["id"] for n in notes] and set(ids) == choices.keys(),
        "Review coverage or order mismatch",
    )
    groups = {}
    prev = None
    for shot in board["shots"]:
        key = shot["group"]
        require(key == prev or key not in groups, "Non-contiguous review group")
        groups.setdefault(key, []).append(shot)
        prev = key
    require(list(groups) == ids, "Missing or reordered review groups")
    report = {k: plan[k] for k in ("title", "before_label", "after_label", "fps", "total_frames")}
    if frames:
        report.update(frame_map=frames, reference_frames=ref["total"], segments=plan["segments"])
    report["shots"] = rows = []
    for item, note in zip(ref["shots"], notes, strict=True):
        name = item["id"]
        clips = groups[name]
        start = clips[0]["edit"]["start_frame"]
        end = clips[-1]["edit"]["end_frame"]
        first = note["focus_frame"]
        require(
            integer(first) and item["start"] <= first < item["end"],
            f"{name}: invalid observation time",
        )
        decision = choices[name]
        focus = decision.get("focus_frame", first)
        if frames:
            require(
                integer(focus) and item["start"] <= focus < item["end"],
                f"{name}: focus outside baseline",
            )
            focus = min(frames[focus], end - 1)
        require(
            integer(focus) and start <= focus < end,
            f"{name}: set a new review time after moving the cut",
        )
        for value in [*(note.get(axis) for axis in AXES), decision.get("decision")]:
            require(
                isinstance(value, str) and value.strip(),
                f"{name}: incomplete observation or decision",
            )
        labels = decision.get("changes")
        require(
            isinstance(labels, list) and all(isinstance(t, str) and t.strip() for t in labels),
            f"{name}: invalid labels",
        )
        if (
            end - start != item["end"] - item["start"]
            or len(clips) > 1
            or (not frames and start != item["start"])
        ):
            require(labels, f"{name}: changed trim marked as hold")
        rows.append(
            dict(
                id=name,
                title=item["title"],
                start_frame=start,
                end_frame=end,
                focus_frame=focus,
                reference_start=item["start"],
                reference_end=item["end"],
                reference_focus=first,
                clip_ids=[c["id"] for c in clips],
                changes=labels,
                decision=decision["decision"],
                **{axis: note[axis] for axis in AXES},
            )
        )
    report["picture_cuts"] = len(board["shots"])
    report["changed_groups"] = sum(bool(s["changes"]) for s in rows)
    return report


def revise_plan(parent: dict, revision: dict) -> dict:
    """Inherit the locked original media and apply edits relative to the last cut."""
    compile_board(parent)
    allowed = {
        "version",
        "parent",
        "parent_sha256",
        "reference",
        "reference_sha256",
        "board_sha256",
        "notes",
        "decisions",
        "after_label",
        "edits",
    }
    require(revision.keys() == allowed and revision["version"] == 2, "Invalid revision fields")
    edits = revision["edits"]
    require(
        isinstance(edits, dict) and edits.keys() <= {x["id"] for x in parent["shots"]},
        "Unknown revision shot",
    )
    require(
        revision["after_label"] and revision["after_label"] != parent["after_label"],
        "Use a new revision name",
    )
    result = {
        **parent,
        **{
            k: revision[k]
            for k in (
                "after_label",
                "reference",
                "reference_sha256",
                "board_sha256",
                "notes",
                "decisions",
            )
        },
    }
    result["before_label"] = parent["after_label"]
    result.pop("frame_map", None)
    result.pop("segments", None)
    result["shots"] = []
    for old in parent["shots"]:
        sid = old["id"]
        # Split points are in record frames. A slip moves the whole sequence of subclips.
        changes = edits.get(sid, {})
        require(
            isinstance(changes, dict) and changes.keys() <= {"slip", "crop", "title", "splits"},
            f"{sid}: unsupported edit",
        )
        slip = changes.get("slip", 0)
        splits = changes.get("splits", [])
        require(type(slip) is int and isinstance(splits, list), f"{sid}: invalid slip or splits")
        current = dict(
            old,
            group=sid,
            src_in=old["src_in"] + slip,
            crop=changes.get("crop", old["crop"]),
            title=changes.get("title", old["title"]),
        )
        for split in splits:
            require(
                isinstance(split, dict) and split.keys() == {"at", "id", "title", "crop"},
                f"{sid}: invalid split",
            )
            at = split["at"]
            require(
                integer(at) and current["start"] < at < old["end"], f"{sid}: invalid split point"
            )
            require(
                all(isinstance(split[k], str) and split[k].strip() for k in ("id", "title")),
                f"{sid}: empty split",
            )
            left = dict(current, end=at)
            left.pop("fade_out", None)
            result["shots"].append(left)
            current = dict(
                current,
                id=split["id"],
                title=split["title"],
                crop=split["crop"],
                start=at,
                src_in=old["src_in"] + slip + at - old["start"],
            )
            current.pop("fade_in", None)
        result["shots"].append(current)
    old_shots = {s["id"]: s for s in parent["shots"]}
    for i, row in enumerate(result["shots"]):
        old = old_shots[row["group"]]
        if old.get("skip"):
            slip = edits.get(row["group"], {}).get("slip", 0)
            src = timing.source_frames(old)[row["start"] - old["start"] : row["end"] - old["start"]]
            result["shots"][i] = timing.splice(row, [x + slip for x in src])
    compile_board(result)
    return result


def load_plan(config: Path) -> dict:
    """Follow SHA-locked revisions within the same production. Verify each parent cut."""
    config = config.resolve(strict=True)
    prod = config.parents[2]
    pending = []
    seen = set()
    while True:
        require(config not in seen, "Circular revision")
        seen.add(config)
        plan = json.loads(config.read_bytes())
        if plan.get("version") != 2:
            break
        pending.append((config, plan))
        config = local_path(prod, plan["parent"])
        require(
            config.parent.parent == prod / "experiments"
            and digest(config) == plan["parent_sha256"],
            "Parent plan has changed",
        )
    for path, revision in reversed(pending):
        movie = local_path(prod, revision["reference"])
        board = local_path(prod, str(movie.with_suffix(".board.json").relative_to(prod)))
        require(
            digest(board) == revision["board_sha256"]
            and json.loads(board.read_bytes()) == compile_board(plan),
            "Parent plan does not match the baseline board",
        )
        timeline_file = revision.pop("timing", None)
        if timeline_file:
            pace = local_path(path.parent, timeline_file)
            require(digest(pace) == revision.pop("timing_sha256"), "Dialogue timing has changed")
        plan = revise_plan(plan, revision)
        if timeline_file:
            plan = timing.retime(plan, json.loads(pace.read_bytes()))
            compile_board(plan)
    return plan


def read_session(config: Path):
    config = config.resolve(strict=True)
    prod = config.parents[2]
    plan = load_plan(config)
    reference = local_path(prod, plan["reference"])
    original = local_path(prod, str(reference.with_suffix(".board.json").relative_to(prod)))
    require(
        digest(original) == plan["board_sha256"] and digest(reference) == plan["reference_sha256"],
        "Baseline has changed",
    )
    notes = []
    for path in plan["notes"]:
        notes.extend(json.loads(local_path(config.parent, path).read_bytes()))
    choices = json.loads(local_path(config.parent, plan["decisions"]).read_bytes())
    report = assemble_report(plan, json.loads(original.read_bytes()), notes, choices)
    report.update(
        reference=plan["reference"],
        reference_sha256=plan["reference_sha256"],
        plan_sha256=digest(config),
    )
    return prod, plan, report


def export_review(config: Path, after: Path) -> Path:
    if __package__:
        from . import finecut_nle, finecut_review
    else:
        import finecut_nle
        import finecut_review

    prod, plan, report = read_session(config)
    after = after.resolve(strict=True)
    require(
        after.is_relative_to(prod) and after.suffix == ".mp4", "Review video outside production"
    )
    before = local_path(prod, report["reference"])
    require(not after.samefile(before), "Use two different versions")
    board = after.with_suffix(".board.json")
    require(
        json.loads(board.read_bytes()) == compile_board(plan), "Review movie has the wrong timeline"
    )
    report.update(
        after=str(after.relative_to(prod)), after_sha256=digest(after), board_sha256=digest(board)
    )
    qc = after.with_suffix(".qc.json")
    if qc.exists():
        record = json.loads(qc.read_bytes())
        require(record["status"] == "PASS" and not record.get("issues"), "Review movie failed QC")
        for field in ("movie_sha256", "board_sha256", "plan_sha256"):
            expected = report["after_sha256" if field == "movie_sha256" else field]
            require(record.get(field) == expected, f"Stale QC record: {field}")
    target = after.with_suffix(".finecut.json")
    html = after.with_suffix(".finecut.html")
    finecut_review.build(before, after, report, html)
    finecut_nle.export(after, report)
    with tempfile.NamedTemporaryFile(dir=after.parent, delete=False) as tmp:
        tmp.write((json.dumps(report, ensure_ascii=False, indent=2) + "\n").encode())
    os.replace(tmp.name, target)
    return html


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("config", type=Path, help="PRODUCTION/experiments/REVISION/plan.json")
    parser.add_argument("--verify", action="store_true", help="Probe and hash each original take")
    parser.add_argument(
        "--picture", type=Path, help="Render a silent MP4 from original source frames"
    )
    parser.add_argument(
        "--review",
        type=Path,
        help="Export an A/B page, OTIO and EDL beside a finished MP4 with matching .board.json",
    )
    args = parser.parse_args()
    try:
        prod, plan, report = read_session(args.config)
        if args.picture:
            picture(prod, plan, args.picture)
        elif args.verify:
            verify_sources(prod, plan)
        review = export_review(args.config, args.review) if args.review else None
        print(
            json.dumps(
                dict(
                    shots_reviewed=len(report["shots"]),
                    changed_groups=report["changed_groups"],
                    picture_cuts=report["picture_cuts"],
                    frames=plan["total_frames"],
                    review=str(review) if review else None,
                ),
                ensure_ascii=False,
            )
        )
    except (
        ValueError,
        TypeError,
        IndexError,
        KeyError,
        OSError,
        RuntimeError,
        subprocess.CalledProcessError,
    ) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
