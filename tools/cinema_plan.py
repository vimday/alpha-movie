"""Check a frame board and split it into camera takes and local work. Never submits."""

import argparse
import itertools
import json
from collections import defaultdict
from hashlib import sha256
from pathlib import Path

if __package__:
    from .cinema_rehearsal import rehearsal, verify_panels
    from .flow_rates import cost
else:
    from cinema_rehearsal import rehearsal, verify_panels
    from flow_rates import cost


MODEL = "omni-1.2-flash"
RESOLUTION = "720p"
PAID = {"gflow", "hybrid"}


def round_budget(spent, pending, cap, confirm_at=None):
    """Use the submitted ceiling, not the rate card. Pending excludes this cap."""
    if any(type(n) is not int or n < 0 for n in (spent, pending, cap)):
        raise ValueError("实耗、未结预留和本次上限必须是非负整数")
    if confirm_at is not None and (type(confirm_at) is not int or confirm_at <= 0):
        raise ValueError("确认阈值必须是正整数")
    total = spent + pending + cap
    return {
        "spent": spent,
        "pending": pending,
        "cap": cap,
        "total": total,
        "confirm_at": confirm_at,
        "needs_confirmation": cap > 0 and (confirm_at is None or total >= confirm_at),
    }


def selected_stills(show, board, layer="stills"):
    """Review replacements use the same shot IDs without overwriting the old contact sheets."""
    manifest = board["production"].get(layer)
    if not manifest:
        return {}
    source = show / manifest
    data = json.loads(source.read_text(encoding="utf-8"))
    known = {shot["id"]: shot for shot in board["shots"]}
    frames = {}
    for sheet in data["sheets"]:
        path = source.parent / sheet["file"]
        if sha256(path.read_bytes()).hexdigest() != sheet["sha256"]:
            raise ValueError(f"Changed contact sheet: {path}")
        for name, rect in sheet["crops"].items():
            if name not in known or name in frames:
                raise ValueError(f"Unexpected or duplicate selected still: {name}")
            if (
                len(rect) != 4
                or any(type(n) is not int or n < 0 for n in rect)
                or min(rect[2:]) == 0
            ):
                raise ValueError(f"{name}: invalid crop rectangle")
            frames[name] = (path, rect)
    if layer == "costume_stills":
        # A recast must not replace a different actor in the same frame.
        fades = data["fade_x_1280"]
        if not fades.keys() <= frames.keys():
            raise ValueError("Costume transition outside the selected stills")
        for key in frames:
            looks = known[key]["production"]["looks"]
            if data["look"] not in looks:
                raise ValueError(f"{key}: missing costume look {data['look']}")
            if len(looks) > 1 and key not in fades:
                raise ValueError(f"{key}: no protected area for other actors")
            if key in fades:
                a, b = fades[key]
                if type(a) is not int or type(b) is not int or not 0 < a < b < 1280:
                    raise ValueError(f"{key}: invalid costume transition")
    return frames


def check_links(board, by_id):
    """Compare explicit story states. A matching plan cannot certify photographed continuity."""
    design = board["production"]
    for link in design.get("matches", []):
        ids = link["shots"]
        values = []
        for name in ids:
            item = by_id[name]["production"]
            if link["field"] == "looks":
                matches = [
                    code for code in item["looks"] if design["looks"][code][0] == link["role"]
                ]
                if len(matches) != 1:
                    raise ValueError(f"{name}: expected one look for {link['role']}")
                values.append(matches[0])
            elif link["field"] == "setup":
                values.append(item["setup"])
            else:
                raise ValueError(f"Unknown match field {link['field']}")
        if len(values) < 2 or len(set(values)) != 1:
            raise ValueError(f"{ids}: {link['field']} discontinuity {values}")
    clocks = board.get("clocks", {})
    for first, last, minutes in clocks.get("differences", []):
        dials = clocks["minutes"]
        if first not in by_id or last not in by_id or dials[last] - dials[first] != minutes:
            raise ValueError(f"{first} → {last}: expected {minutes} minutes")


