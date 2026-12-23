"""The timeline editor's renderer: a project (clips one after another, text
and sticker layers, music tracks) -> one video. ffmpeg only, any computer.

Time model (the page uses the same one): clip i lasts (out - in) / speed on
the timeline; a transition of d seconds between clip i and i+1 overlaps
them, so clip i+1 starts d seconds before clip i ends. Text, stickers and
music sit at absolute timeline times.

  1. every clip -> a uniform piece (size, 30 fps, stereo sound or silence)
  2. pieces joined (cuts or xfade / acrossfade), layers and music on top,
     optional speech captions from the joined voice track.
"""
import os
import shutil
import tempfile

import numpy as np
from PIL import Image, ImageDraw

from . import captions, edit, ff, text

FPS = 30
SIZES = edit.SIZES
LOOKS = edit.LOOKS
TRANSITIONS = {"fade", "fadeblack", "fadewhite", "dissolve", "wipeleft", "wiperight", "slideleft", "slideright",
               "slideup", "slidedown", "circleopen", "radial", "smoothleft", "smoothright", "pixelize", "zoomin"}
STYLES = {"shadow", "box", "outline", "color", "neon"}
ANIMS = {"none", "fade", "slide", "pop"}
AN = 0.3                          # seconds an animation takes


class TimelineError(RuntimeError):
    pass


def _num(v, lo, hi, default):
    try:
        v = float(v)
    except (TypeError, ValueError):
        return default
    if v != v:                    # NaN
        return default
    return min(hi, max(lo, v))


