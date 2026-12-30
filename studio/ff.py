"""ffmpeg helpers. The binary comes bundled with the imageio-ffmpeg pip
package, so nothing has to be installed on the machine by hand."""
import os
import re
import shutil
import subprocess

import numpy as np

_NOWIN = getattr(subprocess, "CREATE_NO_WINDOW", 0)   # no console flash on Windows
_exe = None


def exe() -> str:
    global _exe
    if _exe:
        return _exe
    p = os.environ.get("STUDIO_FFMPEG") or ""
    if not (p and os.path.exists(p)):
        try:
            import imageio_ffmpeg
            p = imageio_ffmpeg.get_ffmpeg_exe()
        except Exception:
            p = shutil.which("ffmpeg") or "ffmpeg"
    _exe = p
    return p


def even(n) -> int:
    n = int(round(n))
    return max(2, n - (n % 2))


_filters = {}


def has_filter(name: str) -> bool:
    """Whether the bundled ffmpeg was built with this filter (e.g. rubberband)."""
    if name not in _filters:
        try:
            r = subprocess.run([exe(), "-hide_banner", "-h", "filter=" + name], capture_output=True,
                               creationflags=_NOWIN, timeout=20)
            _filters[name] = r.returncode == 0 and b"Unknown filter" not in r.stdout + r.stderr
        except Exception:
            _filters[name] = False
    return _filters[name]


def probe(path: str) -> dict:
    """width/height (after rotation), fps, duration, has_audio."""
    r = subprocess.run([exe(), "-hide_banner", "-i", path], capture_output=True,
                       creationflags=_NOWIN)
    txt = r.stderr.decode("utf-8", "replace")
    info = {"width": 0, "height": 0, "fps": 0.0, "duration": 0.0, "has_audio": False,
            "has_video": False}
    m = re.search(r"Duration: (\d+):(\d+):([\d.]+)", txt)
    if m:
        info["duration"] = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
    for line in txt.splitlines():
        if "Video:" in line and not info["has_video"] and "attached pic" not in line:
            m = re.search(r"[ ,](\d{2,5})x(\d{2,5})[ ,\[]", line + " ")
            if m:
                info["width"], info["height"] = int(m.group(1)), int(m.group(2))
                info["has_video"] = True
            m = re.search(r"([\d.]+) fps", line) or re.search(r"([\d.]+) tbr", line)
            if m:
                info["fps"] = float(m.group(1))
        elif "Audio:" in line:
            info["has_audio"] = True
    m = re.search(r"rotation of (-?[\d.]+) degrees", txt)
    if m and abs(round(float(m.group(1)))) % 180 == 90:
        info["width"], info["height"] = info["height"], info["width"]
    if not info["fps"] or info["fps"] > 240:
        info["fps"] = 30.0
    return info


def fit(w: int, h: int, max_side: int) -> tuple[int, int]:
    """Scale (w,h) down so the long side is at most max_side; even numbers."""
    s = min(1.0, max_side / max(w, h)) if max_side else 1.0
    return even(w * s), even(h * s)


def read_frames(path: str, w: int, h: int, fps: float | None = None, vf: str | None = None,
                start: float | None = None, duration: float | None = None):
    """Yield BGR frames (h,w,3 uint8). ffmpeg applies rotation metadata itself."""
    cmd = [exe(), "-hide_banner", "-loglevel", "error"]
    if start:
        cmd += ["-ss", f"{start:.3f}"]
    cmd += ["-i", path]
    if duration:
        cmd += ["-t", f"{duration:.3f}"]
    chain = (vf + "," if vf else "") + f"scale={w}:{h}:flags=bicubic"
    cmd += ["-an", "-sn", "-vf", chain]
    if fps:
        cmd += ["-r", f"{fps:.5f}"]
    cmd += ["-f", "rawvideo", "-pix_fmt", "bgr24", "-"]
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                         bufsize=w * h * 3, creationflags=_NOWIN)
    n = w * h * 3
    try:
        while True:
            buf = p.stdout.read(n)
            if len(buf) < n:
                break
            yield np.frombuffer(buf, np.uint8).reshape(h, w, 3)
    finally:
        try:
            p.stdout.close()
        except Exception:
            pass
        p.kill() if p.poll() is None else None
        p.wait()


