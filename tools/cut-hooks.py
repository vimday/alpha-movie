#!/usr/bin/env python3
"""Swap only a visual opening. Build the common body and soundtrack once."""

import argparse
import json
import re
import subprocess
import sys
import tempfile
from fractions import Fraction
from pathlib import Path

from audience import read_plan, release_sheet, require
from hook_media import probe, run, sha256, verify


def srt_time(ms):
    mins, ms = divmod(ms, 60000)
    return f"{mins // 60:02d}:{mins % 60:02d}:{ms // 1000:02d},{ms % 1000:03d}"


def read_subs(path):
    def stamp(s):
        match = re.fullmatch(r"(\d+):(\d\d):(\d\d)[,.](\d{3})", s.strip())
        require(match, f"无效 SRT 时码 {s!r}")
        h, m, sec, ms = map(int, match.groups())
        require(m < 60 and sec < 60, f"无效 SRT 时码 {s!r}")
        return ((h * 60 + m) * 60 + sec) * 1000 + ms

    cues = []
    for block in re.split(r"\n\s*\n", path.read_text(encoding="utf-8-sig").strip()):
        lines = block.splitlines()
        require(len(lines) >= 3 and "-->" in lines[1], f"{path} 需要标准 SRT")
        start, end = map(stamp, lines[1].split("-->"))
        require(start < end, f"{path} 字幕时间倒置")
        cues.append((start, end, "\n".join(lines[2:])))
    return cues


def build_timeline(cut, edl, cues, video):
    fps, length = cut["fps"], cut["hook_frames"]
    require(type(length) is int and length > 0, "hook_frames 应为正整数")
    shots = {}
    for seg in edl["segments"]:
        sid = seg["shot_id"]
        start, end = seg["start_frame"], seg["end_frame"]
        require(
            sid not in shots
            and type(start) is int
            and type(end) is int
            and 0 <= start < end <= edl["frames"]
            and end - start == seg["frames"],
            f"EDL 镜号重复或范围错误 · {sid}",
        )
        shots[sid] = seg

    def resolve(item, start, frames):
        sid = item["shot"]
        require(sid in shots, f"EDL 缺镜头 {sid}")
        offset = item.get("offset", 0)
        require(
            type(offset) is int
            and type(frames) is int
            and offset >= 0
            and frames > 0
            and offset + frames <= shots[sid]["frames"],
            f"{sid} 剪点越界",
        )
        seg = {
            "shot_id": sid,
            "source_frame": shots[sid]["start_frame"] + offset,
            "frames": frames,
            "start_frame": start,
            "end_frame": start + frames,
            "start_s": round(start / fps, 3),
            "end_s": round((start + frames) / fps, 3),
        }
        if "crop" in item:
            x, y, w, h = item["crop"]
            require(
                all(type(n) is int and n >= 0 and n % 2 == 0 for n in (x, y, w, h))
                and w
                and h
                and x + w <= video["width"]
                and y + h <= video["height"],
                f"{sid} 取景框越界或不符合偶数像素要求",
            )
            seg["crop"] = item["crop"]
        return seg

    audio = resolve(cut["hook_audio"], 0, length)
    openings = {k: resolve(v, 0, length) for k, v in cut["openings"].items()}
    cuts = {(s["source_frame"], tuple(s.get("crop", ()))) for s in openings.values()}
    require(len(cuts) == len(openings), "开场使用了相同的剪点和取景")
    position = length
    body = []
    for item in cut["body"]:
        body.append(resolve(item, position, item["frames"]))
        position += item["frames"]
    require(body, "需要共用正片")

    subtitles = []
    for seg in [audio, *openings.values(), *body]:
        a = round(1000 * seg["source_frame"] / fps)
        b = round(1000 * (seg["source_frame"] + seg["frames"]) / fps)
        for start, end, text in cues:
            if end <= a or start >= b:
                continue
            sid = seg["shot_id"]
            require(seg["start_frame"] > 0, f"{sid} 开场含对白，换画面可能造成口型错位")
            require(a <= start and end <= b, f"{sid} 切到对白 · {text}")
            shift = round(1000 * seg["start_frame"] / fps) - a
            subtitles.append(
                f"{len(subtitles) + 1}\n{srt_time(start + shift)} --> {srt_time(end + shift)}\n{text}\n"
            )
    return audio, openings, body, "\n".join(subtitles)


