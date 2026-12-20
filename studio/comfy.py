"""Full-body character replacement and prompt edits through a ComfyUI that
runs on THIS computer (Wan 2.2 Animate / VACE). Nothing leaves the machine:
only 127.0.0.1 / localhost addresses are accepted.

Two ways in:
  run_recipe() - the built-in jobs (recipes.py) on the ComfyUI that the
                 one-click install put next to the studio; started on demand.
  run()        - any workflow the user dropped in (editor or API format).
"""
import json
import os
import random
import shutil
import subprocess
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

from . import ff, recipes, wfconvert

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BUNDLE = os.environ.get("STUDIO_COMFY_DIR") or os.path.join(ROOT, "comfyui")
DEFAULT_URLS = ["http://127.0.0.1:8188", "http://127.0.0.1:8000"]   # portable / desktop app
VIDEO_EXT = (".mp4", ".webm", ".mov", ".mkv")
VIDEO_NODES = {"VHS_LoadVideo": "video", "LoadVideo": "file", "VHS_LoadVideoFFmpeg": "video"}
IMAGE_NODES = {"LoadImage": "image"}
TEXT_NODES = {"CLIPTextEncode": "text", "WanVideoTextEncode": "positive_prompt",
              "TextEncodeQwenImageEdit": "prompt", "PrimitiveStringMultiline": "value"}
_NOWIN = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_proc: subprocess.Popen | None = None


class ComfyError(RuntimeError):
    pass


# ---- talking to the server ----------------------------------------------
def _local(url: str) -> str:
    u = urllib.parse.urlparse(url.strip().rstrip("/"))
    if u.scheme != "http" or u.hostname not in ("127.0.0.1", "localhost", "::1"):
        raise ComfyError("כתובת ComfyUI חייבת להיות מקומית (http://127.0.0.1:PORT)")
    return f"http://{u.hostname}:{u.port or 8188}"


def _get(url: str, timeout: float = 8.0) -> bytes:
    with urllib.request.urlopen(url, timeout=timeout) as r:
        return r.read()


