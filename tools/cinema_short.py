# /// script
# requires-python = ">=3.11"
# dependencies = ["pillow>=10.1"]
# ///
"""Edit a 9:16 short from a locked CFR master. All source intervals are half-open.

Run without --out to inspect the edit. Rendering needs Pillow, ffmpeg and
ffprobe. Use --font with a local TrueType/OpenType face or install fonts-noto-cjk
(Chinese) and fonts-dejavu-core (English) on Linux. Nothing is uploaded.

Each shot takes audio [start, end], an optional picture start and one or two
[center_x, center_y, height] views. caption_y is the even top row of its
156px overlay in the 1080x1920 output. Cues [start, end, zh, en] follow audio.
The recipe's source is relative to the recipe, locked by sha256.
"""

from __future__ import annotations

import argparse
import hashlib
import itertools
import json
import subprocess
from fractions import Fraction
from pathlib import Path
from tempfile import TemporaryDirectory

if __package__:
    from .cinema_rehearsal import timestamp
else:
    from cinema_rehearsal import timestamp

FF = ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-xerror", "-y"]
W, H, RATE = 1080, 1920, 48000


def sha256(path):
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def probe_streams(path):
    streams = json.loads(
        subprocess.check_output(["ffprobe", "-v", "error", "-show_streams", "-of", "json", str(path)])
    )["streams"]
    video = next((s for s in streams if s["codec_type"] == "video"), None)
    audio = next((s for s in streams if s["codec_type"] == "audio"), None)
    if not video or not audio or not str(video.get("nb_frames", "")).isdigit():
        raise ValueError("Expected a counted video stream and an audio track")
    fps = Fraction(video["avg_frame_rate"])
    if fps <= 0 or fps != Fraction(video["r_frame_rate"]):
        raise ValueError("Expected constant frame rate video")
    return {
        "width": video["width"],
        "height": video["height"],
        "nb_frames": int(video["nb_frames"]),
        "color_space": video.get("color_space"),
        "color_transfer": video.get("color_transfer"),
        "fps": float(fps),
        "audio_rate": int(audio["sample_rate"]),
        "audio_duration": float(audio["duration"]),
    }


def audit(movie, edit, trc):
    """Decode the complete export, then measure the AAC track and check the end card."""
    if __package__:
        from .dialogue_audio import parse_ebur128_summary
    else:
        from dialogue_audio import parse_ebur128_summary

    stream = probe_streams(movie)
    fps = edit["fps"]
    if (
        stream["nb_frames"] != edit["total_frames"]
        or stream["fps"] != fps
        or abs(stream["audio_duration"] - edit["total_frames"] / fps) > 1 / fps
        or stream["audio_rate"] != RATE
        or (stream["width"], stream["height"]) != (W, H)
        or stream["color_space"] != "bt709"
        or stream["color_transfer"] != trc
    ):
        raise ValueError(f"Rendered media does not match edit: {stream}")
    check = subprocess.run(
        [
            *FF,
            "-loglevel",
            "info",
            "-nostats",
            "-i",
            str(movie),
            "-af",
            "ebur128=peak=true:framelog=verbose",
            "-f",
            "null",
            "-",
        ],
        check=True,
        text=True,
        stderr=subprocess.PIPE,
    )
    loudness = parse_ebur128_summary(check.stderr)
    peak, level = loudness["true_peak_dbfs"], loudness["integrated_lufs"]
    if peak is None or level is None or peak > -0.8:
        raise ValueError(f"Missing loudness or true peak above -0.8 dBTP: {loudness}")
    issues = []
    if not -18 <= level <= -13:
        issues.append(
            {
                "severity": "WARN",
                "code": "LOUDNESS_RANGE",
                "msg": f"Integrated loudness {level} LUFS",
            }
        )
    mid = sum(edit["endcard"]) // 2
    bottom = subprocess.check_output(
        [
            *FF,
            *seek(movie, mid, fps),
            "-frames:v",
            "1",
            "-vf",
            "crop=iw:280:0:ih-280,format=gray",
            "-f",
            "rawvideo",
            "-",
        ]
    )
    if not bottom or max(bottom) < 80:
        raise ValueError("No visible disclosure in the rendered end card")
    return {
        "stream": stream,
        "decode_ok": True,
        "loudness": loudness,
        "status": "WARN" if issues else "PASS",
        "issues": issues,
        "warn_count": len(issues),
        "fail_count": 0,
    }