def encode(master, video, fps, audio, openings, body, tmp):
    def source(seg):
        return ["-ss", f"{seg['source_frame'] / fps:.8f}", "-i", str(master)]

    def framing(seg):
        if "crop" not in seg:
            return "null"
        x, y, w, h = seg["crop"]
        width, height = video["width"], video["height"]
        return (
            f"crop={w}:{h}:{x}:{y},scale={width}:{height}:flags=lanczos:"
            "force_original_aspect_ratio=decrease:force_divisible_by=2,setsar=1,"
            f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2"
        )

    video_options = [
        "-c:v",
        "libx264",
        "-crf",
        "16",
        "-preset",
        "fast",
        "-pix_fmt",
        "yuv420p",
        "-r",
        str(fps),
        "-video_track_timescale",
        str(fps * 1000),
    ]
    # Each input seeks independently so a short teaser needn't decode the entire film.
    inputs, filters, video_labels, audio_labels = [], [], [], []
    for i, seg in enumerate([audio, *body]):
        inputs.extend(source(seg))
        if i:
            filters.append(
                f"[{i}:v:0]trim=end_frame={seg['frames']},setpts=PTS-STARTPTS,{framing(seg)}[v{i}]"
            )
            video_labels.append(f"[v{i}]")
        samples = round(seg["frames"] * 48000 / fps)
        fade = min(4800, samples // 4)
        filters.append(
            f"[{i}:a:0]aresample=48000,atrim=end_sample={samples},asetpts=PTS-STARTPTS,"
            f"afade=t=in:ns={fade},afade=t=out:ss={samples - fade}:ns={fade}[a{i}]"
        )
        audio_labels.append(f"[a{i}]")
    filters.append(f"{''.join(video_labels)}concat=n={len(body)}:v=1:a=0[body]")
    filters.append(f"{''.join(audio_labels)}concat=n={len(body) + 1}:v=0:a=1[sound]")
    run(
        *inputs,
        "-filter_complex",
        ";".join(filters),
        "-map",
        "[body]",
        *video_options,
        str(tmp / "body.mp4"),
        "-map",
        "[sound]",
        "-c:a",
        "aac",
        "-b:a",
        "256k",
        str(tmp / "sound.m4a"),
    )
    for name, seg in openings.items():
        run(
            *source(seg),
            "-map",
            "0:v:0",
            "-vf",
            framing(seg),
            "-frames:v",
            str(seg["frames"]),
            *video_options,
            str(tmp / f"hook-{name}.mp4"),
        )
        playlist = tmp / "concat.txt"
        playlist.write_text(
            f"file hook-{name}.mp4\nduration {seg['frames'] / fps:.8f}\nfile body.mp4\n"
        )
        run(
            "-f",
            "concat",
            "-i",
            str(playlist),
            "-i",
            str(tmp / "sound.m4a"),
            "-map",
            "0:v:0",
            "-map",
            "1:a:0",
            "-c",
            "copy",
            "-movflags",
            "+faststart",
            str(tmp / "result" / f"{name}.mp4"),
        )


def render(path, out):
    plan = read_plan(path)
    cut = plan["cut"]
    require(
        plan["variable"] == "visual_hook"
        and isinstance(cut, dict)
        and isinstance(cut.get("openings"), dict)
        and cut["openings"].keys() == plan["variants"].keys(),
        "仅支持 visual_hook，开场必须与版本逐一对应",
    )
    fps = cut["fps"]
    require(type(fps) is int and fps > 0, "需要整数帧率")
    master = path.parent / cut["master"]
    edl = json.loads((path.parent / cut["edl"]).read_text(encoding="utf-8"))
    cues = read_subs(path.parent / cut["srt"]) if cut.get("srt") else []
    video, _ = probe(master)
    require(
        Fraction(video["avg_frame_rate"]) == Fraction(video["r_frame_rate"]) == fps
        and int(video["nb_frames"]) == edl["frames"],
        "母版帧率或帧数与 EDL 不符",
    )
    digest = sha256(master)
    require(
        not cut.get("master_sha256") or cut["master_sha256"] == digest,
        "母版版本变化，请重新核对剪点",
    )
    audio, openings, body, subtitles = build_timeline(cut, edl, cues, video)
    total = body[-1]["end_frame"]
    print(
        f"{plan['experiment']} · {len(openings)} 版 · {total} 帧 / {fps} fps · {total / fps:.3f}s"
    )
    for name, s in openings.items():
        print(f"{name} · {s['shot_id']} + {' → '.join(b['shot_id'] for b in body)}")
    if not cues:
        print("未提供 SRT，需人工检查对白边界。")
    if not out:
        print("仅检查。加 --out <新目录> 导出。")
        return
    require(not out.exists(), f"{out} 已存在，请指定新的输出目录")
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out.parent) as folder:
        tmp = Path(folder)
        result = tmp / "result"
        result.mkdir()
        with (result / "releases.csv").open("w", encoding="utf-8-sig", newline="") as sheet:
            release_sheet(plan, sheet)
        encode(master, video, fps, audio, openings, body, tmp)
        common = None
        seen_hooks = set()
        for name, seg in openings.items():
            hook_hash, body_hash, audio_hash = verify(
                result / f"{name}.mp4", fps, total, cut["hook_frames"]
            )
            require(hook_hash not in seen_hooks, f"{name} 开场画面与其他版本重复")
            seen_hooks.add(hook_hash)
            require(
                common is None or common == (body_hash, audio_hash),
                f"{name} 正片或声音与其他版本不一致",
            )
            common = body_hash, audio_hash
            timeline = {
                "experiment": plan["experiment"],
                "variant": name,
                "master_sha256": digest,
                "fps": fps,
                "frames": total,
                "duration_s": round(total / fps, 3),
                "hook_audio": audio,
                "segments": [seg, *body],
                "hook_sha256": hook_hash,
                "body_sha256": body_hash,
                "audio_sha256": audio_hash,
            }
            (result / f"{name}.edl.json").write_text(
                json.dumps(timeline, ensure_ascii=False, indent=2) + "\n"
            )
            if subtitles:
                (result / f"{name}.srt").write_text(subtitles, encoding="utf-8")
        result.rename(out)
    print(f"通过解码与一致性检查 · {out}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("plan", type=Path)
    parser.add_argument("--out", type=Path, help="新建输出目录，省略时只检查")
    args = parser.parse_args()
    try:
        render(args.plan.resolve(), args.out)
    except (OSError, KeyError, ValueError, TypeError, subprocess.CalledProcessError) as exc:
        sys.exit(f"试剪失败 · {exc}")
