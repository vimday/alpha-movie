#!/usr/bin/env python3
"""Offline reference selection and paired release reviews for Alpha Movie."""

import argparse
import csv
import json
import math
import sys
from collections import Counter, defaultdict
from datetime import date, timedelta
from pathlib import Path
from statistics import median
from urllib.parse import urlsplit

TAGS = ("hook", "format", "angle")
VARIABLES = ("title", "visual_hook", "spoken_hook", "text_hook", "format", "angle")
METRICS = {"held_3s": "3 秒留存", "completed": "完播", "shares": "分享", "saves": "收藏"}
DISTRIBUTION = ("organic", "paid", "boosted", "unknown")
REFERENCE = "platform,niche,creator,followers,published,url,distribution,views,hook,format,angle"
RELEASE = "experiment,round,variant,platform,account,published,url,distribution,window_hours,views"


def require(ok, message):
    if not ok:
        raise ValueError(message)


def integer(value, field):
    require(value.isascii() and value.isdecimal(), f"{field} 应为非负整数，收到 {value!r}")
    return int(value)


def rows(path, headers, *, allow_drafts=False):
    seen = set()
    with path.open(encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f, strict=True)
        fields = reader.fieldnames or []
        missing = set(headers.split(",")) - set(fields)
        require(not missing, f"{path} 缺列 {sorted(missing)}")
        require(len(fields) == len(set(fields)), f"{path} 表头重复")
        for row in reader:
            where = f"{path}:{reader.line_num}"
            require(None not in row and None not in row.values(), f"{where} 列数与表头不符")
            row = {k: v.strip() for k, v in row.items()}
            if allow_drafts and not any(
                row.get(k) for k in ("published", "url", "views", *METRICS)
            ):
                continue
            link = row["url"]
            parsed = urlsplit(link)
            require(
                parsed.scheme in ("https", "http")
                and parsed.hostname
                and not any(c.isspace() or c in '<>"' for c in link),
                f"{where} 无效作品链接",
            )
            key = parsed._replace(fragment="").geturl().rstrip("/")
            require(key not in seen, f"{where} 作品链接重复 {link}")
            seen.add(key)
            require(
                row["distribution"] in DISTRIBUTION, f"{where} 未知投放状态，请用 {DISTRIBUTION}"
            )
            require(row["platform"], f"{where} 缺平台")
            row["published"] = date.fromisoformat(row["published"]).isoformat()
            yield row


def scout(path, *, platform, niche, as_of, days=30, min_posts=5, max_followers=20000, multiple=10):
    require(
        days > 0
        and min_posts >= 2
        and max_followers > 0
        and math.isfinite(multiple)
        and multiple > 1,
        "检查窗口、最小样本、粉丝上限和倍数",
    )
    start = as_of - timedelta(days=days - 1)
    groups = defaultdict(list)
    excluded = Counter()
    trends = Counter()
    for r in rows(path, REFERENCE):
        if (
            r["platform"] != platform
            or not start.isoformat() <= r["published"] <= as_of.isoformat()
        ):
            excluded["其他平台或窗口外"] += 1
            continue
        if r["distribution"] != "organic":
            excluded[r["distribution"]] += 1
            continue
        if not r["creator"] or not r["views"] or not r["followers"]:
            excluded["缺账号、播放或粉丝数"] += 1
            continue
        if integer(r["followers"], "followers") >= max_followers:
            excluded["达到粉丝上限"] += 1
            continue
        r["views"] = integer(r["views"], "views")
        groups[r["creator"]].append(r)
        if r["niche"] == niche and r.get("trend") and r.get("stage") in ("fresh", "rising"):
            trends[r["trend"], r["stage"]] += 1

    # A creator's whole eligible batch is the baseline, even for a niche-specific search.
    hits, skipped = [], []
    for creator, batch in sorted(groups.items()):
        if not any(p["niche"] == niche for p in batch):
            continue
        base = median(p["views"] for p in batch)
        if len(batch) < min_posts or base == 0:
            skipped.append(
                {
                    "creator": creator,
                    "posts": len(batch),
                    "reason": "样本不足" if len(batch) < min_posts else "中位数为零",
                }
            )
            continue
        for p in batch:
            if p["niche"] == niche and p["views"] >= multiple * base:
                hits.append(
                    {**p, "median": base, "posts": len(batch), "multiple": p["views"] / base}
                )

    counts = Counter(p["creator"] for p in hits)
    hits.sort(key=lambda p: (-counts[p["creator"]], -p["multiple"], p["url"]))
    patterns, index = [], defaultdict(list)
    for p in hits:
        p["creator_hits"] = counts[p["creator"]]
        for tag in TAGS:
            if p[tag]:
                index[tag, p[tag]].append(p)
    for (tag, label), members in index.items():
        if len(members) >= 2:
            patterns.append(
                {
                    "field": tag,
                    "label": label,
                    "hits": len(members),
                    "creators": len({p["creator"] for p in members}),
                    "urls": [p["url"] for p in members],
                }
            )
    patterns.sort(key=lambda p: (-p["creators"], -p["hits"], TAGS.index(p["field"]), p["label"]))

    # Prefer examples of the best-supported pattern, then other accounts before repeats.
    top = patterns[0] if patterns else None
    ordered = sorted(hits, key=lambda p: bool(top and p[top["field"]] != top["label"]))
    first = {}
    for p in ordered:
        first.setdefault(p["creator"], p["url"])
    picks = list(dict.fromkeys([*first.values(), *(p["url"] for p in ordered)]))[:3]
    return {
        "platform": platform,
        "niche": niche,
        "start": str(start),
        "end": str(as_of),
        "min_posts": min_posts,
        "max_followers": max_followers,
        "multiple": multiple,
        "excluded": dict(excluded),
        "skipped": skipped,
        "hits": hits,
        "patterns": patterns,
        "picks": picks,
        "trends": [
            {"label": k, "stage": stage, "posts": n} for (k, stage), n in sorted(trends.items())
        ],
    }