def write_srt(cues, path, language, fps):
    field = "en" if language == "en" else "text"
    path.write_text(
        "\n".join(
            f"{i}\n{timestamp(cue['start'], fps)} --> {timestamp(cue['end'], fps)}\n{cue[field]}\n"
            for i, cue in enumerate(cues, 1)
        ),
        encoding="utf-8",
    )


def crop_boxes(plan, shot):
    """Return even-pixel (x, y, width, height) crops inside the clean aperture."""
    w, h = plan["size"]
    top, bottom = plan["active_y"]
    views = shot["views"]
    if len(views) not in (1, 2) or not 0 <= top < bottom <= h:
        raise ValueError(f"{shot['id']}: invalid views or active area")
    boxes = []
    for cx, cy, height in views:
        width = round(height * 9 * len(views) / 32) * 2
        x, y = round((cx - width / 2) / 2) * 2, round((cy - height / 2) / 2) * 2
        if (
            type(height) is not int
            or height % 2
            or height <= 0
            or width <= 0
            or x < 0
            or x + width > w
            or y < top
            or y + height > bottom
        ):
            raise ValueError(f"{shot['id']}: crop outside clean aperture")
        boxes.append((x, y, width, height))
    return boxes


def load_recipe(path, lang):
    plan = json.loads(path.read_text(encoding="utf-8"))
    if lang == "en":
        for key in ("title", "tagline", "disclaimer"):
            plan[key] = plan["english"][key]
    plan["burned_language"] = lang
    return plan


def compile_edit(plan):
    """Merge adjacent audio into uninterrupted runs and map cues to output frames."""
    fps = plan["fps"]
    if type(fps) is not int or not 4 <= fps <= 120 or RATE % fps or not plan["shots"]:
        raise ValueError("Nonempty edit with integer samples per frame required")
    if not all(type(i) is int and i > 0 for i in [*plan["size"], plan["frames"], plan["end_frames"]]):
        raise ValueError("Frame counts and dimensions must be positive integers")
    cover = plan["cover"]
    if type(cover["picture"]) is not int or not 0 <= cover["picture"] < plan["frames"]:
        raise ValueError("Cover frame outside the source")
    crop_boxes(plan, cover)
    if (
        not 1 <= len(plan["disclaimer"].strip().splitlines()) <= 2
        or not plan["title"].strip()
        or plan["end_frames"] < fps * 2
    ):
        raise ValueError("Supply a title, disclosure and at least two seconds for the end card")
    total = 0
    shots, runs, cues = [], [], []
    seen = set()
    for shot in plan["shots"]:
        sid = shot["id"]
        a, b = shot["audio"]
        v = shot.get("picture", a)
        n = b - a
        if (
            not isinstance(sid, str)
            or not sid.strip()
            or sid in seen
            or not all(type(i) is int for i in (a, b, v))
            or not 0 <= a < b <= plan["frames"]
            or not 0 <= v <= plan["frames"] - n
        ):
            raise ValueError(f"{sid}: duplicate ID or invalid source range")
        seen.add(sid)
        shots.append(
            {
                "id": sid,
                "edit": {"start_frame": total, "end_frame": total + n, "frames": n},
                "picture": v,
                "audio": [a, b],
                "crops": crop_boxes(plan, shot),
            }
        )
        if "caption_y" in shot:
            y = shot["caption_y"]
            if type(y) is not int or y % 2 or not 0 <= y <= H - 156:
                raise ValueError(f"{sid}: caption_y must be an even row fitting the 156px subtitle strip")
            shots[-1]["caption_y"] = y
        if runs and runs[-1]["out"] == a:
            runs[-1]["out"] = b
        else:
            runs.append({"in": a, "out": b, "start": total})
        total += n
    for a, b, zh, en in plan["cues"]:
        if (
            type(a) is not int
            or type(b) is not int
            or not 0 <= a < b <= plan["frames"]
            or not zh.strip()
            or not en.strip()
            or any(len(v.splitlines()) != 1 for v in (zh, en))
        ):
            raise ValueError(f"Invalid bilingual caption at {a}")
        for run in runs:
            if b <= run["in"] or a >= run["out"]:
                continue
            if not run["in"] <= a < b <= run["out"]:
                raise ValueError(f"Cut truncates cue at {a}")
            offset = run["start"] - run["in"]
            cues.append({"start": a + offset, "end": b + offset, "text": zh, "en": en})
    cues.sort(key=lambda c: c["start"])
    if any(prev["end"] > cur["start"] for prev, cur in itertools.pairwise(cues)):
        raise ValueError("Overlapping subtitles")
    return {
        "title": plan["title"],
        "burned_language": plan.get("burned_language", "zh"),
        "fps": fps,
        "total_frames": total + plan["end_frames"],
        "endcard": [total, total + plan["end_frames"]],
        "shots": shots,
        "audio_runs": runs,
        "cues": cues,
    }