# ---- the project, checked and with times worked out ------------------------
def normalize(p: dict) -> dict:
    """Clamp every number, drop what cannot be rendered, add each clip's
    timeline start/length. Paths must already be real files (app.py turns
    the page's tokens into paths)."""
    clips = []
    for c in p.get("clips") or []:
        path = c.get("path") or ""
        if not path or not os.path.isfile(path):
            continue
        kind = "image" if c.get("kind") == "image" else "video"
        if kind == "video":
            info = ff.probe(path)
            if not info["has_video"]:
                continue
            src_dur = info["duration"] or 0.1
            a = _num(c.get("in"), 0, max(0, src_dur - 0.1), 0)
            b = _num(c.get("out"), a + 0.1, src_dur, src_dur)
            speed = _num(c.get("speed"), 0.25, 4, 1)
            has_audio = info["has_audio"]
        else:
            a, b, speed, has_audio = 0.0, _num(c.get("dur", c.get("out")), 0.3, 60, 3), 1.0, False
        tr = c.get("trans") or {}
        clips.append({
            "path": path, "kind": kind, "in": a, "out": b, "speed": speed, "has_audio": has_audio,
            "len": (b - a) / speed,
            "volume": _num(c.get("volume"), 0, 2, 1), "mute": bool(c.get("mute")),
            "fit": c.get("fit") if c.get("fit") in ("crop", "blur", "fit") else None,
            "mirror": bool(c.get("mirror")), "look": c.get("look") if c.get("look") in LOOKS else "",
            "bright": _num(c.get("bright"), -0.4, 0.4, 0), "contrast": _num(c.get("contrast"), 0.4, 1.8, 1),
            "sat": _num(c.get("sat"), 0, 2.5, 1), "zoom": _num(c.get("zoom"), 1, 3, 1),
            "kenburns": bool(c.get("kenburns", kind == "image")),
            "trans": {"type": tr.get("type") if tr.get("type") in TRANSITIONS else "none",
                      "dur": _num(tr.get("dur"), 0.1, 2, 0.5)},
        })
    if not clips:
        raise TimelineError("אין בציר הזמן אף קליפ. הוסיפו סרטון או תמונה.")
    t = 0.0
    for i, c in enumerate(clips):
        c["start"] = t
        nxt = clips[i + 1] if i + 1 < len(clips) else None
        if nxt is None or c["trans"]["type"] == "none":
            c["trans"]["dur"] = 0.0
            c["trans"]["type"] = "none"
        else:   # a transition can take at most ~half of either clip
            c["trans"]["dur"] = round(min(c["trans"]["dur"], 0.45 * c["len"], 0.45 * nxt["len"]), 3)
            if c["trans"]["dur"] < 0.05:
                c["trans"] = {"type": "none", "dur": 0.0}
        t += c["len"] - c["trans"]["dur"]
    total = t
    texts = []
    for x in p.get("texts") or []:
        s = str(x.get("text") or "").strip()
        if not s:
            continue
        a = _num(x.get("start"), 0, total, 0)
        b = _num(x.get("end"), a + 0.1, total, min(total, a + 3))
        if b - a < 0.1:
            continue
        texts.append({"text": s[:400], "start": a, "end": b, "x": _num(x.get("x"), 0, 1, 0.5),
                      "y": _num(x.get("y"), 0, 1, 0.5), "size": _num(x.get("size"), 0.02, 0.25, 0.07),
                      "color": x.get("color") or "#ffffff", "bg": x.get("bg") or "#7c5cff",
                      "style": x.get("style") if x.get("style") in STYLES else "shadow",
                      "anim": x.get("anim") if x.get("anim") in ANIMS else "fade",
                      "weight": int(_num(x.get("weight"), 300, 900, 800))})
    stickers = []
    for x in p.get("stickers") or []:
        path = x.get("path") or ""
        if not os.path.isfile(path):
            continue
        a = _num(x.get("start"), 0, total, 0)
        b = _num(x.get("end"), a + 0.1, total, total)
        if b - a < 0.1:
            continue
        stickers.append({"path": path, "start": a, "end": b, "x": _num(x.get("x"), 0, 1, 0.5),
                         "y": _num(x.get("y"), 0, 1, 0.5), "w": _num(x.get("w"), 0.03, 1, 0.3),
                         "anim": x.get("anim") if x.get("anim") in ANIMS else "pop"})
    audio = []
    for x in p.get("audio") or []:
        path = x.get("path") or ""
        if not os.path.isfile(path):
            continue
        info = ff.probe(path)
        if not info["has_audio"]:
            continue
        src_dur = info["duration"] or 0.1
        start = _num(x.get("start"), 0, max(0, total - 0.1), 0)
        a = _num(x.get("in"), 0, max(0, src_dur - 0.1), 0)
        b = _num(x.get("out"), a + 0.1, src_dur, src_dur)
        b = min(b, a + (total - start))
        if b - a < 0.1:
            continue
        audio.append({"path": path, "start": start, "in": a, "out": b, "volume": _num(x.get("volume"), 0, 2, 0.8),
                      "fade_in": _num(x.get("fade_in"), 0, 5, 0), "fade_out": _num(x.get("fade_out"), 0, 5, 1)})
    aspect = p.get("aspect") if p.get("aspect") in SIZES else "orig"
    quality = 720 if str(p.get("quality")) == "720" else 1080
    if aspect in SIZES:
        w, h = SIZES[aspect]
        k = quality / 1080
        w, h = ff.even(w * k), ff.even(h * k)
    else:
        first = next((c for c in clips if c["kind"] == "video"), clips[0])
        if first["kind"] == "video":
            info = ff.probe(first["path"])
            sw, sh = info["width"], info["height"]
        else:
            with Image.open(first["path"]) as im:
                sw, sh = im.size
        w, h = ff.fit(sw, sh, int(quality * 16 / 9))
        if min(w, h) > quality:
            s = quality / min(w, h)
            w, h = ff.even(w * s), ff.even(h * s)
    return {"clips": clips, "texts": texts, "stickers": stickers, "audio": audio, "total": round(total, 3),
            "w": w, "h": h, "fit": p.get("fit") if p.get("fit") in ("crop", "blur", "fit") else "crop",
            "subs": bool(p.get("subs")), "duck": bool(p.get("duck", True))}