def cell(value):
    return (
        str(value).replace("|", r"\|").replace("\n", " ").replace("<", "&lt;").replace(">", "&gt;")
    )


def scout_md(data):
    print("# 选题参考 · {platform} / {niche}\n".format(**data))
    print(
        "{start} 至 {end}，粉丝 < {max_followers}，每位创作者至少 {min_posts} 条自然流量作品，"
        "门槛 ≥ {multiple:g}× 本人中位数。".format(**data)
    )
    print(
        f"\n找到 {len(data['hits'])} 条，优先看片 {len(data['picks'])}/3。空缺保留，未标注的特征不参与归类。"
    )
    print(
        "\n| 看片顺序 | 作者 / 命中数 | 作品 | 播放 | 中位数 (样本) | 倍数 | 开场 | 形式 | 角度 |"
    )
    print("|---|---|---|---:|---:|---:|---|---|---|")
    for p in data["hits"]:
        i = data["picks"].index(p["url"]) + 1 if p["url"] in data["picks"] else ""
        tags = " | ".join(cell(p[t]) or "待拆" for t in TAGS)
        print(
            f"| {i} | {cell(p['creator'])} / {p['creator_hits']} | [{p['published']}](<{p['url']}>) "
            f"| {p['views']:,} | {p['median']:,} ({p['posts']}) | {p['multiple']:.2f}× | {tags} |"
        )
    print("\n## 重复特征（按独立作者数、作品数排序）\n")
    for p in data["patterns"]:
        print(f"- {p['field']} · {cell(p['label'])}，{p['creators']} 位作者 / {p['hits']} 条")
    if not data["patterns"]:
        print("尚无重复特征。")
    print("\n## 来源标注的新兴及上升趋势\n")
    for trend in data["trends"]:
        print(f"- {cell(trend['label'])} · {trend['stage']}，样本 {trend['posts']} 条")
    if not data["trends"]:
        print("没有可核实的趋势标签。")
    print("\n## 排除明细\n")
    for key, n in data["excluded"].items():
        print(f"- {key}，{n} 条")
    for p in data["skipped"]:
        print(f"- {cell(p['creator'])}，{p['posts']} 条，{p['reason']}")
    if not data["excluded"] and not data["skipped"]:
        print("无。")


