"""Change a video with ffmpeg only: trim, reframe, speed, look, sound, caption.
Runs on any computer."""
import os
import shutil

from . import captions, ff, text

SIZES = {"9:16": (1080, 1920), "1:1": (1080, 1080), "4:5": (1080, 1350), "16:9": (1920, 1080)}
LOOKS = {
    "vivid": "eq=saturation=1.35:contrast=1.08",
    "bw": "hue=s=0,eq=contrast=1.12",
    "warm": "colorbalance=rs=.08:gs=.02:bs=-.08:rm=.05:bm=-.05",
    "cool": "colorbalance=rs=-.06:bs=.08:rm=-.04:bm=.05",
    "cinema": "eq=contrast=1.12:saturation=0.9,colorbalance=rs=.04:bs=-.03:rh=-.02:bh=.05,vignette=PI/5",
    "vintage": "curves=preset=vintage,eq=saturation=0.85",
    "bright": "eq=brightness=0.06:gamma=1.12:saturation=1.1",
}


def fit_filter(w: int, h: int, mode: str = "crop") -> str:
    """Fill a w x h canvas: 'crop' cuts the overflow, 'blur' keeps the whole
    picture over a blurred copy of itself."""
    if mode == "blur":
        return (f"split[sa][sb];[sa]scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h},"
                f"scale={w // 8}:{h // 8},boxblur=6:2,scale={w}:{h},eq=brightness=-0.08[sbg];"
                f"[sb]scale={w}:{h}:force_original_aspect_ratio=decrease[sfg];"
                f"[sbg][sfg]overlay=(W-w)/2:(H-h)/2,setsar=1")
    return f"scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h},setsar=1"


def _atempo(speed: float) -> list[str]:
    out = []
    while speed > 2.0:
        out.append("atempo=2.0")
        speed /= 2.0
    while speed < 0.5:
        out.append("atempo=0.5")
        speed /= 0.5
    out.append(f"atempo={speed:.4f}")
    return out


