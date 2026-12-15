"""Illustrative credit estimates only. Verify the quote before any submission."""

# credits per second for Omni 1.2 Flash; flat per clip for Veo
PRICE = {
    ("omni-1.2-flash", "360p"): ("per_s", 1),
    ("omni-1.2-flash", "720p"): ("per_s", 3),
    ("veo-lite", None): ("flat", 5),
    ("veo-quality", None): ("flat", 100),
}
UPSCALE_4K_BASE, UPSCALE_4K_BASE_S, UPSCALE_4K_PER_EXTRA_S = 50, 10, 5


def cost(model, res, dur):
    entry = PRICE.get((model, res)) or PRICE.get((model, None))
    if not entry:
        raise ValueError(f"没有该模型与分辨率的估价配置 · {model} {res}")
    kind, n = entry
    return n * dur if kind == "per_s" else n


def upscale_cost(dur):
    return UPSCALE_4K_BASE + max(0, dur - UPSCALE_4K_BASE_S) * UPSCALE_4K_PER_EXTRA_S