def read_plan(path):
    plan = json.loads(path.read_text(encoding="utf-8"))
    require(isinstance(plan, dict), "计划应为 JSON 对象")
    for key in ("experiment", "platform", "hypothesis", "variable", "control", "metric"):
        require(isinstance(plan.get(key), str) and plan[key].strip(), f"计划缺少 {key}")
    for key in ("min_views", "window_hours"):
        require(type(plan.get(key)) is int and plan[key] > 0, f"{key} 应为正整数")
    require(plan["metric"] in METRICS, f"主指标应为 {list(METRICS)} 之一")
    var, variants, fixed = plan["variable"], plan["variants"], plan["fixed"]
    require(
        var in VARIABLES and isinstance(fixed, dict) and var not in fixed, "检查 variable 和 fixed"
    )
    require(var == "visual_hook" or "cut" not in plan, "只有 visual_hook 实验可以配置开场试剪 cut")
    require(
        all(isinstance(fixed.get(k), str) and fixed[k].strip() for k in VARIABLES if k != var),
        f"请在 fixed 中锁定 {var} 以外的所有变量",
    )
    require(
        isinstance(variants, dict) and len(variants) >= 2 and plan["control"] in variants,
        "请提供至少两版并指定对照版",
    )
    require(
        all(
            k.isascii() and k.isalnum() and isinstance(v, str) and v.strip()
            for k, v in variants.items()
        ),
        "版本号用英数字，每版只填写一个变量值",
    )
    require(len({k.lower() for k in variants}) == len(variants), "版本号不能只靠大小写区分")
    require(len({v.strip() for v in variants.values()}) == len(variants), "各版实验变量必须不同")
    return plan


def release_sheet(plan, file):
    fields = RELEASE.split(",") + list(METRICS)
    writer = csv.DictWriter(file, fieldnames=fields, lineterminator="\n")
    writer.writeheader()
    for variant in plan["variants"]:
        writer.writerow(
            {
                "experiment": plan["experiment"],
                "round": "01",
                "variant": variant,
                "platform": plan["platform"],
            }
        )


def review(plan, path):
    rounds = defaultdict(dict)
    account = None
    metric = plan["metric"]
    for row in rows(path, RELEASE + "," + metric, allow_drafts=True):
        rnd, variant = row["round"], row["variant"]
        require(
            row["experiment"] == plan["experiment"] and row["platform"] == plan["platform"],
            "实验编号或平台与计划不一致",
        )
        account = account or row["account"]
        require(account and row["account"] == account, "同一实验须使用同一发布账号")
        require(rnd and variant in plan["variants"], f"缺轮次或未知版本 {rnd}/{variant}")
        require(variant not in rounds[rnd], f"{rnd}/{variant} 重复，每条作品只取预定窗口")
        views = integer(row["views"], "views")
        values = {k: integer(row[k], k) for k in METRICS if row.get(k)}
        for k in ("held_3s", "completed"):
            require(values.get(k, 0) <= views, f"{rnd}/{variant} 的 {k} 超过播放量")
        reasons = []
        if row["distribution"] != "organic":
            reasons.append(row["distribution"])
        if integer(row["window_hours"], "window_hours") != plan["window_hours"]:
            reasons.append("观察时长不同")
        if views < plan["min_views"]:
            reasons.append("播放不足")
        if metric not in values:
            reasons.append("缺主指标")
        rates = {k: 100 * v / views for k, v in values.items()} if views else {}
        rounds[rnd][variant] = {
            "url": row["url"],
            "published": row["published"],
            "views": views,
            "rates": rates,
            "reasons": reasons,
        }

    deltas = {v: [] for v in plan["variants"] if v != plan["control"]}
    results = []
    for rnd, entries in sorted(rounds.items()):
        missing = sorted(plan["variants"].keys() - entries.keys())
        comparable = not missing and not any(e["reasons"] for e in entries.values())
        if comparable:
            base = entries[plan["control"]]["rates"][metric]
            for v, series in deltas.items():
                delta = entries[v]["rates"][metric] - base
                entries[v]["delta_pp"] = delta
                series.append(delta)
        results.append(
            {"round": rnd, "missing": missing, "comparable": comparable, "entries": entries}
        )
    summary = {}
    for v, series in deltas.items():
        if len(series) < 2:
            action = "补齐可比轮次再判断"
        elif min(series) > 0:
            action = "保留该改动，在新片复验"
        elif max(series) < 0:
            action = "保留对照，另试一个改动"
        else:
            action = "方向不一致或持平，检查受众与发布时间后复测"
        summary[v] = {
            "pairs": len(series),
            "median_pp": median(series) if series else None,
            "wins": sum(x > 0 for x in series),
            "action": action,
        }
    return {
        "experiment": plan["experiment"],
        "account": account,
        "platform": plan["platform"],
        "variable": plan["variable"],
        "control": plan["control"],
        "metric": metric,
        "rounds": results,
        "summary": summary,
    }


