"""Text and simple shapes as transparent layers (Hebrew + Latin, RTL aware).
Layers are BGRA uint8 arrays ready to blend onto video frames."""
import os
import re

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

FONT = os.path.join(os.path.dirname(__file__), "fonts", "Heebo.ttf")
_HEB = re.compile(r"[\u0590-\u05FF\u0600-\u06FF]")


def font(size: float, weight: int = 800) -> ImageFont.FreeTypeFont:
    f = ImageFont.truetype(FONT, max(6, int(size)), layout_engine=ImageFont.Layout.BASIC)
    try:
        f.set_variation_by_axes([weight])
    except Exception:
        pass
    return f


def visual(s: str) -> str:
    """Logical -> visual order, so basic text layout draws RTL correctly."""
    if not _HEB.search(s):
        return s
    try:
        from bidi import get_display
    except ImportError:                                 # older python-bidi
        from bidi.algorithm import get_display
    return get_display(s, base_dir="R")


def wrap(text: str, f: ImageFont.FreeTypeFont, max_w: float, balance: bool = True) -> list[str]:
    """Greedy wrap; with balance, narrow the width as long as the line count
    stays the same, so the lines come out even (no lone last word)."""
    lines = _greedy(text, f, max_w)
    if balance and len(lines) > 1:
        lo, hi = max_w * 0.4, max_w
        for _ in range(12):
            mid = (lo + hi) / 2
            if len(_greedy(text, f, mid)) == len(lines):
                hi = mid
            else:
                lo = mid
        lines = _greedy(text, f, hi)
    return lines


def _greedy(text: str, f: ImageFont.FreeTypeFont, max_w: float) -> list[str]:
    lines = []
    for para in str(text or "").replace("\r", "").split("\n"):
        cur = ""
        for word in para.split():
            trial = (cur + " " + word).strip()
            if cur and f.getlength(trial) > max_w:
                lines.append(cur)
                cur = word
            else:
                cur = trial
        if cur:
            lines.append(cur)
    return lines


def to_bgra(img: Image.Image) -> np.ndarray:
    return cv2.cvtColor(np.asarray(img.convert("RGBA")), cv2.COLOR_RGBA2BGRA)


def hex_rgb(s: str, default=(124, 92, 255)) -> tuple[int, int, int]:
    m = re.fullmatch(r"#?([0-9a-fA-F]{6})", str(s or "").strip())
    if not m:
        return default
    v = m.group(1)
    return int(v[0:2], 16), int(v[2:4], 16), int(v[4:6], 16)


def lines_layer(text: str, size: float, max_w: float, *, fg=(255, 255, 255), bg=None,
                weight: int = 800, radius: float = 0.32, shadow: bool = True) -> np.ndarray | None:
    """Centered lines. With `bg` (r,g,b,a) every line sits on its own rounded
    box; without it the text gets a soft drop shadow."""
    f = font(size, weight)
    lines = wrap(text, f, max_w)
    if not lines:
        return None
    asc, desc = f.getmetrics()
    lh = asc + desc
    px, py = (int(size * 0.42), int(size * 0.16)) if bg else (0, 0)
    gap = int(size * 0.14) if bg else int(size * 0.10)
    widths = [int(f.getlength(l)) for l in lines]
    m = int(size * 0.5)                                 # room for the shadow
    W = max(widths) + 2 * px + 2 * m
    H = len(lines) * (lh + 2 * py) + (len(lines) - 1) * gap + 2 * m
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    if not bg and shadow:
        sh = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        ds = ImageDraw.Draw(sh)
    y = m
    for line, lw in zip(lines, widths):
        x = (W - lw) // 2
        if bg:
            d.rounded_rectangle([x - px, y, x + lw + px, y + lh + 2 * py],
                                radius=int((lh + 2 * py) * radius), fill=tuple(bg))
        elif shadow:
            ds.text((x, y + py + int(size * 0.04)), visual(line), font=f, fill=(0, 0, 0, 210))
        d.text((x, y + py), visual(line), font=f, fill=tuple(fg) + (255,))
        y += lh + 2 * py + gap
    if not bg and shadow:
        sh = sh.filter(ImageFilter.GaussianBlur(size * 0.09))
        img = Image.alpha_composite(sh, img)
    return to_bgra(img)


def rounded_image(img: Image.Image, w: int, h: int, radius: float) -> Image.Image:
    """Cover-fit `img` into w x h with rounded corners (antialiased)."""
    img = img.convert("RGB")
    s = max(w / img.width, h / img.height)
    img = img.resize((max(w, round(img.width * s)), max(h, round(img.height * s))), Image.LANCZOS)
    x, y = (img.width - w) // 2, (img.height - h) // 2
    img = img.crop((x, y, x + w, y + h)).convert("RGBA")
    mask = Image.new("L", (w * 3, h * 3), 0)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, w * 3 - 1, h * 3 - 1], radius=int(radius * 3), fill=255)
    img.putalpha(mask.resize((w, h), Image.LANCZOS))
    return img


def with_shadow(img: Image.Image, blur: float, offset: int, opacity: int = 150) -> Image.Image:
    pad = int(blur * 3) + abs(offset)
    out = Image.new("RGBA", (img.width + 2 * pad, img.height + 2 * pad), (0, 0, 0, 0))
    sh = Image.new("RGBA", out.size, (0, 0, 0, 0))
    a = img.getchannel("A").point(lambda v: v * opacity // 255)
    sh.paste((0, 0, 0, 255), (pad, pad + offset), a)
    out = Image.alpha_composite(out, sh.filter(ImageFilter.GaussianBlur(blur)))
    out.alpha_composite(img, (pad, pad))
    return out


def put(frame: np.ndarray, layer: np.ndarray | None, cx: float, cy: float, alpha: float = 1.0,
        scale: float = 1.0) -> None:
    """Blend a BGRA layer onto a BGR frame, centred at (cx, cy)."""
    if layer is None or alpha <= 0.003:
        return
    if abs(scale - 1.0) > 0.004:
        layer = cv2.resize(layer, None, fx=scale, fy=scale,
                           interpolation=cv2.INTER_AREA if scale < 1 else cv2.INTER_LINEAR)
    lh, lw = layer.shape[:2]
    H, W = frame.shape[:2]
    x, y = int(round(cx - lw / 2)), int(round(cy - lh / 2))
    x1, y1, x2, y2 = max(0, x), max(0, y), min(W, x + lw), min(H, y + lh)
    if x2 <= x1 or y2 <= y1:
        return
    part = layer[y1 - y:y2 - y, x1 - x:x2 - x]
    a = part[..., 3:4].astype(np.float32) * (min(1.0, alpha) / 255.0)
    roi = frame[y1:y2, x1:x2]
    roi[:] = (part[..., :3].astype(np.float32) * a + roi.astype(np.float32) * (1.0 - a)).astype(np.uint8)