def subtitle_lines(text, face):
    """Choose the most balanced two lines without truncating any words."""
    if "\n" in text or "\r" in text:
        raise ValueError("Give each cue a single text line. Line wrapping is automatic.")
    if face.getlength(text) <= 696:
        return [text]
    # Han text normally has no spaces. Keep Latin words intact.
    han = any("\u3400" <= ch <= "\u9fff" for ch in text)
    words = list(text) if han else text.split()
    joiner = "" if han else " "
    candidates = []
    for i in range(1, len(words)):
        pair = [joiner.join(words[:i]), joiner.join(words[i:])]
        widths = [face.getlength(line) for line in pair]
        if max(widths) <= 696:
            candidates.append((abs(widths[0] - widths[1]), pair))
    if not candidates:
        raise ValueError(f"Split caption to fit 696 px safe area: {text}")
    return min(candidates)[1]


def font_path(english, custom=None):
    if custom:
        if not Path(custom).is_file():
            raise ValueError(f"Font not found: {custom}")
        return str(custom), 0
    choices = (
        [
            ("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", 0),
            ("/System/Library/Fonts/Supplemental/Arial.ttf", 0),
            ("C:/Windows/Fonts/arial.ttf", 0),
        ]
        if english
        else [
            ("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc", 2),
            ("/System/Library/Fonts/STHeiti Medium.ttc", 0),
            ("C:/Windows/Fonts/msyh.ttc", 0),
        ]
    )
    for path, index in choices:
        if Path(path).is_file():
            return path, index
    raise ValueError("Install fonts-noto-cjk (Chinese), fonts-dejavu-core (English), or pass --font")


def graphics(plan, edit, work, english, custom=None):
    """Render title typography and one safe-area caption strip per cue."""
    from PIL import Image, ImageDraw, ImageFilter, ImageFont

    path, index = font_path(english, custom)

    def face_at(size):
        return ImageFont.truetype(path, size, index=index)

    face = face_at(48 if english else 61)
    for i, cue in enumerate(edit["cues"]):
        lines = subtitle_lines(cue["en" if english else "text"], face)
        strip = Image.new("RGBA", (768, 156))
        draw = ImageDraw.Draw(strip)
        for fill, stroke, border, offset in [
            ("black", 6, "black", 8),
            ("#fffaf0", 3, "#191715dc", 0),
        ]:
            for j, line in enumerate(lines):
                y = 77 + offset + j * 56 - (len(lines) - 1) * 28
                draw.text(
                    (384, y),
                    line,
                    font=face,
                    anchor="mm",
                    fill=fill,
                    stroke_width=stroke,
                    stroke_fill=border,
                )
            if offset:
                strip = strip.filter(ImageFilter.GaussianBlur(8))
                draw = ImageDraw.Draw(strip)
        strip.save(work / f"sub{i}.png")

    gold = "#e7c698"
    ivory = "#fff8e9"
    title = face_at(56 if english else 106)
    small = face_at(42 if english else 38)
    label = face_at(29)
    card = Image.new("RGB", (W, H))
    cover = Image.new("RGBA", (W, H))
    draw = ImageDraw.Draw(cover)
    for y in range(664, H):
        f = min(1, (y - 664) / 750)
        draw.line((0, y, W, y), fill=(9, 14, 21, round(242 * f * f * (3 - 2 * f))))
    for canvas, y in [(card, 945), (cover, 1296)]:
        draw = ImageDraw.Draw(canvas)
        for text, font, color, dy in [
            (plan.get("label", ""), label, gold, -140 if canvas is card else 260),
            (plan["title"], title, ivory, 0),
            (plan.get("tagline", ""), small, ivory, 144),
        ]:
            if font.getlength(text) > 850:
                raise ValueError(f"Title text too wide: {text}")
            draw.text((540, y + dy), text, font=font, anchor="mm", fill=color)
        draw.line((484, y + 92, 596, y + 92), fill=gold, width=2)
    if any(small.getlength(line) > 900 for line in plan["disclaimer"].splitlines()):
        raise ValueError("Wrap the endcard disclosure")
    draw = ImageDraw.Draw(card)
    draw.multiline_text(
        (540, 1710),
        plan["disclaimer"],
        font=small,
        fill="#bdc1cb",
        align="center",
        anchor="mm",
        spacing=16,
    )
    card.save(work / "card.png")
    cover.save(work / "type.png")


