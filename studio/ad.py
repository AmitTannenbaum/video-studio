"""Turn a video into an app ad: hook line over the footage, benefit lines,
app screens in a phone frame, and an end card with icon, name and a call to
action. Composed frame by frame on this computer (numpy + Pillow + ffmpeg).
"""
import math
import os

import cv2
import numpy as np
from PIL import Image, ImageDraw

from . import captions, ff, text
from .edit import SIZES, fit_filter

FPS = 30


def _ease(x: float) -> float:
    x = min(1.0, max(0.0, x))
    return 1 - (1 - x) ** 3


def _back(x: float) -> float:
    x = min(1.0, max(0.0, x))
    c = 1.70158
    return 1 + (c + 1) * (x - 1) ** 3 + c * (x - 1) ** 2


def _smooth(x: float) -> float:
    x = min(1.0, max(0.0, x))
    return x * x * (3 - 2 * x)


def _window(t: float, a: float, b: float, fin: float = 0.35, fout: float = 0.25) -> tuple[float, float]:
    """(alpha, entry 0..1) of something visible between a and b."""
    if t < a or t > b:
        return 0.0, 0.0
    return min(_ease((t - a) / fin), _ease((b - t) / fout)), _ease((t - a) / fin)


def _open_image(path: str) -> Image.Image | None:
    try:
        im = Image.open(path)
        im.load()
        return im
    except Exception:
        return None


def _icon_layer(path: str, name: str, size: int, accent) -> np.ndarray:
    im = _open_image(path) if path else None
    if im is None:                      # no icon given: a coloured tile with the first letter
        im = Image.new("RGB", (size, size), accent)
        d = ImageDraw.Draw(im)
        for y in range(size):
            k = y / size
            d.line([(0, y), (size, y)], fill=tuple(int(c * (1.12 - 0.45 * k)) for c in accent))
        ch = (name.strip() or "A")[0].upper()
        f = text.font(size * 0.56, 900)
        box = d.textbbox((0, 0), ch, font=f)
        d.text(((size - box[2] - box[0]) / 2, (size - box[3] - box[1]) / 2), ch, font=f, fill=(255, 255, 255))
    elif im.mode in ("RGBA", "LA", "P"):
        base = Image.new("RGB", im.size, (255, 255, 255))
        base.paste(im.convert("RGBA"), mask=im.convert("RGBA").getchannel("A"))
        im = base
    im = text.rounded_image(im, size, size, size * 0.225)
    return text.to_bgra(text.with_shadow(im, size * 0.06, int(size * 0.04), 140))


def _phone_layer(shot: Image.Image, ph: int) -> np.ndarray:
    pw = int(ph * 0.485)
    bez = max(4, int(pw * 0.035))
    body = Image.new("RGBA", (pw, ph), (0, 0, 0, 0))
    big = Image.new("RGBA", (pw * 3, ph * 3), (0, 0, 0, 0))
    ImageDraw.Draw(big).rounded_rectangle([0, 0, pw * 3 - 1, ph * 3 - 1], radius=int(pw * 0.16 * 3),
                                          fill=(16, 16, 20, 255), outline=(70, 70, 80, 255), width=6)
    body.alpha_composite(big.resize((pw, ph), Image.LANCZOS))
    scr = text.rounded_image(shot, pw - 2 * bez, ph - 2 * bez, pw * 0.125)
    body.alpha_composite(scr, (bez, bez))
    return text.to_bgra(text.with_shadow(body, pw * 0.05, int(pw * 0.04), 170))


STYLES = ("bold", "clean", "pop")


def _palette(style: str, accent) -> dict:
    """Colours of every element for one look. accent is (r,g,b)."""
    dark = tuple(max(0, int(c * 0.45)) for c in accent)
    white, ink = (255, 255, 255), (20, 20, 28)
    if style == "clean":
        return {"hook_fg": ink, "hook_bg": (255, 255, 255, 240), "ben_fg": accent, "ben_bg": (255, 255, 255, 235),
                "chip_bg": (255, 255, 255, 230), "chip_fg": ink, "end_top": (250, 250, 252), "end_bot": tuple(
                    int(255 - (255 - c) * 0.30) for c in accent), "name_fg": ink, "tag_fg": (70, 72, 86),
                "cta_fg": white, "cta_bg": accent + (255,), "store_fg": (90, 92, 105), "shadow": False, "end_mix": 0.95}
    if style == "pop":
        return {"hook_fg": white, "hook_bg": accent + (240,), "ben_fg": white, "ben_bg": (14, 14, 20, 215),
                "chip_bg": accent + (230,), "chip_fg": white, "end_top": accent, "end_bot": dark,
                "name_fg": white, "tag_fg": (245, 245, 250), "cta_fg": accent, "cta_bg": (255, 255, 255, 255),
                "store_fg": (240, 240, 248), "shadow": True, "end_mix": 0.9}
    return {"hook_fg": white, "hook_bg": (0, 0, 0, 175), "ben_fg": white, "ben_bg": accent + (235,),
            "chip_bg": (12, 12, 16, 205), "chip_fg": white, "end_top": (16, 14, 20), "end_bot": tuple(
                int(16 * 0.5 + c * 0.55) for c in accent), "name_fg": white, "tag_fg": (235, 235, 245),
            "cta_fg": white, "cta_bg": accent + (255,), "store_fg": (225, 225, 235), "shadow": True, "end_mix": 0.72}