def _post_json(url: str, payload: dict, timeout: float = 60.0) -> dict:
    req = urllib.request.Request(url, json.dumps(payload).encode(), {"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "replace")
        try:
            j = json.loads(body)
        except ValueError:
            raise ComfyError("ComfyUI החזיר שגיאה: " + body[:300])
        msg = (j.get("error") or {}).get("message") or body[:200]
        bad = "; ".join(f"{k} ({v.get('class_type', '')}): " + ", ".join(
            f"{x.get('message', '')} {x.get('details', '')}".strip() for x in (v.get("errors") or []))
            for k, v in (j.get("node_errors") or {}).items())
        raise ComfyError(f"ComfyUI דחה את ה-workflow: {msg} {bad}".strip())


def find(url: str = "") -> dict | None:
    """-> {'url', 'vram_gb', 'device'} of a running local ComfyUI, or None."""
    for u in ([url] if url else []) + DEFAULT_URLS:
        try:
            base = _local(u)
            st = json.loads(_get(base + "/system_stats", 2.5))
            dev = (st.get("devices") or [{}])[0]
            return {"url": base, "device": dev.get("name", ""),
                    "vram_gb": round(dev.get("vram_total", 0) / 2 ** 30, 1)}
        except Exception:
            continue
    return None


# ---- the ComfyUI the studio installed -----------------------------------
def bundle_python() -> str:
    win = os.path.join(BUNDLE, ".venv", "Scripts", "python.exe")
    return win if os.name == "nt" else os.path.join(BUNDLE, ".venv", "bin", "python")


def bundle_ready() -> bool:
    return os.path.exists(os.path.join(BUNDLE, "ComfyUI", "main.py")) and os.path.exists(bundle_python()) \
        and os.path.exists(os.path.join(BUNDLE, "installed.json"))


def installed_kinds() -> list[str]:
    try:
        with open(os.path.join(BUNDLE, "installed.json"), encoding="utf-8") as f:
            return list(json.load(f).get("kinds") or [])
    except Exception:
        return []


def ensure_running(url: str = "", progress=None, cancel=None) -> dict:
    """A running ComfyUI: the one at `url`/the usual ports, else start ours."""
    global _proc
    srv = find(url)
    if srv:
        return srv
    if not bundle_ready():
        raise ComfyError("ComfyUI לא רץ, וההתקנה האוטומטית עוד לא בוצעה (לשונית 'מנוע והגדרות').")
    if _proc is None or _proc.poll() is not None:
        log = open(os.path.join(BUNDLE, "comfyui.log"), "ab")
        _proc = subprocess.Popen(
            [bundle_python(), "main.py", "--listen", "127.0.0.1", "--port", "8188", "--disable-auto-launch",
             "--preview-method", "none"],
            cwd=os.path.join(BUNDLE, "ComfyUI"), stdout=log, stderr=subprocess.STDOUT, creationflags=_NOWIN)
    t0 = time.time()
    while time.time() - t0 < 300:
        if cancel is not None and cancel.is_set():
            raise ff.Cancelled()
        if _proc.poll() is not None:
            raise ComfyError("ComfyUI נסגר מיד אחרי ההפעלה. פרטים בקובץ comfyui/comfyui.log")
        if progress:
            progress(0.01, "מפעיל את ComfyUI (בפעם הראשונה זה לוקח דקה-שתיים)")
        srv = find("http://127.0.0.1:8188")
        if srv:
            return srv
        time.sleep(2)
    raise ComfyError("ComfyUI לא עלה תוך 5 דקות. פרטים בקובץ comfyui/comfyui.log")


def stop_bundled() -> None:
    if _proc is not None and _proc.poll() is None:
        _proc.terminate()


# ---- workflows the user brings ------------------------------------------
def load_workflow(path: str) -> dict:
    try:
        with open(path, encoding="utf-8") as f:
            wf = json.load(f)
    except Exception as e:
        raise ComfyError(f"לא ניתן לקרוא את קובץ ה-workflow: {e}")
    check_workflow(wf)
    return wf


def check_workflow(wf) -> None:
    if wfconvert.is_ui(wf):
        return
    if not isinstance(wf, dict) or not wf or not all(
            isinstance(v, dict) and "class_type" in v for v in wf.values()):
        raise ComfyError("הקובץ אינו workflow של ComfyUI")


def _pseudo(wf: dict) -> dict:
    """Editor-format workflow -> {id: {class_type, inputs, _meta}} good enough
    for finding which slots it has (before a server is around to convert it)."""
    if not wfconvert.is_ui(wf):
        return wf
    nodes = list(wf["nodes"]) + [n for s in ((wf.get("definitions") or {}).get("subgraphs") or [])
                                 for n in s.get("nodes") or []]
    out = {}
    for i, n in enumerate(nodes):
        t = n.get("type", "")
        names = {**VIDEO_NODES, **IMAGE_NODES, **TEXT_NODES}
        ins = {names[t]: ""} if t in names else {}
        out[f"{i}"] = {"class_type": t, "inputs": ins, "_meta": {"title": n.get("title") or t}}
    return out


def _pick(wf: dict, classes: dict, marker: str, hints: tuple = ()) -> tuple[str, str] | None:
    """(node id, input name). A node titled with `marker` wins, then one whose
    title holds a hint word, then the first node of a known class."""
    cands = [(nid, n) for nid, n in wf.items() if n.get("class_type") in classes]
    for nid, n in wf.items():
        if marker.lower() in str((n.get("_meta") or {}).get("title", "")).lower():
            ins = n.get("inputs") or {}
            name = classes.get(n.get("class_type")) or next((k for k, v in ins.items() if isinstance(v, str)), None)
            if name:
                return nid, name
    if not cands:
        return None
    for nid, n in cands:
        title = str((n.get("_meta") or {}).get("title", "")).lower()
        if any(h in title for h in hints):
            return nid, classes[n["class_type"]]
    nid, n = sorted(cands, key=lambda kv: (len(kv[0]), kv[0]))[0]
    return nid, classes[n["class_type"]]


def slots(wf: dict) -> dict:
    """Which of video / image / prompt this workflow accepts."""
    wf = _pseudo(wf)
    neg = ("negative", "neg ", "שלילי")
    text = None
    for nid, n in wf.items():
        if n.get("class_type") in TEXT_NODES:
            title = str((n.get("_meta") or {}).get("title", "")).lower()
            if "studio_prompt" in title or (text is None and not any(w in title for w in neg)
                                            and isinstance((n.get("inputs") or {}).get(TEXT_NODES[n["class_type"]]), str)):
                text = (nid, TEXT_NODES[n["class_type"]])
                if "studio_prompt" in title:
                    break
    return {"video": _pick(wf, VIDEO_NODES, "studio_video"),
            "image": _pick(wf, IMAGE_NODES, "studio_image", ("ref", "character", "דמות")),
            "prompt": text}


# ---- one queued job -------------------------------------------------------
def _upload(base: str, path: str) -> str:
    name = f"studio_{uuid.uuid4().hex[:10]}{os.path.splitext(path)[1].lower()}"
    boundary = uuid.uuid4().hex
    with open(path, "rb") as f:
        data = f.read()
    body = (f'--{boundary}\r\nContent-Disposition: form-data; name="image"; filename="{name}"\r\n'
            f'Content-Type: application/octet-stream\r\n\r\n').encode() + data + \
           (f'\r\n--{boundary}\r\nContent-Disposition: form-data; name="overwrite"\r\n\r\ntrue\r\n'
            f'--{boundary}--\r\n').encode()
    req = urllib.request.Request(base + "/upload/image", body,
                                 {"Content-Type": f"multipart/form-data; boundary={boundary}"})
    with urllib.request.urlopen(req, timeout=300) as r:
        j = json.loads(r.read())
    return (j.get("subfolder") + "/" if j.get("subfolder") else "") + j["name"]


def _reseed(api: dict) -> None:
    for n in api.values():
        for k in ("seed", "noise_seed"):
            if isinstance((n.get("inputs") or {}).get(k), int):
                n["inputs"][k] = random.randint(1, 2 ** 31)
        if n.get("class_type") == "PrimitiveInt" and "seed" in str((n.get("_meta") or {}).get("title", "")).lower():
            n["inputs"]["value"] = random.randint(1, 2 ** 31)


def _queue(base: str, api: dict, dest: str, progress=None, cancel=None, timeout: float = 6 * 3600) -> str:
    """Queue `api`, wait, save its video to dest (+ext). -> the saved path."""
    pid = _post_json(base + "/prompt", {"prompt": api, "client_id": uuid.uuid4().hex}).get("prompt_id")
    if not pid:
        raise ComfyError("ComfyUI לא קיבל את המשימה")
    want = [k for k, v in api.items() if (v.get("_meta") or {}).get("title") == "studio_output"]
    t0 = time.time()
    while True:
        if cancel is not None and cancel.is_set():
            try:
                _post_json(base + "/interrupt", {})
            except Exception:
                pass
            raise ff.Cancelled()
        if time.time() - t0 > timeout:
            raise ComfyError("המשימה ב-ComfyUI לא הסתיימה בזמן")
        time.sleep(2.0)
        try:
            hist = json.loads(_get(base + "/history/" + pid)).get(pid)
        except Exception:
            continue
        if progress:
            progress(min(0.95, (time.time() - t0) / 900), f"{int((time.time() - t0) / 60)} דק'")
        if not hist:
            continue
        st = hist.get("status") or {}
        if st.get("status_str") == "error":
            msg = ""
            for m in st.get("messages") or []:
                if m and m[0] == "execution_error":
                    msg = f"{m[1].get('node_type', '')}: {m[1].get('exception_message', '')}"
            if "out of memory" in msg.lower() or "allocation" in msg.lower():
                msg += " - אין מספיק זיכרון בכרטיס המסך. נסו איכות 'מהיר' או סרטון קצר יותר."
            raise ComfyError("ComfyUI נכשל בעיבוד. " + msg.strip())
        outputs = hist.get("outputs") or {}
        order = want + [k for k in outputs if k not in want]
        files = [f for k in order for v in (outputs.get(k) or {}).values() if isinstance(v, list) for f in v
                 if isinstance(f, dict) and str(f.get("filename", "")).lower().endswith(VIDEO_EXT)]
        if files or st.get("completed"):
            if not files:
                raise ComfyError("ה-workflow הסתיים בלי קובץ וידאו. ודאו שיש בו צומת שמירת וידאו (Save Video / Video Combine).")
            f = files[0]
            q = urllib.parse.urlencode({"filename": f["filename"], "subfolder": f.get("subfolder", ""),
                                        "type": f.get("type", "output")})
            path = dest + os.path.splitext(f["filename"])[1]
            with open(path, "wb") as fh:
                fh.write(_get(base + "/view?" + q, 600))
            return path


def run(workflow_path: str, out: str, *, video: str = "", image: str = "", prompt: str = "",
        url: str = "", progress=None, cancel=None) -> dict:
    """A workflow the user brought: fill its video / image / prompt and run it once."""
    srv = ensure_running(url, progress, cancel)
    base = srv["url"]
    wf = load_workflow(workflow_path)
    if wfconvert.is_ui(wf):
        try:
            wf = wfconvert.convert(wf, json.loads(_get(base + "/object_info", 120)))
        except wfconvert.ConvertError as e:
            raise ComfyError(str(e))
    sl = slots(wf)
    if video:
        if not sl["video"]:
            raise ComfyError("ב-workflow אין צומת טעינת וידאו (Load Video)")
        wf[sl["video"][0]]["inputs"][sl["video"][1]] = _upload(base, video)
    if image:
        if not sl["image"]:
            raise ComfyError("ב-workflow אין צומת טעינת תמונה (Load Image)")
        wf[sl["image"][0]]["inputs"][sl["image"][1]] = _upload(base, image)
    if prompt and sl["prompt"]:
        wf[sl["prompt"][0]]["inputs"][sl["prompt"][1]] = prompt
    _reseed(wf)
    t0 = time.time()
    got = _queue(base, wf, out + ".comfy", progress, cancel)
    if video and not ff.probe(got)["has_audio"]:
        ff.mux_audio(got, video, out)       # generated clips come back silent
    else:
        os.replace(got, out)
    return {"engine": "comfyui", "device": srv["device"], "seconds": int(time.time() - t0)}


# ---- the built-in jobs ----------------------------------------------------
def run_recipe(kind: str, out: str, *, video: str, image: str = "", prompt: str = "", url: str = "",
               quality: str = "auto", max_seconds: float = 0, progress=None, cancel=None) -> dict:
    srv = ensure_running(url, progress, cancel)
    base = srv["url"]
    info = ff.probe(video)
    if not info["has_video"]:
        raise ComfyError("הקובץ שהועלה אינו סרטון קריא")
    dur = info["duration"] if not max_seconds else min(info["duration"], max_seconds)
    total = max(1, int(round(dur * recipes.FPS)))
    w, h = recipes.size_for(info["width"], info["height"], srv["vram_gb"], quality)
    try:
        oi = json.loads(_get(base + "/object_info", 120))
    except Exception as e:
        raise ComfyError(f"לא הצלחתי לקרוא את רשימת הצמתים מ-ComfyUI: {e}")
    missing = [c for c in ("WanAnimateToVideo", "VHS_LoadVideo", "PoseAndFaceDetection", "Sam2Segmentation")
               if kind == "character" and c not in oi]
    if missing:
        raise ComfyError("ב-ComfyUI חסרים תוספים: " + ", ".join(missing) + ". הריצו שוב את ההתקנה האוטומטית.")
    img_name = _upload(base, image) if image else ""
    segs = recipes.segments(total)
    tmpdir = tempfile.mkdtemp(prefix="studio-seg-")
    tmp_video = out + ".frames.mp4"
    wr = ff.Writer(tmp_video, w, h, recipes.FPS)
    kept = 0
    t0 = time.time()
    try:
        for i, (start, n, skip) in enumerate(segs):
            if cancel is not None and cancel.is_set():
                raise ff.Cancelled()
            seg = os.path.join(tmpdir, f"seg{i}.mp4")
            ff.run(["-ss", f"{start / recipes.FPS:.4f}", "-i", video, "-an", "-vf",
                    f"fps={recipes.FPS},scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h},"
                    f"setsar=1,tpad=stop_mode=clone:stop=-1", "-frames:v", str(n),
                    "-c:v", "libx264", "-crf", "14", "-pix_fmt", "yuv420p", seg])
            try:
                api = recipes.build(kind, oi, video=_upload(base, seg), image=img_name, prompt=prompt,
                                    width=w, height=h, frames=n, low_memory=recipes.low_vram(srv["vram_gb"]))
            except wfconvert.ConvertError as e:
                raise ComfyError(str(e))
            _reseed(api)

            def seg_progress(p, msg, i=i):
                if progress:
                    progress(min(0.97, (i + p) / len(segs)),
                             f"קטע {i + 1} מתוך {len(segs)} · {msg}")
            got = _queue(base, api, os.path.join(tmpdir, f"out{i}"), seg_progress, cancel)
            for j, fr in enumerate(ff.read_frames(got, w, h)):
                if j < skip:
                    continue
                if kept >= total:
                    break
                wr.write(fr)
                kept += 1
        wr.close()
    except BaseException:
        wr.close(ok=False)
        if os.path.exists(tmp_video):
            os.remove(tmp_video)
        raise
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)
    if kept == 0:
        raise ComfyError("ComfyUI לא החזיר פריימים")
    ff.mux_audio(tmp_video, video, out)
    return {"engine": recipes.RECIPES[kind]["title"], "device": srv["device"], "segments": len(segs),
            "seconds": int(time.time() - t0), "fps": recipes.FPS}
