#!/usr/bin/env python3
"""把确定性渲染的手机 UI 透视贴进底片的纯绿屏幕区。

  python3 tools/screen-composite.py <plate.png> <ui.png> <out.png> [--debug mask.png]

底片要求：手机屏幕整块填纯绿（chroma green）。只替换绿色像素，
所以压在屏幕上的手指/拇指保留在 UI 之上。中文字和头像不经过任何模型。
依赖：numpy + ffmpeg（读写 PNG），不需要 PIL / OpenCV。
"""

import argparse
import json
import subprocess
import sys

import numpy as np


def probe(path):
    out = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-select_streams",
            "v:0",
            "-show_entries",
            "stream=width,height",
            "-of",
            "json",
            path,
        ],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    s = json.loads(out)["streams"][0]
    return s["width"], s["height"]


def read_rgb(path):
    w, h = probe(path)
    raw = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", path, "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
        capture_output=True,
        check=True,
    ).stdout
    return np.frombuffer(raw, np.uint8).reshape(h, w, 3).astype(np.float32)


def write_rgb(path, img):
    h, w, _ = img.shape
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-y",
            "-f",
            "rawvideo",
            "-pix_fmt",
            "rgb24",
            "-s",
            f"{w}x{h}",
            "-i",
            "-",
            path,
        ],
        input=np.clip(img, 0, 255).astype(np.uint8).tobytes(),
        check=True,
    )


def green_mask(img):
    r, g, b = img[..., 0], img[..., 1], img[..., 2]
    return (g > 90) & (g > r * 1.35) & (g > b * 1.35)


def largest_component(mask):
    """4-邻域 BFS 取最大连通块（去掉 UI 外的零星绿点）。"""
    h, w = mask.shape
    lab = np.zeros((h, w), np.int32)
    best, best_n, cur = 0, 0, 0
    ys, xs = np.nonzero(mask)
    for y0, x0 in zip(ys, xs):
        if lab[y0, x0]:
            continue
        cur += 1
        stack, n = [(y0, x0)], 0
        lab[y0, x0] = cur
        while stack:
            y, x = stack.pop()
            n += 1
            for dy, dx in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                yy, xx = y + dy, x + dx
                if 0 <= yy < h and 0 <= xx < w and mask[yy, xx] and not lab[yy, xx]:
                    lab[yy, xx] = cur
                    stack.append((yy, xx))
        if n > best_n:
            best, best_n = cur, n
    return lab == best


def quad_corners(mask):
    """屏幕四角：TL/TR/BR/BL = x+y 最小、x−y 最大、x+y 最大、x−y 最小。"""
    ys, xs = np.nonzero(mask)
    s, d = xs + ys, xs - ys

    def pick(i):
        return float(xs[i]), float(ys[i])

    return [pick(s.argmin()), pick(d.argmax()), pick(s.argmax()), pick(d.argmin())]


def homography(src, dst):
    A = []
    for (x, y), (u, v) in zip(src, dst):
        A.append([x, y, 1, 0, 0, 0, -u * x, -u * y, -u])
        A.append([0, 0, 0, x, y, 1, -v * x, -v * y, -v])
    _, _, vt = np.linalg.svd(np.array(A))
    return vt[-1].reshape(3, 3) / vt[-1, -1]


def bilinear(img, x, y):
    h, w, _ = img.shape
    x = np.clip(x, 0, w - 1.001)
    y = np.clip(y, 0, h - 1.001)
    x0, y0 = x.astype(int), y.astype(int)
    fx, fy = (x - x0)[..., None], (y - y0)[..., None]
    a, b = img[y0, x0], img[y0, x0 + 1]
    c, d = img[y0 + 1, x0], img[y0 + 1, x0 + 1]
    return (a * (1 - fx) + b * fx) * (1 - fy) + (c * (1 - fx) + d * fx) * fy


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("plate")
    ap.add_argument("ui")
    ap.add_argument("out")
    ap.add_argument("--debug", help="输出检测到的屏幕掩膜 PNG")
    a = ap.parse_args()

    plate, ui = read_rgb(a.plate), read_rgb(a.ui)
    raw = green_mask(plate)
    if raw.sum() < 2000:
        sys.exit("底片里没找到绿色屏幕区，重抽底片")
    screen = largest_component(raw)
    corners = quad_corners(screen)
    uh, uw, _ = ui.shape
    # 底片像素 -> UI 像素
    H = homography(corners, [(0, 0), (uw - 1, 0), (uw - 1, uh - 1), (0, uh - 1)])

    # 屏幕凸包内的全部像素：绿的替换，非绿（手指）保留
    ys, xs = np.nonzero(screen)
    y0, y1, x0, x1 = ys.min(), ys.max() + 1, xs.min(), xs.max() + 1
    gy, gx = np.mgrid[y0:y1, x0:x1]
    p = H @ np.stack([gx.ravel(), gy.ravel(), np.ones(gx.size)])
    u, v = p[0] / p[2], p[1] / p[2]
    inside = (u >= 0) & (u <= uw - 1) & (v >= 0) & (v <= uh - 1)
    warped = bilinear(ui, u, v).reshape(y1 - y0, x1 - x0, 3)
    inside = inside.reshape(y1 - y0, x1 - x0)

    # 软边：绿色程度 -> alpha，吃掉手指边缘的绿溢色
    sub = plate[y0:y1, x0:x1]
    g_excess = sub[..., 1] - np.maximum(sub[..., 0], sub[..., 2])
    alpha = np.clip((g_excess - 20) / 60, 0, 1) * inside
    out = plate.copy()
    out[y0:y1, x0:x1] = sub * (1 - alpha[..., None]) + warped * alpha[..., None]
    # 去溢色：残留绿边压到 max(r,b)
    reg = out[y0:y1, x0:x1]
    reg[..., 1] = np.minimum(reg[..., 1], np.maximum(reg[..., 0], reg[..., 2]) + 12)
    write_rgb(a.out, out)

    if a.debug:
        dbg = np.zeros_like(plate)
        dbg[screen] = 255
        write_rgb(a.debug, dbg)
    print(
        json.dumps(
            {
                "out": a.out,
                "corners": [[round(x), round(y)] for x, y in corners],
                "screen_px": int(screen.sum()),
            }
        )
    )


if __name__ == "__main__":
    main()
