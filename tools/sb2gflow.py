#!/usr/bin/env python3
"""Print gflow commands and example credit estimates. Never submits any jobs."""

import argparse
import json
import re
import shlex
from pathlib import Path

if __package__:
    from .cinema_plan import checked_plan
    from .flow_rates import cost, upscale_cost
else:
    from cinema_plan import checked_plan
    from flow_rates import cost, upscale_cost


def compose_prompt(shot, sb, with_actor):
    """Build the production prompt. Editing notes stay out of generation."""
    parts = [shot["prompt"], sb.get("suffix_base", sb.get("global_suffix", ""))]
    if sb.get("native_dialogue"):
        visible_lines = [
            cue for cue in shot["edit"].get("dialogue", []) if cue["visibility"] == "visible"
        ]
        if visible_lines:
            parts.append(
                "Use natural synchronized Mandarin dialogue from the visible speaking actor. "
                "Keep other faces silent and use original fictional voices. "
                "Speak the exact lines aloud, as recorded sound only."
            )
            parts.extend(
                f"{cue['speaker']} says: “{cue['line']}” {cue['delivery']}" for cue in visible_lines
            )
        else:
            parts.append("Quiet diegetic room tone. The actors' mouths stay relaxed and still.")
    if shot.get("palette"):
        parts.append(shot["palette"])
    if with_actor and sb.get("suffix_actor"):
        parts.append(sb["suffix_actor"])
    return " ".join(p for p in parts if p)


def camera_units(path, board, selected):
    """One camera command per paid unit. Keep separate audio and post work off the prompt."""
    report = checked_plan(path, board, selected)
    frames = board["production"].get("first_frames", {})
    for row in report["units"]:
        if not row["seconds"]:
            continue
        key = row["unit"]
        looks = [f"{role}，{look}" for role, look in row["looks"]]
        yield {
            "id": key,
            "model": report["model"],
            "gen_duration_s": row["seconds"],
            "prompt": "。".join([row["setup"], *looks, row["motion"]]),
            "mode": "i2v" if key in frames else "t2v",
            "first_frame": frames.get(key),
        }


def simple_units(board, selected):
    seen = set()
    for item in board["shots"]:
        name = item["id"]
        if name in seen:
            raise ValueError(f"重复镜号 {name}")
        seen.add(name)
        if item.get("engine") not in {"gflow", "post"}:
            raise ValueError(f"{name} 需要 engine 字段，取值为 gflow 或 post")
        if item["engine"] == "post" or selected is not None and name not in selected:
            continue
        if not item["prompt"].strip():
            raise ValueError(f"{name} 缺少提示词")
        yield dict(item, prompt=compose_prompt(item, board, item["mode"] == "r2v"))
    if selected is not None and set(selected) - seen:
        raise ValueError(f"未知镜号 {sorted(set(selected) - seen)}")


def build(shot, sb, stage, project, prod_dir):
    defaults = sb.get("defaults", {})
    model = shot["model"]
    version = shot.get("take_version", defaults.get("take_version", "v1"))
    for name in (shot["id"], version):
        if not re.fullmatch(r"[\w-]+", name):
            raise ValueError(f"镜号或版本名只能含字母、数字、下划线和短横线 · {name!r}")
    dur = shot["gen_duration_s"]
    res = "360p" if stage == "previs" else "720p"
    if "production" not in sb:
        dur = max(dur, defaults.get("min_gen_s", 0))
        res = defaults.get(f"{stage}_resolution", res)
    aspect = defaults.get("aspect", sb.get("aspect", "16:9"))
    mode = shot["mode"]
    if mode not in {"t2v", "i2v", "r2v"} or not shot["prompt"].strip():
        raise ValueError(f"{shot['id']} 缺少有效的生成模式或提示词")
    if aspect not in {"16:9", "9:16"} or type(dur) is not int or not 3 <= dur <= 15:
        raise ValueError(f"{shot['id']} 需要有效的画幅与生成秒数")
    credits = cost(model, res, dur)
    cmd = ["gflow", "video", mode]
    paths = []
    if mode == "i2v":
        if not shot.get("first_frame"):
            raise ValueError(f"{shot['id']} 缺少首帧路径")
        paths.append(shot["first_frame"])
        cmd += ["--initial-frame", shot["first_frame"]]
    if mode == "r2v":
        if not shot.get("refs"):
            raise ValueError(f"{shot['id']} 需要参考图")
        for ref in shot["refs"]:
            path = sb["characters"][ref]
            paths.append(path)
            cmd += ["--ref", path]
    missing = [p for p in paths if not (prod_dir / p).is_file()]
    if missing:
        raise ValueError(f"{shot['id']} 缺少输入文件 {missing}")
    cmd += ["--model", model, "--duration", str(dur)]
    if model.startswith("omni-"):
        cmd += ["--resolution", res]
    elif dur not in (4, 6, 8):
        raise ValueError(f"{shot['id']} 请为 Veo 选择 4、6 或 8 秒")
    else:
        res = "default"
    cmd += ["--aspect", aspect, "--count", "1", "--max-credits", str(credits)]
    if project:
        cmd += ["--project", project]
    out = f"renders/{stage}/{shot['id']}_{model}_{res}_{version}.mp4"
    cmd += ["--out-file", out, "--json", "--", shot["prompt"]]
    return shlex.join(cmd), credits, upscale_cost(dur)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("storyboard", type=Path)
    ap.add_argument("--stage", choices=["previs", "final"], required=True)
    ap.add_argument("--shots", help="comma-separated shot ids, default all")
    ap.add_argument("--project", help="Flow project id")
    args = ap.parse_args()
    path = args.storyboard
    selected = [s.strip() for s in args.shots.split(",")] if args.shots is not None else None
    try:
        board = json.loads(path.read_text(encoding="utf-8"))
        units = (
            camera_units(path, board, selected)
            if "production" in board
            else simple_units(board, selected)
        )
        # Validate the entire selection before printing any commands.
        commands = [build(shot, board, args.stage, args.project, path.parent) for shot in units]
    except (KeyError, TypeError, ValueError, OSError, IndexError) as exc:
        ap.error(str(exc))

    print(
        "# Preview only. Review each command and quote before running it from the storyboard directory."
    )
    for cmd, _, _ in commands:
        print(cmd)
    total = sum(row[1] for row in commands)
    print(f"# estimated generation credits: {total}")
    if args.stage == "final":
        upscale = sum(row[2] for row in commands)
        print(f"# optional 4K estimate if available: {upscale}")
        print(f"# estimated total with optional upscale: {total + upscale}")


if __name__ == "__main__":
    main()