# ---- step 1: one clip -> a uniform piece ------------------------------------
def _fit(w: int, h: int, mode: str) -> str:
    if mode == "fit":
        return f"scale={w}:{h}:force_original_aspect_ratio=decrease,pad={w}:{h}:(ow-iw)/2:(oh-ih)/2:black,setsar=1"
    return edit.fit_filter(w, h, mode)


def _piece(c: dict, w: int, h: int, fit: str, dest: str, cancel=None, on_progress=None) -> None:
    n = max(1, int(round(c["len"] * FPS)))
    dur = n / FPS
    vf = []
    if c["kind"] == "image":
        args = ["-loop", "1", "-framerate", str(FPS), "-t", f"{dur:.3f}", "-i", c["path"]]
    else:
        args = ["-ss", f"{c['in']:.3f}", "-t", f"{c['out'] - c['in']:.3f}", "-i", c["path"]]
        if abs(c["speed"] - 1) > 0.01:
            vf.append(f"setpts=PTS/{c['speed']:.4f}")
    if c["zoom"] > 1.01:            # punch in: crop the middle, the fit below brings it back to size
        z = c["zoom"]
        vf.append(f"crop=iw/{z:.3f}:ih/{z:.3f}")
    vf.append(_fit(w, h, c["fit"] or fit))
    if c["kind"] == "image" and c["kenburns"]:      # a slow push in on a still
        vf.append(f"scale={w * 2}:{h * 2},zoompan=z='1+0.10*on/{n}':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)'"
                  f":d=1:s={w}x{h}:fps={FPS}")
    if c["mirror"]:
        vf.append("hflip")
    if c["look"]:
        vf.append(LOOKS[c["look"]])
    if abs(c["bright"]) > 0.005 or abs(c["contrast"] - 1) > 0.005 or abs(c["sat"] - 1) > 0.005:
        vf.append(f"eq=brightness={c['bright']:.3f}:contrast={c['contrast']:.3f}:saturation={c['sat']:.3f}")
    vf += [f"fps={FPS}", "format=yuv420p", f"tpad=stop_mode=clone:stop_duration={dur:.3f}"]
    graph = f"[0:v]{','.join(vf)},trim=end_frame={n},setpts=PTS-STARTPTS[v]"
    if c["kind"] == "video" and c["has_audio"] and not c["mute"] and c["volume"] > 0:
        af = edit._atempo(c["speed"]) if abs(c["speed"] - 1) > 0.01 else []
        af += [f"volume={c['volume']:.3f}", "aresample=48000", "aformat=channel_layouts=stereo",
               f"apad=whole_dur={dur:.3f}", f"atrim=0:{dur:.3f}", "asetpts=PTS-STARTPTS"]
        graph += f";[0:a]{','.join(af)}[a]"
    else:
        args += ["-f", "lavfi", "-t", f"{dur:.3f}", "-i", "anullsrc=r=48000:cl=stereo"]
        graph += ";[1:a]asetpts=PTS-STARTPTS[a]"
    ff.run(args + ["-filter_complex", graph, "-map", "[v]", "-map", "[a]", "-c:v", "libx264", "-preset", "veryfast",
                   "-crf", "15", "-r", str(FPS), "-c:a", "pcm_s16le", "-ar", "48000", "-t", f"{dur:.3f}", dest],
           total=dur, on_progress=on_progress, cancel=cancel)


