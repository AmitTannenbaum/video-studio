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


NODES_SRC = os.path.join(os.path.dirname(os.path.abspath(__file__)), "comfy_nodes")


def sync_nodes() -> None:
    """Put the studio's own ComfyUI nodes (studio/comfy_nodes) into the
    bundled ComfyUI, so an update of the studio updates them too."""
    dest = os.path.join(BUNDLE, "ComfyUI", "custom_nodes")
    if not os.path.isdir(dest) or not os.path.isdir(NODES_SRC):
        return
    for name in os.listdir(NODES_SRC):
        src = os.path.join(NODES_SRC, name)
        if os.path.isdir(src):
            shutil.copytree(src, os.path.join(dest, name), dirs_exist_ok=True,
                            ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))


def ensure_running(url: str = "", progress=None, cancel=None) -> dict:
    """A running ComfyUI: the one at `url`/the usual ports, else start ours."""
    global _proc
    srv = find(url)
    if srv:
        return srv
    if not bundle_ready():
        raise ComfyError("ComfyUI לא רץ, וההתקנה האוטומטית עוד לא בוצעה (לשונית 'מנוע והגדרות').")
    if _proc is None or _proc.poll() is not None:
        try:
            sync_nodes()
        except OSError as e:
            print(f"[comfy] could not copy the studio's nodes: {e}")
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


def stop_bundled(wait: float = 0) -> None:
    if _proc is not None and _proc.poll() is None:
        _proc.terminate()
        if wait:
            try:
                _proc.wait(wait)
            except subprocess.TimeoutExpired:
                _proc.kill()
                _proc.wait(10)


def owns_server(srv: dict) -> bool:
    """The ComfyUI at srv is the one this studio started."""
    return _proc is not None and _proc.poll() is None and srv.get("url") == "http://127.0.0.1:8188"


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


def _reseed(api: dict, seed: int = 0) -> None:
    """A new seed, or `seed` everywhere (the same for every segment of one video)."""
    for n in api.values():
        for k in ("seed", "noise_seed"):
            if isinstance((n.get("inputs") or {}).get(k), int):
                n["inputs"][k] = seed or random.randint(1, 2 ** 31)
        if n.get("class_type") == "PrimitiveInt" and "seed" in str((n.get("_meta") or {}).get("title", "")).lower():
            n["inputs"]["value"] = seed or random.randint(1, 2 ** 31)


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
                msg += " - אין מספיק זיכרון בכרטיס המסך. נסו איכות 360p או קטע קצר יותר."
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
def _sharpen_up(fr, W: int, H: int):
    """A generated frame, enlarged to the output size: Lanczos plus a light
    unsharp mask, so edges (fingers, hair) do not go soft on the way up."""
    import cv2
    up = cv2.resize(fr, (W, H), interpolation=cv2.INTER_LANCZOS4)
    blur = cv2.GaussianBlur(up, (0, 0), 1.2)
    return cv2.addWeighted(up, 1.35, blur, -0.35, 0)


def out_size(src_w: int, src_h: int, w: int, h: int, max_side: int = 1920) -> tuple[int, int]:
    """The size to deliver: the source's, up to max_side, never below what was rendered."""
    f = min(src_w / w if w else 1, src_h / h if h else 1, max_side / max(w, h, 1))
    if f < 1.15:
        return w, h
    return int(round(w * f / 2)) * 2, int(round(h * f / 2)) * 2