def plan(board, selected=None):
    """A selection expands to complete takes, including adjacent shots with the same unit."""
    design = board["production"]
    by_id = {s["id"]: s for s in board["shots"]}
    if len(by_id) != len(board["shots"]):
        raise ValueError("Duplicate shot ID")
    if selected is not None and (not selected or set(selected) - by_id.keys()):
        raise ValueError(f"Unknown or empty shot selection: {selected}")
    groups = defaultdict(list)
    for shot in board["shots"]:
        name, spec = shot["id"], shot["production"]
        route = spec["route"]
        if spec["setup"] not in design["setups"] or route not in PAID | {
            "local",
            "reuse",
        }:
            raise ValueError(f"{name}: unknown setup or route")
        roles = [design["looks"][key][0] for key in spec["looks"]]
        if len(set(roles)) != len(roles) or not set(roles) <= board["cast"].keys():
            raise ValueError(f"{name}: conflicting or unknown characters")
        if shot["speaker"] and (
            shot["speaker"] not in board["cast"]
            or shot["record"] not in {"同期", "独录"}
            or (shot["record"] == "同期" and shot["speaker"] not in roles)
        ):
            raise ValueError(f"{name}: check speaker visibility and recording mode")
        if not shot["video_prompt"].startswith(shot["action"]):
            raise ValueError(f"{name}: rehearsal action differs from camera action")
        if not shot["action"].strip() or (route != "gflow" and not spec.get("post", "").strip()):
            raise ValueError(f"{name}: missing action or local work")
        if route == "reuse" and (
            not spec.get("source") or type(spec.get("in_frame")) is not int or spec["in_frame"] < 0
        ):
            raise ValueError(f"{name}: reused shots need source and in_frame")
        seconds = shot["gen_duration_s"]
        if type(seconds) is not int or not (3 <= seconds <= 15 if route in PAID else seconds == 0):
            raise ValueError(f"{name}: invalid generation length for {route}")
        unit = spec.get("unit", name)
        if not isinstance(unit, str) or not unit.strip():
            raise ValueError(f"{name}: invalid unit")
        groups[unit].append(shot)
    bad_frames = set(design.get("first_frames", {})) - {
        key for key, shots in groups.items() if shots[0]["production"]["route"] in PAID
    }
    if bad_frames:
        raise ValueError(f"首帧必须对应生成单元 {sorted(bad_frames)}")
    check_links(board, by_id)

    rows = []
    for unit, shots in groups.items():
        first = shots[0]
        spec = first["production"]
        names = [s["id"] for s in shots]
        route = spec["route"]
        seconds = first["gen_duration_s"]
        for a, b in itertools.pairwise(shots):
            if (
                route not in PAID
                or a["edit"]["end_frame"] != b["edit"]["start_frame"]
                or seconds != b["gen_duration_s"]
                or any(spec[k] != b["production"][k] for k in ("route", "setup", "looks"))
            ):
                raise ValueError(f"{unit}: conflicting or non-contiguous shared take {names}")
        first_frame = first["edit"]["start_frame"]
        end_frame = shots[-1]["edit"]["end_frame"]
        for shot in shots:
            if shot.get("record") == "同期":
                a, b = shot["voice"]
                first_frame, end_frame = min(first_frame, a), max(end_frame, b)
        if seconds and seconds * board["fps"] < end_frame - first_frame:
            raise ValueError(f"{unit}: take too short for picture and sync dialogue")
        if selected is not None and not set(selected).intersection(names):
            continue
        row = {
            "unit": unit,
            "shots": names,
            "route": route,
            "seconds": seconds,
            "credits": cost(MODEL, RESOLUTION, seconds) if seconds else 0,
            "setup": design["setups"][spec["setup"]],
            "looks": [design["looks"][key] for key in spec["looks"]],
            "post": [s["production"]["post"] for s in shots if s["production"].get("post")],
        }
        if route == "reuse":
            start = spec["in_frame"]
            row.update(source=spec["source"], frames=[start, start + first["edit"]["frames"]])
        # Never give the image model a listener's off-screen dialogue or typesetting brief.
        row["independent_audio"] = [
            [s["speaker"], s["zh_sub"], s["voice"]] for s in shots if s.get("record") == "独录"
        ]
        if seconds:
            actions = [
                s["action"]
                + (
                    f" 只让{s['speaker']}同期说「{s['zh_sub']}」，其余人闭口。"
                    if s.get("record") == "同期"
                    else ""
                )
                for s in shots
            ]
            if not any(s.get("record") == "同期" for s in shots):
                actions.append(
                    "人物闭口，保留现场声。" if spec["looks"] else "无人声，保留现场声。"
                )
            row["motion"] = (
                "".join(actions) + "保持外观和光色，实时连续动作。无字幕，没有背景音乐。"
            )
        rows.append(row)
    return {
        "model": MODEL,
        "resolution": RESOLUTION,
        "estimated_credits": sum(row["credits"] for row in rows),
        "takes": sum(row["route"] in PAID for row in rows),
        "units": rows,
    }