def review_md(plan, data):
    print(f"# 发布复盘 · {plan['experiment']} / {plan['platform']}\n")
    print(f"{plan['hypothesis']}\n")
    print(
        f"只改 {plan['variable']}，对照 {plan['control']}（{plan['variants'][plan['control']]}），"
        f"发布后 {plan['window_hours']} 小时比较「{METRICS[data['metric']]}率」。"
        f"每版至少 {plan['min_views']} 次播放。"
    )
    if not data["rounds"]:
        print("\n尚无发布记录。")
        return
    print("\n| 轮次 | 版本 | 发布 | 播放 | 3 秒留存 | 完播 | 分享 | 收藏 | 主指标差值或排除原因 |")
    print("|---|---|---|---:|---:|---:|---:|---:|---|")
    for rnd in data["rounds"]:
        for v in plan["variants"]:
            prefix = f"| {cell(rnd['round'])} | {v} |"
            if v in rnd["missing"]:
                print(prefix + " — | — | — | — | — | — | 缺版本 |")
                continue
            e = rnd["entries"][v]
            rates = " | ".join(f"{e['rates'][k]:.2f}%" if k in e["rates"] else "—" for k in METRICS)
            note = "、".join(e["reasons"]) or "整轮暂不比较"
            if rnd["comparable"]:
                note = f"{e['delta_pp']:+.2f} 个百分点" if "delta_pp" in e else "对照"
            print(
                f"{prefix} [{e['published']}](<{e['url']}>) | {e['views']:,} | {rates} | {note} |"
            )
    print("\n## 下一轮\n")
    for v, r in data["summary"].items():
        diff = f"{r['median_pp']:+.2f} 个百分点" if r["pairs"] else "暂无"
        print(
            f"- {v} · {plan['variants'][v]}，领先 {r['wins']}/{r['pairs']} 轮，"
            f"配对差值中位数 {diff}。{r['action']}。"
        )
    print("\n仅供创作取舍。自然发布的分发、时段与受众可能不同，不能据此断言因果。")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    search = commands.add_parser("scout", help="按创作者中位数寻找参考片")
    search.add_argument("path", type=Path)
    search.add_argument("--platform", required=True)
    search.add_argument("--niche", required=True)
    search.add_argument("--as-of", type=date.fromisoformat, default=date.today())
    search.add_argument("--days", type=int, default=30)
    search.add_argument("--min-posts", type=int, default=5)
    search.add_argument("--max-followers", type=int, default=20000, help="不含上限")
    search.add_argument("--multiple", type=float, default=10)
    sheet = commands.add_parser("sheet", help="按计划输出待填的首轮发布记录 CSV")
    sheet.add_argument("plan", type=Path)
    assess = commands.add_parser("review", help="按事先登记的指标配对复盘")
    assess.add_argument("plan", type=Path)
    assess.add_argument("results", type=Path)
    for cmd in (search, assess):
        cmd.add_argument("--json", action="store_true", help="输出 JSON，默认 Markdown")
    args = parser.parse_args()
    try:
        if args.command == "sheet":
            release_sheet(read_plan(args.plan), sys.stdout)
            return
        if args.command == "scout":
            result = scout(
                args.path,
                platform=args.platform,
                niche=args.niche,
                as_of=args.as_of,
                days=args.days,
                min_posts=args.min_posts,
                max_followers=args.max_followers,
                multiple=args.multiple,
            )
            if not args.json:
                scout_md(result)
        else:
            plan = read_plan(args.plan)
            result = review(plan, args.results)
            if not args.json:
                review_md(plan, result)
        if args.json:
            print(json.dumps(result, ensure_ascii=False, indent=2))
    except (ValueError, KeyError, OSError, csv.Error, TypeError, OverflowError) as exc:
        sys.exit(f"输入错误 · {exc}")


if __name__ == "__main__":
    main()
