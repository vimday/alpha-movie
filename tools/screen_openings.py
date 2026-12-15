#!/usr/bin/env python3
"""Blind, local-first opening test for a letterboxed, captioned rehearsal master."""

import argparse
import base64
import json
import re
import subprocess
import tempfile
from collections import Counter
from fractions import Fraction
from pathlib import Path

from audience import require
from hook_media import probe, run, sha256, verify

TEMPLATE = Path(__file__).resolve().parents[1] / "templates/audience/screening.html"


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


def check(path):
    plan = load(path)
    master = path.parent / plan["master"]
    board_path = path.parent / plan["board"]
    require(sha256(master) == plan["master_sha256"], "母版已变，请复核后重定实验")
    require(sha256(board_path) == plan["board_sha256"], "分镜已变，请复核后重定实验")
    board = load(board_path)
    fps, total = board["fps"], board["total_frames"]
    video, audio = probe(master)
    require(
        type(fps) is int
        and fps > 0
        and int(video["nb_frames"]) == total
        and Fraction(video["avg_frame_rate"]) == Fraction(video["r_frame_rate"]) == fps
        and abs(float(audio["duration"]) - total / fps) < 1 / fps,
        "音画与分镜时长不符",
    )
    shots = {s["id"]: s["edit"] for s in board["shots"]}
    first = board["shots"][0]
    length = first["edit"]["frames"]
    end = shots[plan["first_scene_end"]]["end_frame"]
    matte = plan["matte"]
    require(
        type(matte) is int and 0 < matte * 2 < video["height"] and matte % 2 == 0,
        "遮幅须为偶数像素",
    )
    require(0 < length < end < total and first["edit"]["start_frame"] == 0, "停点越界")
    for s in board["shots"]:
        if s.get("voice"):
            a, b = s["voice"]
            require(not any(a < t < b for t in (length, end)), "停点切断对白 " + s["id"])
    variants = plan["variants"]
    require(
        plan["variable"] == "visual_hook"
        and len(variants) >= 2
        and variants[plan["control"]]["shot"] == first["id"],
        "对照须为原首镜",
    )
    starts = {}
    for key, spec in variants.items():
        require(re.fullmatch("[A-Z][A-Z0-9]*", key), "版本号限大写英数字")
        edit = shots[spec["shot"]]
        start = edit["start_frame"]
        require(0 <= start < start + length <= edit["end_frame"] <= total, "首镜素材太短 " + key)
        require(start not in starts.values(), "首镜重复")
        starts[key] = start
    return plan, master, fps, length, end, total, starts


def part(master, output, fps, start, stop, *, opening=None, matte=None):
    # Keep the first shot's sound and both caption bars. Change only its active picture.
    inputs = ["-ss", f"{start / fps:.9f}", "-i", str(master)]
    if opening is not None:
        inputs += ["-ss", f"{opening / fps:.9f}", "-i", str(master)]
        visual = (
            f"[1:v]crop=iw:ih-{matte * 2}:0:{matte},setpts=PTS-STARTPTS[p];"
            f"[0:v]setpts=PTS-STARTPTS[base];[base][p]overlay=0:{matte}:shortest=1,"
        )
    else:
        visual = "[0:v]"
    run(
        *inputs,
        "-filter_complex",
        visual + "scale=1280:720:flags=lanczos,setsar=1[v]",
        "-map",
        "[v]",
        "-map",
        "0:a:0",
        "-map_metadata",
        "-1",
        "-map_chapters",
        "-1",
        "-t",
        f"{(stop - start) / fps:.9f}",
        "-c:v",
        "libx264",
        "-tune",
        "stillimage",
        "-preset",
        "veryfast",
        "-crf",
        "16",
        "-pix_fmt",
        "yuv420p",
        "-video_track_timescale",
        str(fps * 1000),
        "-c:a",
        "aac",
        "-b:a",
        "192k",
        "-movflags",
        "+faststart",
        str(output),
    )
    video, audio = probe(output)
    require(
        int(video["nb_frames"]) == stop - start
        and abs(float(audio["duration"]) - (stop - start) / fps) < 1 / fps,
        "分段时长错误 " + output.name,
    )


def join(work, files, master, target):
    # Play-through copies use a single uninterrupted AAC stream, including the opening.
    playlist = work / "parts.txt"
    playlist.write_text("".join(f"file {f.name}\n" for f in files))
    run(
        "-f",
        "concat",
        "-i",
        str(playlist),
        "-i",
        str(master),
        "-map",
        "0:v:0",
        "-map",
        "1:a:0",
        "-map_metadata",
        "-1",
        "-map_chapters",
        "-1",
        "-c",
        "copy",
        "-movflags",
        "+faststart",
        str(target),
    )


def sound_hash(path):
    return (
        subprocess.check_output(
            [
                "ffmpeg",
                "-v",
                "error",
                "-xerror",
                "-i",
                str(path),
                "-map",
                "0:a:0",
                "-f",
                "hash",
                "-",
            ],
            text=True,
        )
        .strip()
        .split("=")[1]
    )