def checked_plan(path, board, selected=None):
    """Validate script, continuity references and selections before exporting a plan."""
    show = path.parent
    if "production" not in board:
        raise ValueError("缺少 production 制作分工。精简分镜请用 tools/sb2gflow.py")
    rehearsal(board, (show / board["source"]).read_text(encoding="utf-8"))
    if folder := board["production"].get("panels"):
        verify_panels(show, show / folder, board)
    selected_stills(show, board)
    selected_stills(show, board, "costume_stills")
    return plan(board, selected)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("board", type=Path)
    parser.add_argument("--shots", help="comma-separated shot IDs")
    parser.add_argument(
        "--round-credits",
        type=int,
        nargs=3,
        metavar=("SPENT", "PENDING", "CAP"),
        help="核对本轮实耗、此前未结预留和本次合计上限",
    )
    parser.add_argument(
        "--confirm-at",
        type=int,
        help="累计到达此值时提示确认。未指定时，所有付费操作均提示确认",
    )
    parser.add_argument(
        "--json", action="store_true", help="include direction, roles, audio and post"
    )
    args = parser.parse_args()
    try:
        if args.confirm_at is not None and args.round_credits is None:
            parser.error("--confirm-at 需要 --round-credits")
        board = json.loads(args.board.read_text(encoding="utf-8"))
        selected = [s.strip() for s in args.shots.split(",")] if args.shots is not None else None
        result = checked_plan(args.board, board, selected)
        if args.round_credits is not None:
            budget = round_budget(*args.round_credits, confirm_at=args.confirm_at)
            if result["takes"] and not budget["cap"]:
                raise ValueError("付费取材须填写本次合计上限")
            result["round_budget"] = budget
    except (KeyError, TypeError, ValueError, OSError, IndexError) as exc:
        parser.error(str(exc))
    if args.json:
        print(json.dumps(result, indent=2, ensure_ascii=False))
        return
    for row in result["units"]:
        print(
            f"{row['unit']:10} {row['route']:7} {row['seconds']:2}s {row['credits']:3} 点  {' / '.join(row['post'])}"
        )
    print(
        f"{MODEL} {RESOLUTION} · {result['takes']} 条 · 单轮估算 {result['estimated_credits']} 点"
    )
    if budget := result.get("round_budget"):
        decision = "提交前需确认" if budget["needs_confirmation"] else "本次未触发阈值"
        print(
            f"本轮 {budget['spent']} + {budget['pending']} + {budget['cap']} = "
            f"{budget['total']} 点 · {decision} · 预算提示不授予执行权限"
        )
    print("不含重拍、另录和升清。仅核对分工与估算，未检查素材可用性，未预留、提交或扣费。")


if __name__ == "__main__":
    main()