def edit_video(src: str, out: str, o: dict, progress=None, cancel=None) -> dict:
    """o['subs']: burn captions made from the speech (Hebrew first) and save
    them next to the result as an .srt file."""
    info = ff.probe(src)
    if not info["has_video"]:
        raise RuntimeError("הקובץ שהועלה אינו סרטון קריא")
    start = max(0.0, float(o.get("start") or 0))
    end = float(o.get("end") or 0) or info["duration"]
    end = min(end, info["duration"]) if info["duration"] else end
    if end - start < 0.2:
        raise RuntimeError("טווח החיתוך קצר מדי")
    speed = min(4.0, max(0.25, float(o.get("speed") or 1)))
    aspect = o.get("aspect") or "orig"
    quality = int(o.get("quality") or 1080)
    if aspect in SIZES:
        w, h = SIZES[aspect]
        k = quality / 1080
        w, h = ff.even(w * k), ff.even(h * k)
        vf = [fit_filter(w, h, o.get("fit") or "crop")]
    else:
        w, h = ff.fit(info["width"], info["height"], int(quality * 16 / 9))
        vf = [f"scale={w}:{h},setsar=1"]
    if o.get("stabilize"):
        vf.insert(0, "deshake=rx=32:ry=32")
    if o.get("mirror"):
        vf.append("hflip")
    if o.get("look") in LOOKS:
        vf.append(LOOKS[o["look"]])
    if abs(speed - 1) > 0.01:
        vf.append(f"setpts=PTS/{speed:.4f}")
    out_dur = (end - start) / speed
    args = ["-ss", f"{start:.3f}", "-t", f"{end - start:.3f}", "-i", src]
    n_in = 1
    cap_png = subs_dir = None
    cues = []
    p0 = 0.0
    if o.get("subs"):
        if not info["has_audio"]:
            raise RuntimeError("אין בסרטון פס קול, אז אין ממה לייצר כתוביות")
        if o.get("cues"):                       # the user's own (edited) text, times in the source
            mine = [[float(c[0]) - start, float(c[1]) - start, str(c[2]).strip()] for c in o["cues"]
                    if str(c[2]).strip() and float(c[1]) > start and float(c[0]) < end]
            cues = captions.retime([[max(0.0, a), b, t] for a, b, t in mine], speed, out_dur)
        else:
            ws = captions.words(src, start, end - start, progress, cancel)
            cues = captions.retime(captions.cues(ws), speed, out_dur)
            p0 = 0.5
    caption = (o.get("caption") or "").strip()
    caption_pos = o.get("caption_pos")
    if cues and caption_pos not in ("top", "middle"):
        caption_pos = "top"                             # the bottom belongs to the speech captions
    if caption:
        layer = text.lines_layer(caption, w * 0.062, w * 0.84, bg=(0, 0, 0, 165))
        cap_png = out + ".cap.png"
        ff.imwrite(cap_png, layer)
        args += ["-loop", "1", "-i", cap_png]
        cap_idx, n_in = n_in, n_in + 1
    if cues:
        subs_dir = out + ".subs"
        lst = captions.burn_inputs(cues, w, out_dur, subs_dir)
        args += ["-f", "concat", "-safe", "0", "-i", lst]
        sub_idx, n_in = n_in, n_in + 1
    audio = o.get("audio") or "keep"
    music = o.get("music") or ""
    if audio == "replace" and music and os.path.exists(music):
        args += ["-stream_loop", "-1", "-i", music]
        mus_idx, n_in = n_in, n_in + 1
    else:
        mus_idx = None
        if audio == "replace":
            audio = "mute"
    graph = f"[0:v]{','.join(vf)}[v0]"
    vout = "[v0]"
    if cap_png:
        y = {"top": "H*0.10", "middle": "(H-h)/2"}.get(caption_pos, "H*0.80-h")
        graph += f";{vout}[{cap_idx}:v]overlay=(W-w)/2:{y}:shortest=1[v1]"
        vout = "[v1]"
    if cues:
        y = "H*0.86-h/2" if h > w else "H*0.88-h/2"
        graph += f";[{sub_idx}:v]format=rgba[subs];{vout}[subs]overlay=(W-w)/2:{y}:eof_action=pass[v2]"
        vout = "[v2]"
    maps = ["-map", vout]
    vol = min(3.0, max(0.0, float(o.get("volume") or 1)))
    if mus_idx is not None:
        graph += (f";[{mus_idx}:a]atrim=0:{out_dur:.3f},volume={vol:.2f},"
                  f"afade=t=out:st={max(0, out_dur - 0.6):.2f}:d=0.6[a]")
        maps += ["-map", "[a]"]
    elif audio == "keep" and info["has_audio"]:
        af = _atempo(speed) if abs(speed - 1) > 0.01 else []
        graph += f";[0:a]{','.join(af + [f'volume={vol:.2f}'])}[a]"
        maps += ["-map", "[a]"]
    args += ["-filter_complex", graph] + maps + [
        "-c:v", "libx264", "-preset", "medium", "-crf", "18", "-pix_fmt", "yuv420p", "-r", "30",
        "-c:a", "aac", "-b:a", "160k", "-t", f"{out_dur:.3f}", "-movflags", "+faststart", out]
    try:
        ff.run(args, total=out_dur, on_progress=(lambda p: progress(p0 + (1 - p0) * p, "מעבד וידאו")) if progress else None,
               cancel=cancel)
    finally:
        if cap_png and os.path.exists(cap_png):
            os.remove(cap_png)
        if subs_dir:
            shutil.rmtree(subs_dir, ignore_errors=True)
    res = {"width": w, "height": h, "duration": round(out_dur, 2)}
    if o.get("subs"):
        with open(out[:-4] + ".srt", "w", encoding="utf-8") as f:
            f.write(captions.srt(cues))
        res["srt"] = os.path.basename(out[:-4] + ".srt")
        res["captions"] = len(cues)
    return res
