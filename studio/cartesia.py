"""High quality voices through the user's own Cartesia account (cartesia.ai).

The speech in a video is transcribed on this computer (captions.py) and every
line is spoken again by a Cartesia voice, placed at the time it was said. A
Cartesia voice can also be a clone of the person in the video, so edited text
comes out in their own voice. Only the text, and for a clone a short piece of
the speech, is sent to Cartesia. The API key is kept in data/settings.json on
this computer."""
from __future__ import annotations

import hashlib
import io
import json
import os
import time
import urllib.error
import urllib.request
import uuid
import wave

import numpy as np

from . import ff
from .voice import _NOWIN

API = os.environ.get("STUDIO_CARTESIA_URL", "https://api.cartesia.ai")
VERSION = "2026-08-14"
MODEL = "sonic-latest"
SR = 44100
PREVIEW = "שלום, ככה נשמע הקול שלי. אפשר לבחור אותי לסרטון שלכם."


class CartesiaError(RuntimeError):
    pass


def _key(key: str = "") -> str:
    return (key or os.environ.get("CARTESIA_API_KEY") or "").strip()


def _call(method: str, path: str, key: str, body: bytes | None = None, ctype: str = "application/json",
          timeout: float = 120) -> bytes:
    if not _key(key):
        raise CartesiaError("חסר מפתח של Cartesia. הדביקו אותו בלשונית \"מנוע והגדרות\".")
    req = urllib.request.Request(API + path, data=body, method=method, headers={
        "Cartesia-Version": VERSION, "Authorization": "Bearer " + _key(key), "Content-Type": ctype,
        "User-Agent": "video-studio"})
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            detail = e.read()[:300].decode("utf-8", "replace")
            if e.code in (429, 500, 502, 503, 504) and attempt < 2:
                time.sleep(2 + 3 * attempt)
                continue
            raise CartesiaError({
                401: "המפתח של Cartesia לא תקין. בדקו אותו בלשונית \"מנוע והגדרות\".",
                403: "המפתח של Cartesia לא מורשה לפעולה הזאת.",
                402: "נגמר הקרדיט בחשבון Cartesia.",
                404: "הקול לא נמצא בחשבון Cartesia.",
                429: "Cartesia עמוס כרגע. נסו שוב בעוד דקה.",
            }.get(e.code, f"Cartesia החזיר שגיאה ({e.code}): {detail}")) from None
        except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
            if attempt < 2:
                time.sleep(2 + 3 * attempt)
                continue
            raise CartesiaError("אין חיבור ל-Cartesia. בדקו את החיבור לאינטרנט.") from e
    raise CartesiaError("אין חיבור ל-Cartesia")


def check(key: str) -> None:
    """Raises CartesiaError if the key does not work."""
    _call("GET", "/voices?limit=1", key, timeout=20)


_voices_cache: dict = {}


def voices(key: str = "", refresh: bool = False) -> list[dict]:
    """Native Hebrew voices of the library plus the account's own voices (clones)."""
    k = _key(key)
    hit = _voices_cache.get(k)
    if hit and not refresh and time.time() - hit[0] < 600:
        return hit[1]
    out, seen = [], set()
    for query in ("language=he&limit=100", "is_owner=true&limit=100"):
        after = ""
        for _ in range(10):
            d = json.loads(_call("GET", "/voices?" + query + after, k, timeout=30))
            for v in d.get("data") or []:
                if v["id"] in seen or v.get("status", "active") != "active":
                    continue
                if not v.get("is_owner") and v.get("language") != "he":
                    continue                       # multilingual voices speak Hebrew with an accent
                seen.add(v["id"])
                out.append({"id": v["id"], "name": v.get("name") or "", "tagline": v.get("tagline") or "",
                            "gender": {"masculine": "m", "feminine": "f"}.get(v.get("gender") or "", ""),
                            "own": bool(v.get("is_owner"))})
            if not d.get("has_more") or not d.get("data"):
                break
            after = "&starting_after=" + d["data"][-1]["id"]
    out.sort(key=lambda v: (not v["own"], v["gender"] != "m", v["name"]))
    _voices_cache[k] = (time.time(), out)
    return out