def run_recipe(kind: str, out: str, *, video: str, image: str = "", prompt: str = "", url: str = "",
               quality: str = "auto", max_seconds: float = 0, target_embedding=None, models_dir: str = "",
               draft: bool = False, face_lock: bool = True, progress=None, cancel=None) -> dict:
    """target_embedding (character only): the face identity of the person to
    replace, from the studio's people scan; without it, the largest person."""
    srv = ensure_running(url, progress, cancel)
    base = srv["url"]
    info = ff.probe(video)
    if not info["has_video"]:
        raise ComfyError("הקובץ שהועלה אינו סרטון קריא")
    dur = info["duration"] if not max_seconds else min(info["duration"], max_seconds)
    total = max(1, int(round(dur * recipes.FPS)))
    w, h = recipes.size_for(info["width"], info["height"], srv["vram_gb"], "360" if draft else quality)
    W, H = out_size(info["width"], info["height"], w, h)

    def object_info():
        try:
            return json.loads(_get(base + "/object_info", 120))
        except Exception as e:
            raise ComfyError(f"לא הצלחתי לקרוא את רשימת הצמתים מ-ComfyUI: {e}")
    oi = object_info()
    follow = kind == "character" and target_embedding is not None
    notes = []
    if follow and recipes.PICK_NODE not in oi:
        if owns_server(srv):        # started before this version of the studio: start it again with our node
            if progress:
                progress(0.01, "מפעיל מחדש את ComfyUI עם הרכיב לבחירת דמות")
            stop_bundled(wait=30)
            srv = ensure_running(url, progress, cancel)
            base = srv["url"]
            oi = object_info()
        if recipes.PICK_NODE not in oi:
            follow = False
            notes.append("ComfyUI הזה לא כולל את רכיב בחירת הדמות, ולכן הוחלפה הדמות הגדולה בכל פריים")
    missing = [c for c in ("WanAnimateToVideo", "VHS_LoadVideo", "PoseAndFaceDetection", "Sam2Segmentation")
               if kind == "character" and c not in oi]
    if missing:
        raise ComfyError("ב-ComfyUI חסרים תוספים: " + ", ".join(missing) + ". הריצו שוב את ההתקנה האוטומטית.")
    img_name = _upload(base, image) if image else ""
    cuts = ff.scene_cuts(video, recipes.FPS, dur) if kind == "character" else []
    segs = recipes.chain(total, recipes.seg_len(srv["vram_gb"], w, h), cuts)
    lock = None             # the same face from the photo on the character in every frame
    if face_lock and kind == "character" and image and models_dir:
        from . import faceswap
        if faceswap.missing_models(models_dir):
            notes.append("נעילת הפנים דולגה כי מודלי הפנים לא מותקנים")
        else:
            try:
                lock = faceswap.FaceLock(models_dir, [image])
            except Exception as e:      # a lock that cannot start must not cost the whole render
                notes.append(f"נעילת הפנים דולגה: {e}")
    sx, sy = W / w, H / h
    seed = random.randint(1, 2 ** 31)       # one seed for the whole video: the same look in every segment
    tail = []                               # the last frames of the previous segment's result
    tmpdir = tempfile.mkdtemp(prefix="studio-seg-")
    tmp_video = out + ".frames.mp4"
    wr = ff.Writer(tmp_video, W, H, recipes.FPS)
    kept = seen = 0
    t0 = time.time()
    try:
        for i, (start, n, carry, end) in enumerate(segs):
            if cancel is not None and cancel.is_set():
                raise ff.Cancelled()
            seg = os.path.join(tmpdir, f"seg{i}.mp4")
            ff.run(["-ss", f"{start / recipes.FPS:.4f}", "-i", video, "-an", "-vf",
                    f"fps={recipes.FPS},scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h},"
                    f"setsar=1,tpad=stop_mode=clone:stop=-1", "-frames:v", str(n),
                    "-c:v", "libx264", "-crf", "14", "-pix_fmt", "yuv420p", seg])
            target, pts = "", None
            track = target_embedding is not None and models_dir and (follow or lock is not None)
            if track:           # where the chosen person is: for our node, and for the face lock
                if progress:
                    progress(min(0.97, i / len(segs)), f"קטע {i + 1} מתוך {len(segs)} · מאתר את הדמות שנבחרה")
                from . import faceswap
                pts = faceswap.face_points(models_dir, ff.read_frames(seg, w, h), target_embedding)
                seen += sum(p is not None for p in pts)
                if follow:
                    target = json.dumps({"points": pts})
            motion = ""
            if carry and tail and kind == "character":
                mp = os.path.join(tmpdir, f"motion{i}.mp4")
                mw = ff.Writer(mp, w, h, recipes.FPS, crf=8)
                for fr in tail:
                    mw.write(fr)
                mw.close()
                motion = _upload(base, mp)
            try:
                api = recipes.build(kind, oi, video=_upload(base, seg), image=img_name, prompt=prompt,
                                    width=w, height=h, frames=n, low_memory=recipes.low_vram(srv["vram_gb"]),
                                    target=target, motion=motion, draft=draft)
            except wfconvert.ConvertError as e:
                raise ComfyError(str(e))
            _reseed(api, seed)

            def seg_progress(p, msg, i=i):
                if progress:
                    progress(min(0.97, (i + p) / len(segs)),
                             f"קטע {i + 1} מתוך {len(segs)} · {msg}")
            got = _queue(base, api, os.path.join(tmpdir, f"out{i}"), seg_progress, cancel)
            frames = list(ff.read_frames(got, w, h))
            # the frames Wan returns start after the carried ones; a workflow that returns them too gets them dropped
            first = start + (recipes.CARRY if carry and (motion or len(frames) >= n) else 0)
            if motion and len(frames) >= n:
                frames = frames[recipes.CARRY:]
            if not frames:
                raise ComfyError("ComfyUI לא החזיר פריימים בקטע " + str(i + 1))
            mine = [(first + j, fr) for j, fr in enumerate(frames) if kept <= first + j < min(end, total)]
            tail = [fr for _, fr in mine[-recipes.CARRY:]]
            for idx, fr in mine:
                if (W, H) != (w, h):
                    fr = _sharpen_up(fr, W, H)
                if lock is not None:
                    p = pts[idx - start] if pts and idx - start < len(pts) else None
                    if track and p is None:
                        lock.prev = None        # the person is not seen here: leave the frame as Wan made it
                    else:
                        fr = lock.apply(fr, (p[0] * sx, p[1] * sy) if p else None)
                wr.write(fr)
                kept = idx + 1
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
    if follow and seen == 0:
        notes.append("הדמות שנבחרה לא זוהתה בקטע שעובד, ולכן הוחלפה הדמות הגדולה")
    ff.mux_audio(tmp_video, video, out)
    res = {"engine": recipes.RECIPES[kind]["title"], "device": srv["device"], "segments": len(segs),
           "seconds": int(time.time() - t0), "fps": recipes.FPS, "render": f"{w}x{h}"}
    if draft:
        res["draft"] = True
    if lock is not None:
        res["face_locked"] = lock.locked
    res["cuts"] = len(cuts)
    if notes:
        res["note"] = "; ".join(notes)
    return res
