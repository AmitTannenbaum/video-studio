"""Automatic captions from the speech in a video, on this computer.

Speech -> words with timings: faster-whisper running ivrit-ai's Hebrew
Whisper (large-v3-turbo, CTranslate2 build, Apache-2.0). It also handles
English and mixed speech. The model (about 1.6 GB) is downloaded once,
pinned and checked, on the first job that asks for captions.

Words -> short cues (one or two lines each) -> drawn with text.py, so
Hebrew comes out right to left in the app's own font."""
import hashlib
import json
import os
import subprocess
import threading

import numpy as np

from . import ff, text

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MODELS = os.environ.get("STUDIO_MODELS") or os.path.join(ROOT, "models")
DIR = os.path.join(MODELS, "whisper-he")
CACHE = os.path.join(ROOT, "data", "transcripts")
REPO = "ivrit-ai/whisper-large-v3-turbo-ct2"
REV = "72ad623a37947395efcc3933132353790e5a12f5"
FILES = {
    "config.json": "c805eff43fc2a1d00d5cfa315e4b2230895f34994257c185959808a116e7c4f0",
    "preprocessor_config.json": "654cf18d3e163b948ceaf9766da56ce0b52de265d58673cf61c9376f126bd499",
    "tokenizer.json": "297b13372ac43916285644fb9687add3cc62ee2a1adb60da3dc25cc94c1871fd",
    "vocabulary.json": "c69260f2ab26d659b7c398f9a2b2b48ed0df16c3b47d7326782fd9cba71690c1",
    "model.bin": "db2a2265aa012c16c7db9edda3d699c99f984efdd3f2e22a72a8ce7e9720f3a2",
}
SR = 16000
_NOWIN = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_lock = threading.Lock()
_model = None


class CaptionError(RuntimeError):
    pass


def installed() -> bool:
    try:
        import faster_whisper  # noqa: F401
    except Exception:
        return False
    return True


def ready() -> bool:
    return installed() and all(os.path.exists(os.path.join(DIR, f)) for f in FILES)


def _sha(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 22), b""):
            h.update(chunk)
    return h.hexdigest()


def ensure(progress=None) -> None:
    """Download the speech model once (resumable), checking every file."""
    if not installed():
        raise CaptionError("רכיב התמלול לא מותקן. הריצו שוב את install.bat")
    from .setup_comfy import SetupError, _download
    for name, digest in FILES.items():
        path = os.path.join(DIR, name)
        if os.path.exists(path):
            continue
        url = f"https://huggingface.co/{REPO}/resolve/{REV}/{name}"
        try:
            _download(url, path + ".dl", progress, 0.0, 0.3, "מודל התמלול (פעם אחת)")
        except SetupError as e:
            raise CaptionError(str(e))
        if _sha(path + ".dl") != digest:
            os.remove(path + ".dl")
            raise CaptionError(f"הקובץ {name} של מודל התמלול הגיע פגום. נסו שוב.")
        os.replace(path + ".dl", path)


def _load():
    global _model
    with _lock:
        if _model is None:
            from faster_whisper import WhisperModel
            threads = max(1, (os.cpu_count() or 4) - 1)
            try:
                import ctranslate2
                if ctranslate2.get_cuda_device_count() > 0:
                    m = WhisperModel(DIR, device="cuda", compute_type="int8_float16")
                    m.transcribe(np.zeros(SR, np.float32), language="he")   # CUDA libraries really load?
                    _model = m
            except Exception:
                _model = None
            if _model is None:
                _model = WhisperModel(DIR, device="cpu", compute_type="int8", cpu_threads=threads)
        return _model


def audio(path: str, start: float = 0.0, dur: float = 0.0, level: bool = False) -> np.ndarray:
    """16 kHz mono float samples through the bundled ffmpeg. `level`: even out
    the volume (quiet speech far from the mic is otherwise skipped as silence)."""
    cmd = [ff.exe(), "-v", "error", "-nostdin", "-ss", f"{max(0.0, start):.3f}"]
    if dur > 0:
        cmd += ["-t", f"{dur:.3f}"]
    cmd += ["-i", path, "-vn", "-ac", "1"]
    if level:
        cmd += ["-af", "dynaudnorm=f=200:g=11:p=0.9:m=100"]
    cmd += ["-ar", str(SR), "-f", "f32le", "-"]
    r = subprocess.run(cmd, capture_output=True, creationflags=_NOWIN)
    if r.returncode != 0:
        raise CaptionError("לא הצלחתי לקרוא את הקול מהסרטון")
    return np.frombuffer(r.stdout, np.float32).copy()


def _key(path: str, start: float, dur: float) -> str:
    st = os.stat(path)
    raw = f"{os.path.abspath(path)}|{st.st_size}|{int(st.st_mtime)}|{start:.2f}|{dur:.2f}|{REV}|lv2"
    return hashlib.sha1(raw.encode()).hexdigest()[:20]