def build(path, out):
    plan, master, fps, length, end, total, starts = check(path)
    print(
        f"{plan['experiment']} · {len(starts)} 版 · 停点 {length / fps:g}s / {end / fps:g}s · {total / fps:g}s"
    )
    if not out:
        return
    require(not out.exists(), f"保留原有目录，请指定新路径 · {out}")
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out.parent) as tmp:
        work = Path(tmp)
        result = work / "result"
        result.mkdir()
        heads = {k: work / f"head-{k}.mp4" for k in starts}
        scene, rest = work / "scene.mp4", work / "rest.mp4"
        for key, source in starts.items():
            part(master, heads[key], fps, 0, length, opening=source, matte=plan["matte"])
        require(len({sound_hash(f) for f in heads.values()}) == 1, "首镜声音不一致")
        part(master, scene, fps, length, end)
        part(master, rest, fps, end, total)
        hashes = {}
        for key, head in heads.items():
            movie = result / (key + ".mp4")
            join(work, [head, scene, rest], master, movie)
            hook, body, audio = verify(movie, fps, total, length)
            hashes[key] = {"hook": hook, "body": body, "audio": audio, "file": sha256(movie)}
        require(len({h["hook"] for h in hashes.values()}) == len(hashes), "首镜画面相同")
        require(
            len({(h["body"], h["audio"]) for h in hashes.values()}) == 1, "共用画面或声音不一致"
        )
        require(hashes[plan["control"]]["audio"] == sound_hash(master), "连看版声音与母版不一致")
        pack(plan, path, result, heads, scene, rest, hashes, fps, length, end, total)
        result.rename(out)
    print(out)


def pack(plan, path, result, heads, scene, rest, hashes, fps, length, end, total):
    def media(file):
        return base64.b64encode(file.read_bytes()).decode("ascii")

    data = {
        "experiment": plan["experiment"],
        "revision": sha256(path),
        "heads": {k: media(f) for k, f in heads.items()},
        "scene": media(scene),
        "rest": media(rest),
    }
    html = TEMPLATE.read_text(encoding="utf-8")
    require(html.count("__PACK__") == 1, "模板缺少素材占位符")
    payload = json.dumps(data).replace("<", r"\u003c")
    (result / "screening.html").write_text(html.replace("__PACK__", payload), encoding="utf-8")
    qc = {
        "experiment": plan["experiment"],
        "revision": data["revision"],
        "source": plan["master_sha256"],
        "fps": fps,
        "frames": total,
        "stops": [length, end],
        "decoded": hashes,
    }
    (result / "qc.json").write_text(json.dumps(qc, indent=2) + "\n")


def review(path, folder):
    """Summarize each first exposure once, including viewers who stopped early."""
    plan, revision = load(path), sha256(path)
    require(folder.is_dir(), "请指定匿名答卷目录")
    counts = {k: Counter() for k in plan["variants"]}
    seen, records = {}, []
    excluded = Counter()
    for file in sorted(folder.glob("screening-*.json")):
        r = load(file)
        require(isinstance(r, dict), f"{file.name} 答卷格式无效")
        if r.get("experiment") != plan["experiment"] or r.get("revision") != revision:
            excluded["其他实验或版本"] += 1
            continue
        uid, key, n, ans = r["id"], r["variant"], r["stages"], r["answers"]
        require(
            isinstance(uid, str)
            and uid
            and key in counts
            and type(n) is int
            and 1 <= n <= 3
            and type(r["known"]) is bool
            and isinstance(ans, dict),
            f"{file.name} 答卷数据无效",
        )
        fields = ("first", "request", "ending")[:n]
        require(
            ans.get("interest") in ("yes", "no", "unsure")
            and all(isinstance(ans.get(k), str) and ans[k].strip() for k in fields)
            and all(isinstance(v, str) for v in ans.values()),
            f"{file.name} 必答项缺失",
        )
        if uid in seen:
            require(r == seen[uid], f"{file.name} 同一答卷出现不同内容")
            excluded["重复文件"] += 1
            continue
        seen[uid] = r
        if r["known"]:
            excluded["已看过或读过剧本"] += 1
            continue
        tally = counts[key]
        tally[ans["interest"]] += 1
        tally["first"] += 1
        tally["scene"] += int(n >= 2)
        tally["full"] += int(n == 3)
        records.append({"variant": key, "stages": n, "answers": ans})
    keys = ("first", "yes", "unsure", "no", "scene", "full")
    return {
        "experiment": plan["experiment"],
        "excluded": dict(excluded),
        "counts": {v: {k: tally[k] for k in keys} for v, tally in counts.items()},
        "below_pilot": [k for k, t in counts.items() if t["first"] < plan["pilot_per_variant"]],
        "responses": records,
    }


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("plan", type=Path)
    mode = cli.add_mutually_exclusive_group()
    mode.add_argument("--out", type=Path, help="新目录。省略时只核对剪点和母版")
    mode.add_argument("--review", type=Path, help="仅汇总目录中的 screening-*.json 答卷")
    args = cli.parse_args()
    try:
        if args.review:
            print(json.dumps(review(args.plan, args.review), ensure_ascii=False, indent=2))
        else:
            build(args.plan.resolve(), args.out)
    except (
        OSError,
        KeyError,
        IndexError,
        TypeError,
        ValueError,
        subprocess.CalledProcessError,
    ) as exc:
        cli.error(str(exc))