# ---- text and sticker layers ------------------------------------------------
def text_layer(t: dict, w: int) -> np.ndarray | None:
    """A text item as one BGRA image (the page draws the same look)."""
    size = t["size"] * w
    fg = text.hex_rgb(t["color"], (255, 255, 255))
    style = t["style"]
    if style == "box":
        return text.lines_layer(t["text"], size, w * 0.9, fg=fg, bg=(0, 0, 0, 170), weight=t["weight"])
    if style == "color":
        return text.lines_layer(t["text"], size, w * 0.9, fg=fg, bg=text.hex_rgb(t["bg"]) + (255,), weight=t["weight"])
    if style == "shadow":
        return text.lines_layer(t["text"], size, w * 0.9, fg=fg, weight=t["weight"])
    f = text.font(size, t["weight"])
    lines = text.wrap(t["text"], f, w * 0.9)
    if not lines:
        return None
    sw = max(2, int(size * (0.09 if style == "outline" else 0.05)))
    asc, desc = f.getmetrics()
    lh = asc + desc + int(size * 0.1)
    m = int(size * 0.6)
    W = int(max(f.getlength(text.visual(l)) for l in lines)) + 2 * m
    H = lh * len(lines) + 2 * m
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    if style == "neon":
        from PIL import ImageFilter
        glow = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        dg = ImageDraw.Draw(glow)
        for i, l in enumerate(lines):
            v = text.visual(l)
            dg.text(((W - f.getlength(v)) / 2, m + i * lh), v, font=f, fill=fg + (255,), stroke_width=sw * 2,
                    stroke_fill=fg + (255,))
        img = Image.alpha_composite(img, glow.filter(ImageFilter.GaussianBlur(size * 0.18)))
    d = ImageDraw.Draw(img)
    for i, l in enumerate(lines):
        v = text.visual(l)
        x = (W - f.getlength(v)) / 2
        if style == "outline":
            d.text((x, m + i * lh), v, font=f, fill=fg + (255,), stroke_width=sw, stroke_fill=(0, 0, 0, 255))
        else:
            d.text((x, m + i * lh), v, font=f, fill=(255, 255, 255, 255))
    return text.to_bgra(img)


def sticker_layer(s: dict, w: int) -> np.ndarray:
    with Image.open(s["path"]) as im:
        im = im.convert("RGBA")
        tw = max(8, int(s["w"] * w))
        th = max(8, int(im.height * tw / im.width))
        return text.to_bgra(im.resize((tw, th), Image.LANCZOS))


def _layer_chain(idx: int, item: dict, lw: int, lh: int, w: int, h: int, src: str, out: str) -> str:
    """Filters that place a looped still (input idx) over `src` at the item's
    place and time, with its entrance/exit."""
    a, b, anim = item["start"], item["end"], item["anim"]
    cx, cy = item["x"] * w, item["y"] * h
    ch = f"[{idx}:v]format=rgba"
    if anim != "none":
        dd = min(AN, (b - a) / 3)
        ch += f",fade=t=in:st={a:.3f}:d={dd:.3f}:alpha=1,fade=t=out:st={b - dd:.3f}:d={dd:.3f}:alpha=1"
    x, y = f"{cx - lw / 2:.1f}", f"{cy - lh / 2:.1f}"
    if anim == "pop":
        dd = min(AN, (b - a) / 3)
        k = f"min(1,0.55+0.45*max(0,(t-{a:.3f}))/{dd:.3f})"
        ch += f",scale=w='max(2,{lw}*{k})':h='max(2,{lh}*{k})':eval=frame"
        x, y = f"{cx:.1f}-w/2", f"{cy:.1f}-h/2"
    elif anim == "slide":
        dd = min(AN, (b - a) / 3)
        y = f"{cy - lh / 2:.1f}+{h * 0.04:.1f}*max(0,1-(t-{a:.3f})/{dd:.3f})"
    ch += f"[L{idx}];[{src}][L{idx}]overlay=x='{x}':y='{y}':enable='between(t,{a:.3f},{b:.3f})':eval=frame[{out}]"
    return ch