def audio_graph(edit):
    """Only fade at actual audio splices. Preserve continuous sound under inserts."""
    runs = edit["audio_runs"]
    spf = RATE // edit["fps"]
    lines = [f"[0:a]aresample={RATE},asplit={len(runs)}" + "".join(f"[a{i}]" for i in range(len(runs)))]
    for i, run in enumerate(runs):
        a, b = run["in"] * spf, run["out"] * spf
        fade_in = min(1920, (b - a) // 3)
        fade_out = min(14400 if i == len(runs) - 1 else 2640, (b - a) // 3)
        lines.append(
            f"[a{i}]atrim=start_sample={a}:end_sample={b},asetpts=N/SR/TB,"
            f"afade=t=in:ns={fade_in}:curve=qsin,afade=t=out:ss={b - a - fade_out}:ns={fade_out}:curve=qsin[b{i}]"
        )
    lines.append(
        "".join(f"[b{i}]" for i in range(len(runs)))
        + f"concat=n={len(runs)}:v=0:a=1,apad=pad_len={(edit['total_frames'] - edit['endcard'][0]) * spf}[audio]"
    )
    return ";".join(lines)


def portrait(crops):
    lines = []
    if len(crops) == 2:
        lines.append("[0:v]split=2[upper][lower]")
    for src, (x, y, w, h), dst in zip(
        ["[0:v]"] if len(crops) == 1 else ["[upper]", "[lower]"],
        crops,
        ["[base]"] if len(crops) == 1 else ["[a]", "[b]"],
        strict=True,
    ):
        lines.append(f"{src}crop={w}:{h}:{x}:{y},scale={W}:{H // len(crops)}:flags=lanczos,setsar=1{dst}")
    if len(crops) == 2:
        lines.append("[a][b]vstack,drawbox=x=0:y=957:w=iw:h=6:c=black:t=fill[base]")
    return ";".join(lines)


def seek(source, frame, fps):
    return ["-ss", f"{frame / fps:.8f}", "-i", str(source)]


def pictures(source, edit, work, pipe):
    fps = edit["fps"]
    raw = ["-pix_fmt", "yuv420p", "-f", "rawvideo", "-"]
    for shot in edit["shots"]:
        cut = shot["edit"]
        start, end = cut["start_frame"], cut["end_frame"]
        args = FF + seek(source, shot["picture"], fps)
        graph = portrait(shot["crops"])
        last = "[base]"
        count = 0
        for i, cue in enumerate(edit["cues"]):
            if cue["end"] <= start or cue["start"] >= end:
                continue
            count += 1
            args += ["-framerate", str(fps), "-i", str(work / f"sub{i}.png")]
            lo, hi = cue["start"] - start, cue["end"] - start - 1
            y = shot.get("caption_y", 748 if len(shot["crops"]) == 2 else 1106)
            graph += f";{last}[{count}:v]overlay=120:{y}:enable='between(n,{lo},{hi})'[m{i}]"
            last = f"[m{i}]"
        if end == edit["endcard"][0]:
            frames = min(cut["frames"], round(fps * 0.25))
            graph += f";{last}fade=t=out:s={cut['frames'] - frames}:n={frames}[out]"
            last = "[out]"
        subprocess.run(
            args
            + [
                "-filter_complex",
                graph,
                "-map",
                last,
                "-frames:v",
                str(cut["frames"]),
                *raw,
            ],
            stdout=pipe,
            check=True,
        )
    n = edit["total_frames"] - edit["endcard"][0]
    subprocess.run(
        FF
        + [
            "-loop",
            "1",
            "-framerate",
            str(fps),
            "-i",
            str(work / "card.png"),
            "-frames:v",
            str(n),
            "-vf",
            f"scale=out_color_matrix=bt709,format=yuv420p,fade=t=in:n={fps // 4}",
            *raw,
        ],
        stdout=pipe,
        check=True,
    )


def render(plan_path, out, lang="zh", font=None):
    plan = load_recipe(plan_path, lang)
    edit = compile_edit(plan)
    source = (plan_path.parent / plan["source"]).resolve()
    artifacts = [
        out.with_suffix(ext)
        for ext in (
            ".board.json",
            ".cover.jpg",
            ".zh.srt",
            ".en.srt",
            ".qc.json",
            ".mp4",
        )
    ]
    if out.suffix != ".mp4" or any(p.resolve() in (source, plan_path.resolve()) for p in artifacts):
        raise ValueError("Choose an output MP4 distinct from the source")
    if sha256(source) != plan["sha256"]:
        raise ValueError("Master hash differs from the locked edit")
    info = probe_streams(source)
    fps = edit["fps"]
    if (
        [info["width"], info["height"]] != plan["size"]
        or info["fps"] != fps
        or info["nb_frames"] != plan["frames"]
        or info["color_space"] != "bt709"
    ):
        raise ValueError("Expected a BT.709 master with audio matching the recipe")
    trc = info["color_transfer"]
    if trc not in {"bt709", "iec61966-2-1"}:
        raise ValueError("Input must be SDR BT.709 or sRGB")
    out.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=out.parent) as directory:
        work = Path(directory)
        movie = work / out.name
        graphics(plan, edit, work, lang == "en", font)
        board = movie.with_suffix(".board.json")
        board.write_text(json.dumps(edit, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        for language in ("zh", "en"):
            write_srt(edit["cues"], movie.with_suffix(f".{language}.srt"), language, fps)
        audio = work / "mix.wav"
        subprocess.run(
            FF
            + [
                "-i",
                str(source),
                "-filter_complex",
                audio_graph(edit),
                "-map",
                "[audio]",
                "-c:a",
                "pcm_f32le",
                "-ac",
                "2",
                str(audio),
            ],
            check=True,
        )
        cmd = FF + [
            "-f",
            "rawvideo",
            "-pix_fmt",
            "yuv420p",
            "-s",
            f"{W}x{H}",
            "-r",
            str(fps),
            "-i",
            "-",
            "-i",
            str(audio),
            "-c:v",
            "libx264",
            "-preset",
            "medium",
            "-crf",
            "16",
            "-vf",
            f"setparams=range=limited:color_primaries=bt709:color_trc={trc}:colorspace=bt709",
            "-color_primaries",
            "bt709",
            "-colorspace",
            "bt709",
            "-color_trc",
            trc,
            "-color_range",
            "tv",
            "-c:a",
            "aac",
            "-b:a",
            "256k",
            "-movflags",
            "+faststart+write_colr",
            str(movie),
        ]
        with subprocess.Popen(cmd, stdin=subprocess.PIPE) as encoder:
            pictures(source, edit, work, encoder.stdin)
        if encoder.returncode:
            raise subprocess.CalledProcessError(encoder.returncode, cmd)
        cover = movie.with_suffix(".cover.jpg")
        box = crop_boxes(plan, plan["cover"])
        subprocess.run(
            FF
            + seek(source, plan["cover"]["picture"], fps)
            + [
                "-i",
                str(work / "type.png"),
                "-filter_complex",
                portrait(box) + ";[base][1:v]overlay[out]",
                "-map",
                "[out]",
                "-frames:v",
                "1",
                "-q:v",
                "2",
                str(cover),
            ],
            check=True,
        )
        qc = audit(movie, edit, trc)
        qc.update(
            video=movie.name,
            movie_sha256=sha256(movie),
            source_sha256=plan["sha256"],
            recipe_sha256=sha256(plan_path),
        )
        report = movie.with_suffix(".qc.json")
        report.write_text(json.dumps(qc, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        for destination in artifacts:
            (work / destination.name).replace(destination)
        return qc


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("recipe", type=Path)
    parser.add_argument(
        "--out",
        type=Path,
        help="Output MP4. Omit to inspect timeline without rendering.",
    )
    parser.add_argument(
        "--lang",
        choices=("zh", "en"),
        default="zh",
        help="Language burned into the frame",
    )
    parser.add_argument("--font", type=Path, help="Optional local font covering the selected language")
    args = parser.parse_args()
    try:
        result = (
            render(args.recipe, args.out, args.lang, args.font)
            if args.out
            else compile_edit(load_recipe(args.recipe, args.lang))
        )
    except (
        ImportError,
        OSError,
        ValueError,
        KeyError,
        TypeError,
        ZeroDivisionError,
        subprocess.CalledProcessError,
    ) as error:
        parser.error(str(error))
    print(json.dumps(result, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
