"""Change the voice in a video or audio file, on this computer.

Timbre: OpenVoice V2's tone-color converter (MyShell, MIT), as ONNX
(about 130 MB, downloaded once, pinned and checked). It keeps the words,
timing and intonation and swaps the speaker's tone color for another:
one of the built-in voices, or the voice in an audio file you give it.
Pitch: ffmpeg (rubberband when present, else resample+tempo), so a man
can sound like a woman or a child, and back.
Effects (robot, radio, echo...) are plain ffmpeg filters and need no model.

The built-in voices are tone-color vectors (256 numbers each) kept in
voices.json; they were taken from recordings of the FLEURS dataset
(Google, CC-BY 4.0)."""
import hashlib
import json
import os
import subprocess
import threading

import numpy as np

from . import ff

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MODELS = os.environ.get("STUDIO_MODELS") or os.path.join(ROOT, "models")
DIR = os.path.join(MODELS, "openvoice")
REPO = "seasonstudio/openvoice_tone_clone_onnx"
REV = "abb763f5399bed4a70b79f65915259f285b1956b"
FILES = {
    "tone_color_extract_model.onnx": "a90ce9048c8ad43ef3ebeb15ea5a1837ffa28669d61d78f749ccc2a648710747",
    "tone_clone_model.onnx": "ea01c404712bc208694f79613488212e8cb7ad171c58361c22b645ca8b380197",
}
VOICES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "voices.json")
SR = 22050
N_FFT, HOP, WIN = 1024, 256, 1024
CHUNK = 20 * SR            # converted in pieces: memory stays flat on long videos
_NOWIN = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_lock = threading.Lock()
_sess = {}

# effects need no model; each is an ffmpeg audio filter
EFFECTS = {
    "robot": ("רובוט", "afftfilt=real='hypot(re,im)*sin(0)':imag='hypot(re,im)*cos(0)':win_size=512:overlap=0.75,"
                       "aecho=0.8:0.88:6:0.4"),
    "radio": ("רדיו / טלפון", "highpass=f=400,lowpass=f=3200,acompressor=threshold=-18dB:ratio=6,volume=1.6"),
    "echo": ("אולם / הד", "aecho=0.8:0.85:60|120:0.35|0.2"),
    "monster": ("מפלצת", "PITCH:0.62,aecho=0.8:0.7:20:0.3,bass=g=6"),
    "chipmunk": ("סנאי מצויר", "PITCH:1.75"),
    "deep": ("עמוק יותר", "PITCH:0.84"),
    "high": ("גבוה יותר", "PITCH:1.2"),
}


class VoiceError(RuntimeError):
    pass


def ready() -> bool:
    return all(os.path.exists(os.path.join(DIR, f)) for f in FILES)


def _sha(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 22), b""):
            h.update(chunk)
    return h.hexdigest()


def ensure(progress=None) -> None:
    """Download the voice model once (resumable), checking every file."""
    from .setup_comfy import SetupError, _download
    for name, digest in FILES.items():
        path = os.path.join(DIR, name)
        if os.path.exists(path):
            continue
        url = f"https://huggingface.co/{REPO}/resolve/{REV}/{name}"
        try:
            _download(url, path + ".dl", progress, 0.0, 0.25, "מודל הקולות (פעם אחת)")
        except SetupError as e:
            raise VoiceError(str(e))
        if digest and _sha(path + ".dl") != digest:
            os.remove(path + ".dl")
            raise VoiceError(f"הקובץ {name} של מודל הקולות הגיע פגום. נסו שוב.")
        os.replace(path + ".dl", path)


def voices() -> list[dict]:
    """The built-in voices: id, Hebrew name, gender, age, pitch (Hz)."""
    try:
        with open(VOICES, encoding="utf-8") as f:
            items = json.load(f)
    except (OSError, ValueError):
        return []
    return [{k: v for k, v in it.items() if k != "tone"} for it in items]


def effects() -> list[dict]:
    return [{"id": k, "name": v[0]} for k, v in EFFECTS.items()]


def _voice(vid: str) -> dict:
    with open(VOICES, encoding="utf-8") as f:
        for it in json.load(f):
            if it["id"] == vid:
                return it
    raise VoiceError("הקול שנבחר לא נמצא")


def _session(name: str):
    with _lock:
        if name not in _sess:
            import onnxruntime as ort
            so = ort.SessionOptions()
            so.intra_op_num_threads = max(1, (os.cpu_count() or 4) - 1)
            _sess[name] = ort.InferenceSession(os.path.join(DIR, name), so, providers=["CPUExecutionProvider"])
        return _sess[name]


def read(path: str, sr: int = SR, filters: str = "") -> np.ndarray:
    """Mono float samples through the bundled ffmpeg (optionally filtered)."""
    cmd = [ff.exe(), "-v", "error", "-nostdin", "-i", path, "-vn", "-ac", "1"]
    if filters:
        cmd += ["-af", filters]
    cmd += ["-ar", str(sr), "-f", "f32le", "-"]
    r = subprocess.run(cmd, capture_output=True, creationflags=_NOWIN)
    if r.returncode != 0:
        raise VoiceError("לא הצלחתי לקרוא את הקול מהקובץ")
    return np.frombuffer(r.stdout, np.float32).copy()