# ---- step 2: the whole film -------------------------------------------------
def _join(n: int, clips: list[dict], kind: str) -> tuple[str, str]:
    """Filter text joining inputs 0..n-1 (video or audio) one after another."""
    parts, cur, t = [], "", 0.0
    for i, c in enumerate(clips):
        lab = f"[{i}:{'v' if kind == 'v' else 'a'}]"
        if kind == "v":
            parts.append(f"{lab}settb=AVTB,fps={FPS},format=yuv420p,setsar=1[p{i}]")
        else:
            parts.append(f"{lab}aformat=sample_rates=48000:channel_layouts=stereo,asetpts=PTS-STARTPTS[q{i}]")
        me = f"[p{i}]" if kind == "v" else f"[q{i}]"
        if i == 0:
            cur, t = me, c["len"]
            continue
        prev = clips[i - 1]["trans"]
        out = f"[{kind}j{i}]"
        if prev["type"] == "none":
            parts.append(f"{cur}{me}concat=n=2:v={1 if kind == 'v' else 0}:a={0 if kind == 'v' else 1}{out}")
            t += c["len"]
        elif kind == "v":
            parts.append(f"{cur}{me}xfade=transition={prev['type']}:duration={prev['dur']:.3f}:offset={t - prev['dur']:.3f}{out}")
            t += c["len"] - prev["dur"]
        else:
            parts.append(f"{cur}{me}acrossfade=d={prev['dur']:.3f}:c1=tri:c2=tri{out}")
            t += c["len"] - prev["dur"]
        cur = out
    return ";".join(parts), cur