def tts(text: str, voice_id: str, key: str = "", speed: float = 1.0) -> np.ndarray:
    """Hebrew speech as float samples at SR."""
    body = {"model_id": MODEL, "transcript": text, "voice": {"id": voice_id}, "language": "he",
            "output_format": {"container": "wav", "encoding": "pcm_s16le", "sample_rate": SR}}
    if abs(speed - 1.0) > 0.01:
        body["generation_config"] = {"speed": round(max(0.6, min(1.5, speed)), 2)}
    data = _call("POST", "/tts/bytes", key, json.dumps(body).encode())
    with wave.open(io.BytesIO(data)) as w:
        y = np.frombuffer(w.readframes(w.getnframes()), dtype="<i2").astype(np.float32) / 32768.0
        if w.getnchannels() > 1:
            y = y.reshape(-1, w.getnchannels()).mean(axis=1)
    return y


def preview(voice_id: str, folder: str, key: str = "") -> str:
    """A short sample of a voice, made once and kept."""
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, hashlib.sha1(voice_id.encode()).hexdigest()[:16] + ".wav")
    if not os.path.exists(path):
        _write_wav(tts(PREVIEW, voice_id, key), path)
    return path


def _write_wav(y: np.ndarray, path: str) -> None:
    tmp = path + ".tmp"
    with wave.open(tmp, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes((np.clip(y, -1, 1) * 32767).astype("<i2").tobytes())
    os.replace(tmp, path)


def read(path: str) -> np.ndarray:
    import subprocess
    p = subprocess.run([ff.exe(), "-v", "error", "-nostdin", "-i", path, "-vn", "-ac", "1", "-ar", str(SR),
                        "-f", "f32le", "-"], capture_output=True, creationflags=_NOWIN)
    if p.returncode != 0:
        raise CartesiaError("לא הצלחתי לקרוא את הקול מהסרטון")
    return np.frombuffer(p.stdout, dtype=np.float32).copy()


def _clip_for_clone(y: np.ndarray, cues: list, max_sec: float = 45.0) -> np.ndarray:
    """The spoken parts only, joined, up to max_sec: the clone learns from clean speech."""
    parts, total = [], 0
    for a, b, _ in cues:
        s, e = int(max(0, a - 0.05) * SR), int(min(len(y) / SR, b + 0.1) * SR)
        if e - s < SR * 0.4:
            continue
        parts.append(y[s:e])
        parts.append(np.zeros(int(SR * 0.25), np.float32))
        total += e - s
        if total >= max_sec * SR:
            break
    clip = np.concatenate(parts) if parts else y[: int(max_sec * SR)]
    peak = float(np.abs(clip).max() or 1)
    return clip[: int(max_sec * SR)] * min(4.0, 0.9 / peak)


def clone(y: np.ndarray, cues: list, name: str, key: str = "") -> str:
    """Instant clone of the speaker in the video. Returns the new voice id."""
    clip = _clip_for_clone(y, cues)
    if len(clip) < SR * 4:
        raise CartesiaError("יש פחות מ-4 שניות של דיבור בסרטון, זה לא מספיק כדי לשכפל את הקול")
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes((np.clip(clip, -1, 1) * 32767).astype("<i2").tobytes())
    bound = uuid.uuid4().hex
    parts = []
    for field, val in (("name", name), ("language", "he"), ("description", "נוצר בסטודיו וידאו מקומי")):
        parts.append(f'--{bound}\r\nContent-Disposition: form-data; name="{field}"\r\n\r\n{val}\r\n'.encode())
    parts.append(f'--{bound}\r\nContent-Disposition: form-data; name="clip"; filename="clip.wav"\r\n'
                 f'Content-Type: audio/wav\r\n\r\n'.encode() + buf.getvalue() + b"\r\n")
    parts.append(f"--{bound}--\r\n".encode())
    d = json.loads(_call("POST", "/voices/clone", key, b"".join(parts), "multipart/form-data; boundary=" + bound))
    _voices_cache.clear()
    return d["id"]


def _fit(y: np.ndarray, room: float) -> np.ndarray:
    """Speed speech up (never more than 1.6x) so it ends within `room` seconds."""
    have = len(y) / SR
    if have <= room or room <= 0.2:
        return y
    import subprocess
    f = min(1.6, have / room)
    p = subprocess.run([ff.exe(), "-v", "error", "-nostdin", "-f", "f32le", "-ar", str(SR), "-ac", "1", "-i", "-",
                        "-af", f"atempo={f:.4f}", "-f", "f32le", "-"], input=y.astype(np.float32).tobytes(),
                       capture_output=True, creationflags=_NOWIN)
    return np.frombuffer(p.stdout, dtype=np.float32).copy() if p.returncode == 0 and p.stdout else y


def _rms(y: np.ndarray) -> float:
    if not len(y):
        return 0.0
    loud = np.abs(y) > 0.01
    return float(np.sqrt(np.mean(np.square(y[loud] if loud.sum() > SR * 0.1 else y))))


def speak(src: str, out: str, cues: list, voice_id: str, key: str = "", only: list | None = None,
          keep_rest: bool = True, progress=None, cancel=None) -> dict:
    """Say `cues` ([start, end, text]) with a Cartesia voice at their times.

    only:      indexes of the lines to say again (None = all of them).
    keep_rest: True keeps the original sound outside those lines (edited text);
               False replaces the whole sound track (a different voice)."""
    from . import voice as localvoice
    prog = progress or (lambda p, m: None)
    y = read(src)
    dur = len(y) / SR
    want = set(range(len(cues))) if only is None else set(only)
    # an emptied line is silenced when the rest is kept; otherwise there is nothing to say for it
    todo = [i for i in range(len(cues)) if i in want and (keep_rest or str(cues[i][2]).strip())]
    if not todo:
        raise CartesiaError("אין שורות להקריא")
    base = y.copy() if keep_rest else np.zeros_like(y)
    fade = int(SR * 0.04)
    for n, i in enumerate(todo):
        if cancel is not None and (cancel.is_set() if hasattr(cancel, "is_set") else cancel()):
            raise CartesiaError("בוטל")
        a, b, text = float(cues[i][0]), float(cues[i][1]), str(cues[i][2]).strip()
        prog(0.05 + 0.85 * n / len(todo), f"מקריא שורה {n + 1} מתוך {len(todo)}")
        nxt = min([float(c[0]) for c in cues if float(c[0]) > a + 0.01] + [dur])
        room = max(b - a, nxt - a - 0.08)
        s = int(a * SR)
        if not text and not keep_rest:
            continue
        if keep_rest:                                  # silence what was said here before
            e = min(len(base), int(b * SR) + fade)
            ref = _rms(y[s:e])
            ramp = np.linspace(1, 0, fade, dtype=np.float32)
            base[max(0, s - fade):s] *= ramp[: s - max(0, s - fade)]
            base[s:e] = 0
            if e < len(base):
                k = min(fade, len(base) - e)
                base[e:e + k] *= ramp[::-1][:k]
        else:
            ref = _rms(y[s:int(b * SR)])
        if not text:
            continue
        t = tts(text, voice_id, key)
        t = t[np.argmax(np.abs(t) > 0.005):] if np.any(np.abs(t) > 0.005) else t   # no lead-in silence
        t = _fit(t, room)
        if ref > 0.003:
            t = t * min(4.0, ref / max(_rms(t), 1e-4))
        e = min(len(base), s + len(t))
        base[s:e] += t[: e - s]
    prog(0.92, "מחבר את הקול לסרטון")
    wav = out[:-4] + ".speech.wav"
    try:
        _write_wav(np.clip(base, -1, 1), wav)
        localvoice._mux(src, wav, out)
    finally:
        if os.path.exists(wav):
            os.remove(wav)
    return {"lines": sum(1 for i in todo if str(cues[i][2]).strip()), "removed": sum(1 for i in todo if not str(cues[i][2]).strip())}