def has_audio(path: str) -> bool:
    try:
        return read(path, 8000).size > 800
    except VoiceError:
        return False


def spectrogram(y: np.ndarray) -> np.ndarray:
    """Linear magnitude spectrogram, as OpenVoice computes it: [513, T]."""
    pad = (N_FFT - HOP) // 2
    y = np.pad(y.astype(np.float32), (pad, pad), mode="reflect")
    win = (0.5 - 0.5 * np.cos(2 * np.pi * np.arange(WIN) / WIN)).astype(np.float32)   # periodic Hann
    n = 1 + (len(y) - N_FFT) // HOP
    idx = np.arange(N_FFT)[None, :] + HOP * np.arange(n)[:, None]
    spec = np.fft.rfft(y[idx] * win, axis=1)
    return np.sqrt(spec.real ** 2 + spec.imag ** 2 + 1e-6).T.astype(np.float32)


def pitch_hz(y: np.ndarray, sr: int = SR) -> float:
    """Median voice pitch (Hz) of the voiced parts; 0 when none is found."""
    n = 2048
    if len(y) < n * 2:
        return 0.0
    y = y[: sr * 60]
    rms = float(np.sqrt(np.mean(y ** 2))) or 1e-9
    lo, hi = int(sr / 350), int(sr / 65)
    out = []
    for s in range(0, len(y) - n, n // 2):
        fr = y[s: s + n] - y[s: s + n].mean()
        if np.sqrt((fr ** 2).mean()) < 0.5 * rms:
            continue
        f = np.fft.rfft(fr, 2 * n)
        ac = np.fft.irfft(f * np.conj(f))[:n]
        ac = ac / (ac[0] + 1e-9)
        k = lo + int(np.argmax(ac[lo:hi]))
        if ac[k] > 0.5:
            out.append(sr / k)
    return float(np.median(out)) if len(out) >= 3 else 0.0


def _speech(y: np.ndarray, sec: float = 0.03) -> np.ndarray:
    """Keep the loud parts only (simple energy gate), for a cleaner tone color."""
    n = int(SR * sec)
    k = len(y) // n
    if k < 4:
        return y
    fr = y[: k * n].reshape(k, n)
    e = np.sqrt((fr ** 2).mean(1))
    keep = e > max(1e-4, np.percentile(e, 90) * 0.12)
    return fr[keep].reshape(-1) if keep.sum() >= 10 else y


def tone_color(y: np.ndarray) -> np.ndarray:
    """The speaker's tone color (256 numbers), averaged over ~10 s pieces."""
    y = _speech(y)
    if len(y) < SR // 2:
        raise VoiceError("אין מספיק דיבור בקובץ כדי לזהות את הקול (צריך לפחות כמה שניות)")
    sess = _session("tone_color_extract_model.onnx")
    name = sess.get_inputs()[0].name
    seg = 10 * SR
    gs = []
    for s in range(0, len(y), seg):
        part = y[s: s + seg]
        if len(part) < SR or (gs and len(part) < 3 * SR):
            continue
        g = sess.run(None, {name: spectrogram(part).T[None]})[0]
        gs.append(g.reshape(-1))
    if not gs:
        g = sess.run(None, {name: spectrogram(y).T[None]})[0]
        gs.append(g.reshape(-1))
    return np.mean(gs, 0).astype(np.float32)


def _convert(y: np.ndarray, src: np.ndarray, dst: np.ndarray, tau: float, progress=None, p0=0.3, p1=0.9) -> np.ndarray:
    sess = _session("tone_clone_model.onnx")
    out = []
    pieces = list(range(0, len(y), CHUNK)) or [0]
    for i, s in enumerate(pieces):
        part = y[s: s + CHUNK]
        if len(part) < N_FFT:
            out.append(np.zeros(len(part), np.float32)); continue
        spec = spectrogram(part)
        r = sess.run(None, {"audio": spec[None], "audio_length": np.array([spec.shape[1]], np.int64),
                            "src_tone": src.reshape(1, 256, 1), "dest_tone": dst.reshape(1, 256, 1),
                            "tau": np.array([tau], np.float32)})[0].reshape(-1)
        r = r[: len(part)]
        if len(r) < len(part):
            r = np.pad(r, (0, len(part) - len(r)))
        out.append(r.astype(np.float32))
        if progress:
            progress(p0 + (p1 - p0) * (i + 1) / len(pieces), f"ממיר את הקול ({i + 1}/{len(pieces)})")
    return np.concatenate(out) if out else y


def _pitch_filter(factor: float) -> str:
    """Pitch up/down by `factor` keeping the speed."""
    if abs(factor - 1) < 0.01:
        return ""
    if ff.has_filter("rubberband"):
        return f"rubberband=pitch={factor:.4f}:formant=shifted"
    t = 1 / factor
    tempo = []
    while t > 2.0:
        tempo.append("atempo=2.0"); t /= 2
    while t < 0.5:
        tempo.append("atempo=0.5"); t /= 0.5
    tempo.append(f"atempo={t:.5f}")
    return f"asetrate={int(SR * factor)},aresample={SR}," + ",".join(tempo)


def _effect_filter(eid: str) -> str:
    if eid not in EFFECTS:
        raise VoiceError("האפקט שנבחר לא קיים")
    parts = []
    for p in EFFECTS[eid][1].split(","):
        parts.append(_pitch_filter(float(p[6:])) if p.startswith("PITCH:") else p)
    return ",".join(x for x in parts if x)


def _write_wav(y: np.ndarray, path: str) -> None:
    y = np.clip(y, -1, 1)
    pk = float(np.abs(y).max()) if y.size else 0
    if pk > 0.98:
        y = y * (0.98 / pk)
    r = subprocess.run([ff.exe(), "-v", "error", "-y", "-f", "f32le", "-ar", str(SR), "-ac", "1", "-i", "-", path],
                       input=y.astype(np.float32).tobytes(), capture_output=True, creationflags=_NOWIN)
    if r.returncode != 0:
        raise VoiceError("לא הצלחתי לשמור את הקול החדש")


def change(src_path: str, out_path: str, voice: str = "", effect: str = "", sample: str = "",
           pitch: float = 0.0, tau: float = 0.3, match_pitch: bool = True, progress=None) -> dict:
    """Change the voice of `src_path` (video or audio) and write `out_path`.

    voice: a built-in voice id; sample: an audio/video file whose voice to use;
    effect: an effects id (no model); pitch: semitones on top (-12..12).
    match_pitch: move the speaker's pitch to the new voice's (a man's voice to
    a woman's needs it: tone color alone changes the timbre, not the pitch).
    The picture is copied untouched. Returns {"seconds", "voice", "effect"}."""
    if not (voice or sample or effect or pitch):
        raise VoiceError("בחרו קול, אפקט או קובץ קול לחיקוי")
    if not has_audio(src_path):
        raise VoiceError("אין קול בסרטון הזה")
    factor = 2 ** (max(-12.0, min(12.0, float(pitch or 0))) / 12)
    target, name, want = None, "", 0.0
    if voice:
        v = _voice(voice)
        target, name, want = np.array(v["tone"], np.float32), v["name"], float(v.get("f0") or 0)
    if progress:
        progress(0.04, "קורא את הקול")
    if (voice or sample) and not ready():
        ensure(progress)
    if sample:
        if progress:
            progress(0.26, "לומד את הקול מהקובץ שנתתם")
        ref = read(sample, SR)
        target, name, want = tone_color(ref), "הקול מהקובץ", pitch_hz(ref)
    y = read(src_path, SR)
    shift = 1.0
    if match_pitch and want:
        have = pitch_hz(y)
        if have:
            shift = min(2.2, max(0.45, want / have))
            if abs(shift - 1) < 0.06:
                shift = 1.0
    factor *= shift
    pf = _pitch_filter(factor)
    if pf:
        y = read(src_path, SR, pf)
    secs = len(y) / SR
    if voice or sample:
        if progress:
            progress(0.28, "מזהה את הקול המקורי")
        src = tone_color(y)
        y = _convert(y, src, target, tau, progress)
    tmp = out_path + ".voice.wav"
    _write_wav(y, tmp)
    try:
        if effect:
            fx = out_path + ".fx.wav"
            r = subprocess.run([ff.exe(), "-v", "error", "-y", "-i", tmp, "-af", _effect_filter(effect), "-ar", str(SR), fx],
                               capture_output=True, creationflags=_NOWIN)
            if r.returncode != 0:
                raise VoiceError("האפקט נכשל")
            os.replace(fx, tmp)
        if progress:
            progress(0.94, "מחבר את הקול החדש לסרטון")
        _mux(src_path, tmp, out_path)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)
    return {"seconds": round(secs, 2), "voice": name, "effect": EFFECTS[effect][0] if effect else "",
            "pitch_shift": round(factor, 3)}


def _mux(src: str, wav: str, out: str) -> None:
    video = ff.probe(src).get("has_video")
    if video:
        cmd = [ff.exe(), "-v", "error", "-y", "-i", src, "-i", wav, "-map", "0:v:0", "-map", "1:a:0",
               "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", out]
    else:
        cmd = [ff.exe(), "-v", "error", "-y", "-i", wav, "-c:a", "aac", "-b:a", "192k", out]
    r = subprocess.run(cmd, capture_output=True, creationflags=_NOWIN)
    if r.returncode != 0:
        raise VoiceError("לא הצלחתי לחבר את הקול לסרטון: " + r.stderr.decode("utf-8", "replace")[-200:])