def _chip_layer(icon_path: str, name: str, u: float, accent, bg=(12, 12, 16, 205), fg=(255, 255, 255)) -> np.ndarray | None:
    """Small 'icon + app name' tag that stays on screen during the footage."""
    if not name.strip():
        return None
    isz = int(u * 9)
    f = text.font(u * 4.4, 800)
    label = text.visual(name.strip())
    tw = int(f.getlength(label))
    pad = int(u * 1.6)
    W, H = isz + tw + pad * 4, isz + pad * 2
    img = Image.new("RGBA", (W * 2, H * 2), (0, 0, 0, 0))
    ImageDraw.Draw(img).rounded_rectangle([0, 0, W * 2 - 1, H * 2 - 1], radius=H, fill=tuple(bg))
    img = img.resize((W, H), Image.LANCZOS)
    im = _open_image(icon_path) if icon_path else None
    if im is None:
        ic = Image.fromarray(cv2.cvtColor(_icon_layer("", name, isz, accent), cv2.COLOR_BGRA2RGBA))
        ic = ic.crop(ic.getbbox()) if ic.getbbox() else ic
        ic = ic.resize((isz, isz), Image.LANCZOS)
    else:
        if im.mode != "RGB":
            b = Image.new("RGB", im.size, (255, 255, 255))
            b.paste(im.convert("RGBA"), mask=im.convert("RGBA").getchannel("A"))
            im = b
        ic = text.rounded_image(im, isz, isz, isz * 0.225)
    img.alpha_composite(ic, (pad, pad))
    asc, desc = f.getmetrics()
    ImageDraw.Draw(img).text((isz + pad * 2, (H - asc - desc) // 2), label, font=f, fill=tuple(fg) + (255,))
    return text.to_bgra(img)


def plan(o: dict, src_duration: float) -> dict:
    """Section lengths in seconds: footage (v), app screens (s), end card (e)."""
    T = min(60.0, max(6.0, float(o.get("duration") or 15)))
    start = max(0.0, float(o.get("start") or 0))
    n = len(o.get("screenshots") or [])
    E = 3.2 if T >= 12 else 2.6
    S = min(1.8 * n + 0.4, T * 0.4) if n else 0.0
    V = T - E - S
    avail = max(0.5, src_duration - start)
    if avail < V:
        V = avail
    return {"v": V, "s": S, "e": E, "total": V + S + E, "start": start}


def build_ad(src: str, out: str, o: dict, progress=None, cancel=None) -> dict:
    info = ff.probe(src)
    if not info["has_video"]:
        raise RuntimeError("הקובץ שהועלה אינו סרטון קריא")
    W, H = SIZES.get(o.get("aspect") or "9:16", SIZES["9:16"])
    u = min(W, H * 0.75) / 100.0
    accent = text.hex_rgb(o.get("accent"))
    name = (o.get("app_name") or "").strip()
    hook = (o.get("hook") or "").strip()
    benefits = [b.strip() for b in (o.get("benefits") or []) if b and b.strip()][:4]
    cta = (o.get("cta") or "הורידו עכשיו").strip()
    tagline = (o.get("tagline") or "").strip()
    p = plan(o, info["duration"])
    V, S, E, T = p["v"], p["s"], p["e"], p["total"]
    subs, p0 = None, 0.0
    if o.get("subs") and info["has_audio"]:            # what is said in the footage, as captions
        cs = captions.cues(captions.words(src, p["start"], V, progress, cancel))
        subs, p0 = captions.Track(cs, W, u * 4.7), 0.5

    # ---- layers, drawn once ------------------------------------------
    pal = _palette(o.get("style") if o.get("style") in STYLES else "bold", accent)
    L_hook = text.lines_layer(hook, u * 8.4, W * 0.86, fg=pal["hook_fg"], bg=pal["hook_bg"], weight=900) if hook else None
    L_ben = [text.lines_layer(b, u * 6.2, W * 0.82, fg=pal["ben_fg"], bg=pal["ben_bg"], weight=800) for b in benefits]
    L_chip = _chip_layer(o.get("icon") or "", name, u, accent, pal["chip_bg"], pal["chip_fg"])
    shots = [im for im in (_open_image(s) for s in (o.get("screenshots") or [])) if im is not None]
    ph = int(H * (0.60 if H > W else 0.72))
    L_phones = [_phone_layer(s, ph) for s in shots]
    if shots and len(benefits) >= len(shots):          # benefits become the captions of the app screens
        cap_txt, L_ben = benefits, []
    else:
        cap_txt = [tagline or name] * len(shots)
    L_caps = [text.lines_layer(c, u * 6.4, W * 0.84, weight=900) if c else None for c in cap_txt[:len(shots)]]
    isz = int(u * 30)
    L_icon = _icon_layer(o.get("icon") or "", name, isz, accent)
    L_name = text.lines_layer(name, u * 9.6, W * 0.86, weight=900, fg=pal["name_fg"], shadow=pal["shadow"]) if name else None
    L_tag = text.lines_layer(tagline, u * 5.0, W * 0.8, weight=500, fg=pal["tag_fg"], shadow=pal["shadow"]) if tagline else None
    L_cta = text.lines_layer(cta, u * 6.6, W * 0.8, fg=pal["cta_fg"], bg=pal["cta_bg"], weight=900, radius=0.5)
    stores = {"ios": ["App Store"], "android": ["Google Play"], "both": ["App Store", "Google Play"]}.get(
        o.get("store") or "both", [])
    L_store = text.lines_layer("   |   ".join(stores), u * 3.9, W * 0.9, weight=600,
                               fg=pal["store_fg"], shadow=pal["shadow"]) if stores else None
    grad = np.zeros((H, W, 3), np.float32)              # end card backdrop: dark -> accent glow
    yy = np.linspace(0, 1, H, dtype=np.float32)[:, None, None]
    top, bot = np.array(pal["end_top"][::-1], np.float32), np.array(pal["end_bot"][::-1], np.float32)
    grad[:] = top * (1 - yy) + bot * yy
    grad = grad.astype(np.uint8)
    shade_h = int(H * 0.42)                             # darker bottom, so captions read on any footage
    shade = (np.linspace(0, 0.55, shade_h, dtype=np.float32) ** 1.4)[:, None, None]

    while L_ben and (V - 2.2) / len(L_ben) < 1.5:      # every line needs time to be read
        L_ben.pop()
    hook_end = max(1.8, min(4.2, V * 0.4)) if L_ben else V - 0.15
    ben_span = (V - 0.2 - hook_end - 0.2) / len(L_ben) if L_ben else 0
    total = int(round(T * FPS))
    tmp = out + ".video.mp4"
    wr = ff.Writer(tmp, W, H, FPS, crf=18)
    frames = ff.read_frames(src, W, H, fps=FPS, vf=fit_filter(W, H, o.get("fit") or "crop"), start=p["start"])
    last = None
    try:
        for i in range(total):
            if cancel is not None and cancel.is_set():
                raise ff.Cancelled()
            t = i / FPS
            fr = next(frames, None)
            if fr is None:
                if last is None:
                    raise RuntimeError("לא נקראו פריימים מהסרטון")
                fr = last
            else:
                last = fr
            frame = fr.copy()
            kb = _smooth((t - (V - 0.25)) / 0.5)        # footage melts into a soft backdrop
            if kb > 0:
                small = cv2.GaussianBlur(cv2.resize(frame, (W // 10, H // 10), interpolation=cv2.INTER_AREA), (0, 0), 3.2)
                soft = cv2.convertScaleAbs(cv2.resize(small, (W, H), interpolation=cv2.INTER_LINEAR), alpha=0.5)
                frame = cv2.addWeighted(frame, 1 - kb, soft, kb, 0)
                ke = _smooth((t - (V + S - 0.3)) / 0.6)
                if ke > 0:
                    mix = pal["end_mix"] * ke
                    frame = cv2.addWeighted(frame, 1 - mix, grad, mix, 0)
            if t < V + 0.3:                             # ---- footage: hook, benefits, app tag
                k = 1 - kb
                roi = frame[H - shade_h:]
                roi[:] = (roi.astype(np.float32) * (1 - shade * k)).astype(np.uint8)
                a, e = _window(t, 0.15, hook_end)
                text.put(frame, L_hook, W / 2, H * 0.17 + (1 - e) * u * 4, a * k)
                for j, L in enumerate(L_ben):
                    a, e = _window(t, hook_end + 0.2 + j * ben_span, hook_end + 0.2 + (j + 1) * ben_span - 0.05)
                    text.put(frame, L, W / 2, H * 0.60 + (1 - e) * u * 4, a * k, 0.92 + 0.08 * e)
                a, e = _window(t, 0.9, V + 0.3, 0.4, 0.3)
                text.put(frame, L_chip, W / 2, H * 0.775 + (1 - e) * u * 3, a * k)
                if subs is not None:
                    L, a = subs.at(t)
                    text.put(frame, L, W / 2, H * (0.885 if H > W else 0.9), a * k)
            if L_phones and V - 0.1 <= t < V + S + 0.3:  # ---- app screens in a phone
                per = S / len(L_phones)
                for j, L in enumerate(L_phones):
                    a0, b0 = V + j * per, V + (j + 1) * per
                    if not (a0 - 0.1 <= t <= b0 + 0.3):
                        continue
                    ein, eout = _ease((t - a0) / 0.45), _ease((t - b0) / 0.3)
                    x = W / 2 + (1 - ein) * W * 0.9 - eout * W * 0.9
                    text.put(frame, L, x, H * 0.57, min(1.0, ein * 1.5) * (1 - eout), 0.94 + 0.06 * ein)
                    text.put(frame, L_caps[j], W / 2, H * 0.115 + (1 - ein) * u * 3, ein * (1 - eout))
            te = t - (V + S)
            if te >= 0:                                  # ---- end card
                top = H * (0.30 if H >= W else 0.27)
                text.put(frame, L_icon, W / 2, top, _ease(te / 0.25), 0.55 + 0.45 * _back(te / 0.5))
                y = top + isz * 0.5 + u * 9
                a, e = _window(te, 0.18, 99)
                text.put(frame, L_name, W / 2, y + (1 - e) * u * 3, a)
                if L_tag is not None:
                    y += u * 9.5
                    a, e = _window(te, 0.32, 99)
                    text.put(frame, L_tag, W / 2, y + (1 - e) * u * 3, a)
                y += u * 15
                a, e = _window(te, 0.5, 99)
                pulse = 1 + 0.035 * math.sin(max(0.0, te - 0.9) * 2 * math.pi * 1.1)
                text.put(frame, L_cta, W / 2, y + (1 - e) * u * 3, a, pulse * (0.9 + 0.1 * e))
                a, e = _window(te, 0.75, 99)
                text.put(frame, L_store, W / 2, y + u * 11, a * 0.95)
            wr.write(frame)
            if progress and i % 5 == 0:
                progress(p0 + (1 - p0) * min(0.97, (i + 1) / total), f"מרכיב פרסומת: {int(100 * (i + 1) / total)}%")
        wr.close()
    except BaseException:
        wr.close(ok=False)
        if os.path.exists(tmp):
            os.remove(tmp)
        raise
    finally:
        frames.close()
    _sound(tmp, src, out, o, T, p["start"], info["has_audio"])
    res = {"width": W, "height": H, "duration": round(T, 2), "style": o.get("style") or "bold",
           "sections": {k: round(p[k], 2) for k in "vse"}}
    if subs is not None:
        res["captions"] = len(subs.cues)
    return res


def _sound(video: str, src: str, out: str, o: dict, T: float, start: float, src_has_audio: bool) -> None:
    mode = o.get("audio") or "keep"
    music = o.get("music") or ""
    args = ["-i", video]
    if mode == "replace" and music and os.path.exists(music):
        args += ["-stream_loop", "-1", "-i", music]
    elif mode == "keep" and src_has_audio:
        args += ["-ss", f"{start:.3f}", "-i", src]
    else:
        os.replace(video, out)
        return
    vol = min(3.0, max(0.0, float(o.get("volume") or 1)))
    args += ["-filter_complex",
             f"[1:a]atrim=0:{T:.3f},apad=whole_dur={T:.3f},volume={vol:.2f},"
             f"afade=t=out:st={max(0.0, T - 0.7):.2f}:d=0.7[a]",
             "-map", "0:v:0", "-map", "[a]", "-c:v", "copy", "-c:a", "aac", "-b:a", "160k",
             "-t", f"{T:.3f}", "-movflags", "+faststart", out]
    try:
        ff.run(args)
        os.remove(video)
    except RuntimeError:
        os.replace(video, out)