class Writer:
    """Raw BGR frames in, H.264 mp4 out (video only; see mux_audio)."""

    def __init__(self, path: str, w: int, h: int, fps: float, crf: int = 17, preset: str = "medium"):
        self.path, self.w, self.h = path, w, h
        self.err = open(path + ".log", "wb")
        self.p = subprocess.Popen(
            [exe(), "-y", "-hide_banner", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "bgr24",
             "-s", f"{w}x{h}", "-r", f"{fps:.5f}", "-i", "-", "-an", "-c:v", "libx264",
             "-preset", preset, "-crf", str(crf), "-pix_fmt", "yuv420p", "-movflags", "+faststart", path],
            stdin=subprocess.PIPE, stderr=self.err, creationflags=_NOWIN)

    def write(self, frame: np.ndarray):
        try:
            self.p.stdin.write(np.ascontiguousarray(frame, np.uint8).tobytes())
        except (BrokenPipeError, OSError):
            raise RuntimeError("ffmpeg נעצר בזמן הכתיבה: " + self._log())

    def _log(self) -> str:
        try:
            self.err.flush()
            with open(self.path + ".log", "rb") as f:
                return f.read().decode("utf-8", "replace")[-400:]
        except Exception:
            return ""

    def close(self, ok: bool = True):
        try:
            self.p.stdin.close()
        except Exception:
            pass
        rc = self.p.wait()
        msg = self._log()
        self.err.close()
        try:
            os.remove(self.path + ".log")
        except OSError:
            pass
        if ok and rc != 0:
            raise RuntimeError("ffmpeg נכשל: " + msg)


def run(args: list[str], total: float = 0.0, on_progress=None, cancel=None) -> None:
    """Run ffmpeg to completion, reporting 0..1 progress from -progress."""
    cmd = [exe(), "-y", "-hide_banner", "-loglevel", "error", "-nostdin", "-progress", "pipe:1"] + args
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=_NOWIN)
    import threading
    errbuf: list[bytes] = []
    t = threading.Thread(target=lambda: errbuf.append(p.stderr.read()), daemon=True)
    t.start()
    for raw in p.stdout:
        if cancel is not None and cancel.is_set():
            p.kill()
            break
        line = raw.decode("ascii", "replace").strip()
        if line.startswith("out_time_ms=") and total > 0 and on_progress:
            try:
                on_progress(min(1.0, int(line.split("=")[1]) / 1e6 / total))
            except ValueError:
                pass
    rc = p.wait()
    t.join(timeout=5)
    if cancel is not None and cancel.is_set():
        raise Cancelled()
    if rc != 0:
        raise RuntimeError("ffmpeg נכשל: " + (errbuf[0] if errbuf else b"").decode("utf-8", "replace")[-600:])


class Cancelled(Exception):
    pass


def mux_audio(video: str, audio_src: str, out: str, start: float = 0.0, fade_out: float = 0.0,
              duration: float = 0.0, volume: float = 1.0) -> None:
    """Copy the video stream of `video`, take the audio of `audio_src` (if it
    has any) and write `out`. Without audio the video is simply moved."""
    if not audio_src or not probe(audio_src)["has_audio"]:
        shutil.move(video, out)
        return
    af = []
    if abs(volume - 1.0) > 0.01:
        af.append(f"volume={volume:.2f}")
    if fade_out and duration > fade_out:
        af.append(f"afade=t=out:st={duration - fade_out:.2f}:d={fade_out:.2f}")
    args = ["-i", video]
    if start:
        args += ["-ss", f"{start:.3f}"]
    args += ["-i", audio_src, "-map", "0:v:0", "-map", "1:a:0", "-c:v", "copy", "-c:a", "aac",
             "-b:a", "160k"]
    if af:
        args += ["-af", ",".join(af)]
    args += ["-shortest", "-movflags", "+faststart", out]
    try:
        run(args)
        os.remove(video)
    except RuntimeError:
        shutil.move(video, out)     # audio could not be used - keep the picture


def imwrite(path: str, img) -> bool:
    """cv2.imwrite that also works for non-ASCII paths on Windows."""
    import cv2
    ok, buf = cv2.imencode(os.path.splitext(path)[1] or ".png", img)
    if ok:
        buf.tofile(path)
    return bool(ok)


def grab_frame(path: str, t: float, out_jpg: str, max_side: int = 960) -> bool:
    r = subprocess.run([exe(), "-y", "-hide_banner", "-loglevel", "error", "-ss", f"{max(0, t):.3f}",
                        "-i", path, "-frames:v", "1", "-vf",
                        f"scale='min({max_side},iw)':-2", "-q:v", "3", out_jpg],
                       capture_output=True, creationflags=_NOWIN)
    return r.returncode == 0 and os.path.exists(out_jpg)


def scene_cuts(path: str, fps: float, seconds: float = 0, thr: float = 0.3) -> list[int]:
    """Frame numbers (at `fps`) where the picture cuts to a new shot."""
    args = [exe(), "-hide_banner", "-nostdin", "-loglevel", "error"] + (["-t", f"{seconds:.3f}"] if seconds else []) + [
        "-i", path, "-an", "-vf", f"fps={fps},scale=160:-2,select='gt(scene,{thr})',metadata=print:file=-",
        "-f", "null", "-"]
    try:
        out = subprocess.run(args, capture_output=True, timeout=600, creationflags=_NOWIN).stdout.decode("ascii", "replace")
    except (OSError, subprocess.TimeoutExpired):
        return []
    cuts = []
    for tok in out.split():
        if tok.startswith("pts_time:"):
            try:
                c = int(round(float(tok[9:]) * fps))
            except ValueError:
                continue
            if c > 0 and (not cuts or c - cuts[-1] > 2):
                cuts.append(c)
    return cuts