def render(project: dict, out: str, progress=None, cancel=None) -> dict:
    P = normalize(project)
    clips, w, h, total = P["clips"], P["w"], P["h"], P["total"]
    tmp = tempfile.mkdtemp(prefix="studio-tl-", dir=os.path.dirname(os.path.abspath(out)))
    say = progress or (lambda p, m: None)
    try:
        pieces = []
        span = 0.45 if not P["subs"] else 0.35
        for i, c in enumerate(clips):
            if cancel is not None and cancel.is_set():
                raise ff.Cancelled()
            dest = os.path.join(tmp, f"piece{i}.mkv")
            say(span * i / len(clips), f"מכין קליפ {i + 1} מתוך {len(clips)}")
            _piece(c, w, h, P["fit"], dest, cancel,
                   lambda p, i=i: say(span * (i + p) / len(clips), f"מכין קליפ {i + 1} מתוך {len(clips)}"))
            c["len"] = max(1, int(round(c["len"] * FPS))) / FPS          # what the piece really holds
            pieces.append(dest)
        total = round(sum(c["len"] for c in clips) - sum(c["trans"]["dur"] for c in clips), 3)
        # the voice track alone first: captions are heard from it, music is mixed over it
        ins = [x for p in pieces for x in ("-i", p)]
        ag, acur = _join(len(pieces), clips, "a")
        voice = os.path.join(tmp, "voice.wav")
        ff.run(ins + ["-filter_complex", ag, "-map", acur, "-c:a", "pcm_s16le", voice], cancel=cancel)
        cues = []
        if P["subs"]:
            say(span, "מתמלל את הדיבור לכתוביות")
            ws = captions.words(voice, 0, total, lambda p, m: say(span + 0.15 * p, m), cancel)
            cues = captions.cues(ws)
        p0 = span + (0.15 if P["subs"] else 0)
        vg, vcur = _join(len(pieces), clips, "v")
        graph = [vg]
        args = list(ins)
        n_in = len(pieces)
        for k, t in enumerate(P["texts"]):
            lay = text_layer(t, w)
            if lay is None:
                continue
            png = os.path.join(tmp, f"text{k}.png")
            ff.imwrite(png, lay)
            args += ["-loop", "1", "-framerate", str(FPS), "-t", f"{total:.3f}", "-i", png]
            graph.append(_layer_chain(n_in, t, lay.shape[1], lay.shape[0], w, h, vcur.strip("[]"), f"vt{k}"))
            vcur, n_in = f"[vt{k}]", n_in + 1
        for k, s in enumerate(P["stickers"]):
            lay = sticker_layer(s, w)
            png = os.path.join(tmp, f"sticker{k}.png")
            ff.imwrite(png, lay)
            args += ["-loop", "1", "-framerate", str(FPS), "-t", f"{total:.3f}", "-i", png]
            graph.append(_layer_chain(n_in, s, lay.shape[1], lay.shape[0], w, h, vcur.strip("[]"), f"vs{k}"))
            vcur, n_in = f"[vs{k}]", n_in + 1
        if cues:
            lst = captions.burn_inputs(cues, w, total, os.path.join(tmp, "subs"))
            args += ["-f", "concat", "-safe", "0", "-i", lst]
            y = "H*0.86-h/2" if h > w else "H*0.88-h/2"
            graph.append(f"[{n_in}:v]format=rgba[subs];{vcur}[subs]overlay=(W-w)/2:{y}:eof_action=pass[vc]")
            vcur, n_in = "[vc]", n_in + 1
        # sound: the voice, plus music (quieter while someone speaks)
        args += ["-i", voice]
        vidx, n_in = n_in, n_in + 1
        mus = []
        for k, m in enumerate(P["audio"]):
            args += ["-i", m["path"]]
            d = m["out"] - m["in"]
            ch = (f"[{n_in}:a]atrim={m['in']:.3f}:{m['out']:.3f},asetpts=PTS-STARTPTS,"
                  f"aformat=sample_rates=48000:channel_layouts=stereo,volume={m['volume']:.3f}")
            if m["fade_in"] > 0:
                ch += f",afade=t=in:st=0:d={min(m['fade_in'], d / 2):.3f}"
            if m["fade_out"] > 0:
                ch += f",afade=t=out:st={max(0, d - m['fade_out']):.3f}:d={min(m['fade_out'], d):.3f}"
            ms = int(round(m["start"] * 1000))
            ch += f",adelay={ms}|{ms},apad=whole_dur={total:.3f},atrim=0:{total:.3f}[m{k}]"
            graph.append(ch)
            mus.append(f"[m{k}]")
            n_in += 1
        if mus:
            graph.append(f"{''.join(mus)}amix=inputs={len(mus)}:normalize=0:duration=longest[mall]" if len(mus) > 1
                         else f"{mus[0]}anull[mall]")
            if P["duck"]:
                graph.append(f"[{vidx}:a]asplit[vk][vsc];[mall][vsc]sidechaincompress=threshold=0.03:ratio=6:"
                             f"attack=30:release=400:makeup=1[mduck];[vk][mduck]amix=inputs=2:normalize=0:duration=first[aout]")
            else:
                graph.append(f"[{vidx}:a][mall]amix=inputs=2:normalize=0:duration=first[aout]")
        else:
            graph.append(f"[{vidx}:a]anull[aout]")
        graph.append(f"{vcur}format=yuv420p[vout]")
        if cancel is not None and cancel.is_set():
            raise ff.Cancelled()
        say(p0, "מרכיב את הסרטון")
        ff.run(args + ["-filter_complex", ";".join(graph), "-map", "[vout]", "-map", "[aout]",
                       "-c:v", "libx264", "-preset", "medium", "-crf", "19", "-pix_fmt", "yuv420p", "-r", str(FPS),
                       "-c:a", "aac", "-b:a", "192k", "-t", f"{total:.3f}", "-movflags", "+faststart", out],
               total=total, on_progress=lambda p: say(p0 + (1 - p0) * p, "מרכיב את הסרטון"), cancel=cancel)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    res = {"width": w, "height": h, "duration": round(total, 2), "clips": len(clips)}
    if cues:
        with open(out[:-4] + ".srt", "w", encoding="utf-8") as f:
            f.write(captions.srt(cues))
        res["srt"] = os.path.basename(out[:-4] + ".srt")
        res["captions"] = len(cues)
    return res