def words(path: str, start: float = 0.0, dur: float = 0.0, progress=None, cancel=None) -> list[list]:
    """[[start, end, word], ...] with times relative to `start`. Cached on
    disk, so A/B variants of one ad transcribe once."""
    cache = os.path.join(CACHE, _key(path, start, dur) + ".json")
    if os.path.exists(cache):
        try:
            with open(cache, encoding="utf-8") as f:
                return json.load(f)
        except (OSError, ValueError):
            pass
    ensure(progress)
    a = audio(path, start, dur, level=True)
    total = len(a) / SR
    if total < 0.3:
        return []
    if progress:
        progress(0.3, "טוען את מודל התמלול")
    model = _load()
    segs, _ = model.transcribe(a, language="he", word_timestamps=True, vad_filter=True,
                               beam_size=5, condition_on_previous_text=False)
    out = []
    for s in segs:
        if cancel is not None and cancel.is_set():
            raise ff.Cancelled()
        for w in s.words or []:
            t = w.word.strip()
            if t and out and t[0] in "'׳-־\"״" and not w.word.startswith(" "):
                out[-1][2] += t                   # צ + 'ילי -> צ'ילי, הצפון + -מזרחי -> הצפון-מזרחי
                out[-1][1] = round(float(w.end), 3)
            elif t:
                out.append([round(float(w.start), 3), round(float(w.end), 3), t])
        if progress and total:
            progress(0.3 + 0.2 * min(1.0, s.end / total), f"מתמלל את הדיבור: {int(100 * min(1.0, s.end / total))}%")
    os.makedirs(CACHE, exist_ok=True)
    with open(cache, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False)
    return out


_END = (".", "?", "!", "…", ":")


def cues(ws: list[list], max_chars: int = 34, max_dur: float = 3.4, pause: float = 0.55) -> list[list]:
    """Group words into readable cues: break at sentence ends, pauses, or
    when a cue gets too long. [[start, end, text], ...]"""
    out, cur = [], []
    for w in ws:
        if cur:
            s = " ".join(x[2] for x in cur)
            if (len(s) + 1 + len(w[2]) > max_chars or w[1] - cur[0][0] > max_dur
                    or w[0] - cur[-1][1] > pause or (s.endswith(_END) and len(s) >= 12)):
                out.append([cur[0][0], cur[-1][1], s])
                cur = []
        cur.append(w)
    if cur:
        out.append([cur[0][0], cur[-1][1], " ".join(x[2] for x in cur)])
    for i, c in enumerate(out):                       # linger a little, never into the next cue
        nxt = out[i + 1][0] if i + 1 < len(out) else c[1] + 1.0
        c[1] = round(max(c[1], min(nxt, max(c[1] + 0.35, c[0] + 0.9))), 3)
        c[0] = round(c[0], 3)
    return out


def retime(cs: list[list], speed: float = 1.0, until: float = 0.0) -> list[list]:
    """Source-relative cues -> output time (speed change, cut at `until`)."""
    out = []
    for a, b, t in cs:
        a, b = a / speed, b / speed
        if until and a >= until:
            break
        out.append([a, min(b, until) if until else b, t])
    return out


def srt(cs: list[list]) -> str:
    def ts(x):
        ms = int(round(x * 1000))
        return f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d},{ms % 1000:03d}"
    return "".join(f"{i}\n{ts(a)} --> {ts(b)}\n{t}\n\n" for i, (a, b, t) in enumerate(cs, 1))


def layers(cs: list[list], w: int, size: float | None = None) -> list:
    """One drawn caption per cue: white bold text on a soft dark box."""
    size = size or w * 0.052
    return [text.lines_layer(t, size, w * 0.86, bg=(0, 0, 0, 170), weight=800) for _, _, t in cs]


class Track:
    """Captions to draw into frames we render ourselves (the ad builder)."""

    def __init__(self, cs: list[list], w: int, size: float | None = None):
        self.cues = cs
        self.layers = layers(cs, w, size)
        self.i = 0

    def at(self, t: float):
        """(layer, alpha) for time t; times only move forward."""
        while self.i < len(self.cues) and self.cues[self.i][1] <= t:
            self.i += 1
        if self.i < len(self.cues):
            a, b, _ = self.cues[self.i]
            if a <= t < b:
                k = min(1.0, (t - a) / 0.08, (b - t) / 0.08)
                return self.layers[self.i], max(0.0, k)
        return None, 0.0


def burn_inputs(cs: list[list], w: int, total: float, folder: str) -> str:
    """For the ffmpeg-only editor: every cue as a same-size transparent PNG,
    chained by an ffconcat list (blank PNG in the gaps). Returns the list path,
    to be fed with `-f concat -safe 0 -i` and overlaid."""
    os.makedirs(folder, exist_ok=True)
    ls = layers(cs, w)
    ch = max([L.shape[0] for L in ls if L is not None] or [2])
    ch += ch % 2
    blank = np.zeros((ch, w, 4), np.uint8)

    def canvas(L):
        c = blank.copy()
        if L is not None:
            h, lw = L.shape[:2]
            lw, x = min(lw, w), max(0, (w - L.shape[1]) // 2)
            y = (ch - h) // 2
            c[y:y + h, x:x + lw] = L[:, :lw]
        return c

    ff.imwrite(os.path.join(folder, "blank.png"), blank)
    lines, t = ["ffconcat version 1.0"], 0.0
    for i, ((a, b, _), L) in enumerate(zip(cs, ls)):
        a, b = max(a, t), min(b, total)
        if b - a < 0.04:
            continue
        if a - t > 0.001:
            lines += ["file 'blank.png'", f"duration {a - t:.3f}"]
        name = f"c{i:04d}.png"
        ff.imwrite(os.path.join(folder, name), canvas(L))
        lines += [f"file '{name}'", f"duration {b - a:.3f}"]
        t = b
    lines += ["file 'blank.png'", f"duration {max(0.04, total - t + 0.5):.3f}", "file 'blank.png'"]
    path = os.path.join(folder, "list.ffconcat")
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    return path
