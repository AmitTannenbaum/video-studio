"""Full-body character replacement and prompt edits through a ComfyUI that
runs on THIS computer (Wan 2.2 Animate / VACE). Nothing leaves the machine:
only 127.0.0.1 / localhost addresses are accepted.

The user exports their working workflow from ComfyUI in API format once; we
fill in the video, the character picture and the prompt and queue it.
"""
import json
import os
import random
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

from . import ff

DEFAULT_URLS = ["http://127.0.0.1:8188", "http://127.0.0.1:8000"]   # portable / desktop app
VIDEO_EXT = (".mp4", ".webm", ".mov", ".mkv")
# class_type -> name of the input that carries the file
VIDEO_NODES = {"VHS_LoadVideo": "video", "LoadVideo": "file", "VHS_LoadVideoFFmpeg": "video"}
IMAGE_NODES = {"LoadImage": "image"}
TEXT_NODES = {"CLIPTextEncode": "text", "WanVideoTextEncode": "positive_prompt",
              "TextEncodeQwenImageEdit": "prompt", "PrimitiveStringMultiline": "value"}


class ComfyError(RuntimeError):
    pass


def _local(url: str) -> str:
    u = urllib.parse.urlparse(url.strip().rstrip("/"))
    if u.scheme != "http" or u.hostname not in ("127.0.0.1", "localhost", "::1"):
        raise ComfyError("כתובת ComfyUI חייבת להיות מקומית (http://127.0.0.1:PORT)")
    return f"http://{u.hostname}:{u.port or 8188}"


def _get(url: str, timeout: float = 8.0) -> bytes:
    with urllib.request.urlopen(url, timeout=timeout) as r:
        return r.read()


def _post_json(url: str, payload: dict, timeout: float = 30.0) -> dict:
    req = urllib.request.Request(url, json.dumps(payload).encode(), {"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "replace")
        try:
            j = json.loads(body)
            msg = (j.get("error") or {}).get("message") or body
            bad = "; ".join(f"{k}: {(v.get('errors') or [{}])[0].get('message', '')} "
                            f"{(v.get('errors') or [{}])[0].get('details', '')}"
                            for k, v in (j.get("node_errors") or {}).items())
            raise ComfyError(f"ComfyUI דחה את ה-workflow: {msg} {bad}".strip())
        except ValueError:
            raise ComfyError("ComfyUI החזיר שגיאה: " + body[:300])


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


def load_workflow(path: str) -> dict:
    try:
        with open(path, encoding="utf-8") as f:
            wf = json.load(f)
    except Exception as e:
        raise ComfyError(f"לא ניתן לקרוא את קובץ ה-workflow: {e}")
    check_workflow(wf)
    return wf


def check_workflow(wf) -> None:
    if isinstance(wf, dict) and "nodes" in wf and "links" in wf:
        raise ComfyError("זה קובץ workflow רגיל. ב-ComfyUI בחרו: Workflow > Export (API) ושמרו את הקובץ הזה.")
    if not isinstance(wf, dict) or not wf or not all(
            isinstance(v, dict) and "class_type" in v for v in wf.values()):
        raise ComfyError("הקובץ אינו workflow של ComfyUI בפורמט API")


def _pick(wf: dict, classes: dict, marker: str, hints: tuple = ()) -> tuple[str, str] | None:
    """(node id, input name). A node titled with `marker` wins, then one whose
    title holds a hint word, then the first node of a known class."""
    cands = [(nid, n) for nid, n in wf.items() if n.get("class_type") in classes]
    titled = [(nid, n) for nid, n in wf.items()
              if marker.lower() in str((n.get("_meta") or {}).get("title", "")).lower()]
    for nid, n in titled:
        ins = n.get("inputs") or {}
        name = classes.get(n.get("class_type")) or next(
            (k for k, v in ins.items() if isinstance(v, str)), None)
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


def run(workflow_path: str, out: str, *, video: str = "", image: str = "", prompt: str = "",
        url: str = "", progress=None, cancel=None, timeout: float = 6 * 3600) -> dict:
    srv = find(url)
    if not srv:
        raise ComfyError("ComfyUI לא רץ במחשב. הפעילו אותו ונסו שוב.")
    base = srv["url"]
    wf = json.loads(json.dumps(load_workflow(workflow_path)))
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
    for n in wf.values():                       # a fresh result every run
        for k in ("seed", "noise_seed"):
            if isinstance((n.get("inputs") or {}).get(k), int):
                n["inputs"][k] = random.randint(1, 2 ** 31)
    pid = _post_json(base + "/prompt", {"prompt": wf, "client_id": uuid.uuid4().hex}).get("prompt_id")
    if not pid:
        raise ComfyError("ComfyUI לא קיבל את המשימה")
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
            mins = int((time.time() - t0) / 60)
            progress(min(0.95, 0.05 + (time.time() - t0) / 1800), f"ComfyUI מעבד ({mins} דק')")
        if not hist:
            continue
        st = hist.get("status") or {}
        if st.get("status_str") == "error":
            msg = ""
            for m in st.get("messages") or []:
                if m and m[0] == "execution_error":
                    msg = f"{m[1].get('node_type', '')}: {m[1].get('exception_message', '')}"
            raise ComfyError("ComfyUI נכשל בעיבוד. " + msg.strip())
        files = [f for o in (hist.get("outputs") or {}).values() for v in o.values()
                 if isinstance(v, list) for f in v
                 if isinstance(f, dict) and str(f.get("filename", "")).lower().endswith(VIDEO_EXT)]
        if files or st.get("completed"):
            if not files:
                raise ComfyError("ה-workflow הסתיים בלי קובץ וידאו. ודאו שיש בו צומת שמירת וידאו (Save Video / Video Combine).")
            f = files[-1]
            q = urllib.parse.urlencode({"filename": f["filename"], "subfolder": f.get("subfolder", ""),
                                        "type": f.get("type", "output")})
            tmp = out + ".comfy" + os.path.splitext(f["filename"])[1]
            with open(tmp, "wb") as fh:
                fh.write(_get(base + "/view?" + q, 600))
            if video and not ff.probe(tmp)["has_audio"]:
                ff.mux_audio(tmp, video, out)       # generated clips come back silent
            else:
                os.replace(tmp, out)
            return {"engine": "comfyui", "device": srv["device"], "seconds": int(time.time() - t0)}
