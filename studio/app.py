"""The local web app: http://127.0.0.1:7860 - never listens on the network."""
import hashlib
import json
import os
import re
import socket
import subprocess
import sys
import threading
import time
import urllib.request
import uuid
import webbrowser

from flask import Flask, abort, jsonify, request, send_from_directory

import atexit

from . import __version__, ad, captions, cartesia, comfy, edit, faceswap, ff, hw, setup_comfy, setup_models, timeline, update, voice, window
from .jobs import Jobs

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.environ.get("STUDIO_DATA") or os.path.join(ROOT, "data")
MODELS = os.environ.get("STUDIO_MODELS") or os.path.join(ROOT, "models")
FLOWS = os.environ.get("STUDIO_WORKFLOWS") or os.path.join(ROOT, "workflows")
UP, OUT = os.path.join(DATA, "uploads"), os.path.join(DATA, "outputs")
for d in (UP, OUT, MODELS, FLOWS):
    os.makedirs(d, exist_ok=True)

VIDEO = (".mp4", ".mov", ".m4v", ".webm", ".mkv", ".avi")
IMAGE = (".jpg", ".jpeg", ".png", ".webp", ".bmp")
AUDIO = (".mp3", ".m4a", ".wav", ".aac", ".ogg")
FLOW_KINDS = {"character": "character_replace.json", "edit": "video_edit.json"}

app = Flask(__name__, static_folder=os.path.join(os.path.dirname(__file__), "static"), static_url_path="/static")
app.config["MAX_CONTENT_LENGTH"] = 4 * 1024 ** 3
jobs = Jobs(os.path.join(DATA, "jobs.json"))
_people: dict[str, list] = {}
_settings_path = os.path.join(DATA, "settings.json")


def _settings() -> dict:
    try:
        with open(_settings_path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


@app.before_request
def _local_only():
    """Only this computer's browser may talk to the app (blocks other sites
    and DNS-rebinding tricks from reaching a localhost server)."""
    host = (request.host or "").split(":")[0]
    if host not in ("127.0.0.1", "localhost"):
        abort(403)
    origin = request.headers.get("Origin")
    if origin and request.method != "GET" and not re.fullmatch(r"https?://(127\.0\.0\.1|localhost)(:\d+)?", origin):
        abort(403)


@app.errorhandler(413)
def _too_big(e):
    return jsonify(error="הקובץ גדול מדי (עד 4GB)"), 413


def _err(msg: str, code: int = 400):
    return jsonify(error=msg), code


CHARS = os.path.join(os.path.dirname(__file__), "characters")      # the gallery that ships with the studio


def _chars_dir() -> str:
    return os.path.join(DATA, "characters")                         # the ones the user added


def _char_path(name: str) -> str:
    name = os.path.basename(name)
    for d in (_chars_dir(), CHARS):
        if os.path.isfile(os.path.join(d, name)):
            return os.path.join(d, name)
    return os.path.join(CHARS, name)


def _path(token: str, exts: tuple = ()) -> str:
    """'u:<file>' (upload), 'o:<file>' (earlier result) or 'c:<file>' (gallery
    character) -> a real path inside our folders."""
    m = re.fullmatch(r"([uoc]):([A-Za-z0-9_.-]+)", str(token or ""))
    if not m:
        return ""
    if m.group(1) == "c":
        p = _char_path(m.group(2))
    else:
        p = os.path.join(UP if m.group(1) == "u" else OUT, os.path.basename(m.group(2)))
    if not os.path.isfile(p) or (exts and not p.lower().endswith(exts)):
        return ""
    return p


@app.get("/")
def index():
    return send_from_directory(app.static_folder, "index.html", max_age=0)


@app.get("/fonts/<name>")
def fonts(name: str):
    return send_from_directory(os.path.join(os.path.dirname(__file__), "fonts"), os.path.basename(name), max_age=86400)


@app.get("/media/<kind>/<name>")
def media(kind: str, name: str):
    if kind not in ("u", "o", "p", "c", "v"):
        abort(404)
    if kind == "v":                              # voice previews
        return send_from_directory(os.path.join(os.path.dirname(voice.VOICES), "voices"), os.path.basename(name),
                                   max_age=3600)
    if kind == "c":
        p = _char_path(name)
        return send_from_directory(os.path.dirname(p), os.path.basename(p), max_age=3600)
    base = {"u": UP, "o": OUT, "p": os.path.join(DATA, "people")}[kind]
    return send_from_directory(base, os.path.basename(name), conditional=True,
                               as_attachment=request.args.get("dl") == "1")


def _flow_state(kind: str) -> dict:
    p = os.path.join(FLOWS, FLOW_KINDS[kind])
    if not os.path.exists(p):
        return {"ready": False}
    try:
        sl = comfy.slots(comfy.load_workflow(p))
        return {"ready": True, "video": bool(sl["video"]), "image": bool(sl["image"]), "prompt": bool(sl["prompt"])}
    except comfy.ComfyError as e:
        return {"ready": False, "error": str(e)}


def _bundle_state() -> dict:
    kinds = comfy.installed_kinds() if comfy.bundle_ready() else []
    running = any(j["kind"] == "setup" and j["status"] in ("queued", "running") for j in jobs.list())
    st = setup_comfy.check(["character", "edit"])
    return {"installed": kinds, "installing": running, "problems": st["problems"], "warnings": st["warnings"],
            "free_gb": st["free_gb"], "need_gb": st["need_gb"], "ram_gb": st["ram_gb"]}


@app.get("/api/status")
def status():
    return jsonify(hw=hw.summary(), comfy=comfy.find(_settings().get("comfy_url", "")), bundle=_bundle_state(),
                   comfy_url=_settings().get("comfy_url", ""),
                   models_missing=faceswap.missing_models(MODELS),
                   extras_missing=[m for m in faceswap.missing_models(MODELS, False)
                                   if m not in faceswap.missing_models(MODELS)],
                   workflows={k: _flow_state(k) for k in FLOW_KINDS},
                   captions={"installed": captions.installed(), "ready": captions.ready()},
                   voice={"ready": voice.ready()},
                   cartesia=_cartesia_state(),
                   update=update.state(),
                   version=__version__)


@app.post("/api/alive")
def alive():
    window.ping()
    return jsonify(ok=True)


@app.post("/api/update/check")
def update_check():
    return jsonify(update.check())


@app.post("/api/update")
def update_now():
    st = update.state()
    if not st.get("available"):
        return _err("אין עדכון חדש")
    if st.get("updating"):
        return _err("העדכון כבר רץ")
    if _busy():
        return _err("יש משימה שרצה עכשיו. חכו שתסתיים ואז עדכנו.")

    def go():
        try:
            update.run(progress=lambda m: update._state.update(message=m))
        except Exception:
            return                              # the error is in update.state() for the page
        comfy.stop_bundled()
        threading.Timer(0.5, os._exit, (0,)).start()   # the new version starts as soon as we are gone
    threading.Thread(target=go, daemon=True).start()
    return jsonify(ok=True)


def _save_settings(**kw) -> None:
    st = dict(_settings(), **kw)
    tmp = _settings_path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(st, f)
    os.replace(tmp, _settings_path)


@app.post("/api/settings")
def settings_save():
    o = request.get_json(silent=True) or {}
    if "cartesia_key" in o:
        key = str(o.get("cartesia_key") or "").strip()
        if key:
            try:
                cartesia.check(key)
            except cartesia.CartesiaError as e:
                return _err(str(e))
        _save_settings(cartesia_key=key)
        return jsonify(ok=True, cartesia=_cartesia_state())
    url = str(o.get("comfy_url") or "").strip()
    if url:
        try:
            url = comfy._local(url)
        except comfy.ComfyError as e:
            return _err(str(e))
    _save_settings(comfy_url=url)
    return jsonify(ok=True, comfy=comfy.find(url))


def _ckey() -> str:
    return _settings().get("cartesia_key", "") or os.environ.get("CARTESIA_API_KEY", "")


def _cartesia_state() -> dict:
    k = _ckey()
    return {"connected": bool(k), "masked": (k[:8] + "..." + k[-4:]) if len(k) > 16 else ("נשמר" if k else "")}


@app.get("/api/cartesia/voices")
def cartesia_voices():
    try:
        return jsonify(voices=cartesia.voices(_ckey(), refresh=request.args.get("refresh") == "1"))
    except cartesia.CartesiaError as e:
        return _err(str(e))


@app.get("/api/cartesia/preview/<vid>")
def cartesia_preview(vid: str):
    if not all(c.isalnum() or c == "-" for c in vid) or len(vid) > 64:
        abort(404)
    try:
        p = cartesia.preview(vid, os.path.join(DATA, "cartesia_previews"), _ckey())
    except cartesia.CartesiaError as e:
        return _err(str(e))
    return send_from_directory(os.path.dirname(p), os.path.basename(p), max_age=86400)


def _video_id(path: str) -> str:
    h = hashlib.sha1(str(os.path.getsize(path)).encode())
    with open(path, "rb") as f:
        h.update(f.read(1 << 20))
    return h.hexdigest()[:20]


def _speech_cues(tok: str, video: str, progress) -> list:
    """The transcript of the video: the one already made on the text tab, or a new one."""
    st = _tx.get(tok or "")
    if st and st.get("status") == "done":
        return st["cues"]
    ws = captions.words(video, 0.0, 0.0, lambda p, m: progress(0.3 * p, m))
    return [[round(a, 2), round(b, 2), t] for a, b, t in captions.cues(ws, max_chars=48, max_dur=5.0)]


def _speaker_voice(video: str, cues: list, key: str, fresh: bool = False) -> str:
    """A Cartesia clone of the person in the video, made once per video."""
    path = os.path.join(DATA, "cartesia_clones.json")
    try:
        with open(path, encoding="utf-8") as f:
            known = json.load(f)
    except Exception:
        known = {}
    vid = _video_id(video)
    if known.get(vid) and not fresh:
        return known[vid]
    known[vid] = cartesia.clone(cartesia.read(video), cues, "קול מהסרטון " + time.strftime("%d.%m %H:%M"), key)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(known, f)
    return known[vid]


@app.post("/api/workflow/<kind>")
def workflow_save(kind: str):
    if kind not in FLOW_KINDS:
        abort(404)
    f = request.files.get("file")
    if not f:
        return _err("לא נבחר קובץ")
    try:
        wf = json.loads(f.read().decode("utf-8-sig"))
        comfy.check_workflow(wf)
    except comfy.ComfyError as e:
        return _err(str(e))
    except Exception:
        return _err("הקובץ אינו JSON תקין")
    sl = comfy.slots(wf)
    if not sl["video"]:
        return _err("ב-workflow אין צומת טעינת וידאו (Load Video), אז אי אפשר להזין לו את הסרטון")
    if kind == "character" and not sl["image"]:
        return _err("ב-workflow אין צומת Load Image לתמונת הדמות החדשה")
    with open(os.path.join(FLOWS, FLOW_KINDS[kind]), "w", encoding="utf-8") as out:
        json.dump(wf, out, ensure_ascii=False, indent=1)
    return jsonify(ok=True, state=_flow_state(kind))


@app.delete("/api/workflow/<kind>")
def workflow_delete(kind: str):
    if kind not in FLOW_KINDS:
        abort(404)
    p = os.path.join(FLOWS, FLOW_KINDS[kind])
    if os.path.exists(p):
        os.remove(p)
    return jsonify(ok=True)


@app.post("/api/setup-models")
def setup_models_start():
    if any(j["kind"] == "models" and j["status"] in ("queued", "running") for j in jobs.list()):
        return _err("ההורדה כבר רצה")
    if not faceswap.missing_models(MODELS, False):
        return _err("מודלי הפנים כבר מותקנים")

    def fn(progress, cancel):
        return setup_models.download(progress, cancel)
    return jsonify(_public(jobs.add("models", "הורדת מודלי הפנים (כ-1.1GB, פעם אחת)", fn, "")))


@app.post("/api/setup-comfy")
def setup_start():
    st = _bundle_state()
    if st["installing"]:
        return _err("ההתקנה כבר רצה")
    if st["problems"]:
        return _err(" ".join(st["problems"]))

    def fn(progress, cancel):
        return setup_comfy.install(["character", "edit"], progress, cancel)
    j = jobs.add("setup", "התקנת מנוע מלא (ComfyUI + Wan)", fn, "")
    return jsonify(_public(j))


@app.post("/api/upload")
def upload():
    f = request.files.get("file")
    if not f or not f.filename:
        return _err("לא נבחר קובץ")
    ext = os.path.splitext(f.filename)[1].lower()
    kind = "video" if ext in VIDEO else "image" if ext in IMAGE else "audio" if ext in AUDIO else ""
    if not kind:
        return _err("סוג קובץ לא נתמך: " + ext)
    name = uuid.uuid4().hex[:16] + ext
    path = os.path.join(UP, name)
    f.save(path)
    info = {}
    if kind == "video":
        info = ff.probe(path)
        if not info["has_video"]:
            os.remove(path)
            return _err("לא הצלחתי לקרוא את הסרטון הזה")
    return jsonify(token="u:" + name, url="/media/u/" + name, kind=kind, name=f.filename, info=info)


@app.post("/api/people")
def people():
    """Who appears in the video, so the user can pick the one to replace."""
    token = (request.get_json(silent=True) or {}).get("video")
    video = _path(token, VIDEO)
    if not video:
        return _err("העלו סרטון קודם")
    if faceswap.missing_models(MODELS):
        return _err("מודלי הפנים עוד לא הותקנו. לחצו 'הורד את מודלי הפנים' בראש הלשונית")
    d = os.path.join(DATA, "people")
    os.makedirs(d, exist_ok=True)
    key = uuid.uuid4().hex[:8]
    sub = os.path.join(d, key)
    os.makedirs(sub)
    try:
        found = faceswap.find_people(MODELS, video, sub)
    except Exception as e:
        return _err(f"זיהוי הפנים נכשל: {e}", 500)
    for p in found:                        # flat names, so /media/p/<name> can serve them
        new = f"{key}_{p['thumb']}"
        os.replace(os.path.join(sub, p["thumb"]), os.path.join(d, new))
        p["thumb"] = "/media/p/" + new
    os.rmdir(sub)
    _people[token] = found
    return jsonify(people=[{"id": p["id"], "thumb": p["thumb"], "count": p["count"]} for p in found])


def _out_name(kind: str) -> str:
    return f"{kind}_{time.strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:4]}.mp4"


def _finish(out: str, res: dict) -> dict:
    """Poster frame + basic facts for the library."""
    info = ff.probe(out)
    thumb = out[:-4] + ".jpg"
    ff.grab_frame(out, min(1.0, info["duration"] / 2), thumb, 640)
    return dict(res or {}, width=info["width"], height=info["height"], duration=round(info["duration"], 2))


def _cast_passes(cast, video, out, *, prompt, url, quality, max_seconds, draft, progress, cancel,
                 face_lock=True) -> dict:
    """Full swap of several people: Wan replaces one person per pass, and each
    pass works on the previous pass's result."""
    cur, notes, res = video, [], {}
    try:
        for i, (person, refs) in enumerate(cast):
            dest = out if i == len(cast) - 1 else f"{out[:-4]}.pass{i}.mp4"

            def sub(p, msg, i=i):
                if progress:
                    progress((i + p) / len(cast), f"דמות {i + 1} מתוך {len(cast)} · {msg}")
            res = comfy.run_recipe("character", dest, video=cur, image=refs[0], prompt=prompt, url=url,
                                   quality=quality, max_seconds=max_seconds if i == 0 else 0, draft=draft,
                                   target_embedding=person["embedding"], models_dir=MODELS, face_lock=face_lock,
                                   progress=sub, cancel=cancel)
            if res.get("note"):
                notes.append(f"דמות {i + 1}: {res['note']}")
            if cur != video:
                os.remove(cur)
            cur = dest
    finally:
        if cur not in (video, out) and os.path.exists(cur):
            os.remove(cur)
    res = dict(res, passes=len(cast))
    res.pop("note", None)
    if notes:
        res["note"] = "; ".join(notes)
    return res


# ---- the character gallery ---------------------------------------------------
def _gallery() -> list[dict]:
    out = []
    for d, builtin in ((CHARS, True), (_chars_dir(), False)):
        try:
            with open(os.path.join(d, "characters.json"), encoding="utf-8") as f:
                items = json.load(f)
        except (OSError, ValueError):
            items = []
        for c in items:
            if os.path.isfile(os.path.join(d, c.get("file", ""))):
                out.append({"token": "c:" + c["file"], "url": "/media/c/" + c["file"], "name": c.get("name") or "",
                            "builtin": builtin, "kind": "image", "gender": c.get("gender", ""), "age": c.get("age", "")})
    out.sort(key=lambda c: c["builtin"])       # your own first
    return out


def _save_mine(items: list) -> None:
    os.makedirs(_chars_dir(), exist_ok=True)
    tmp = os.path.join(_chars_dir(), "characters.json.part")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(items, f, ensure_ascii=False, indent=1)
    os.replace(tmp, os.path.join(_chars_dir(), "characters.json"))


def _mine() -> list:
    try:
        with open(os.path.join(_chars_dir(), "characters.json"), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return []


@app.get("/api/characters")
def characters():
    return jsonify(characters=_gallery())


@app.post("/api/characters")
def character_add():
    """Keep a photo in the gallery: an image already uploaded (token) + a name."""
    o = request.get_json(silent=True) or {}
    src = _path(o.get("token"), IMAGE)
    if not src:
        return _err("העלו קודם תמונה של הדמות")
    import cv2
    import numpy as np
    img = cv2.imdecode(np.fromfile(src, np.uint8), cv2.IMREAD_COLOR)
    if img is None:
        return _err("לא הצלחתי לקרוא את התמונה")
    if not faceswap.missing_models(MODELS) and not faceswap.finder(MODELS).detect(img, 0.4):
        return _err("לא נמצאו פנים בתמונה. בחרו תמונה ברורה עם פנים גלויות.")
    h, w = img.shape[:2]
    k = min(1.0, 1600 / max(h, w))
    if k < 1:
        img = cv2.resize(img, (int(w * k), int(h * k)), interpolation=cv2.INTER_AREA)
    name = "mine_" + uuid.uuid4().hex[:10] + ".jpg"
    os.makedirs(_chars_dir(), exist_ok=True)
    ff.imwrite(os.path.join(_chars_dir(), name), img)
    items = _mine() + [{"file": name, "name": (o.get("name") or "").strip()[:60] or "הדמות שלי"}]
    _save_mine(items)
    return jsonify(character={"token": "c:" + name, "url": "/media/c/" + name, "name": items[-1]["name"], "builtin": False})


@app.delete("/api/characters/<name>")
def character_delete(name: str):
    name = os.path.basename(name)
    items = _mine()
    if not any(c.get("file") == name for c in items):
        return _err("אפשר למחוק רק דמויות שהוספתם בעצמכם")
    _save_mine([c for c in items if c.get("file") != name])
    try:
        os.remove(os.path.join(_chars_dir(), name))
    except OSError:
        pass
    return jsonify(ok=True)


# ---- the timeline editor --------------------------------------------------
PROJ = os.path.join(DATA, "projects")
CACHE = os.path.join(DATA, "cache")


def _pid(pid: str) -> str:
    return pid if re.fullmatch(r"[a-f0-9]{12}", str(pid or "")) else ""


@app.get("/api/projects")
def project_list():
    os.makedirs(PROJ, exist_ok=True)
    out = []
    for n in os.listdir(PROJ):
        if n.endswith(".json"):
            try:
                with open(os.path.join(PROJ, n), encoding="utf-8") as f:
                    pr = json.load(f)
                out.append({"id": n[:-5], "name": pr.get("name") or "פרויקט", "saved": os.path.getmtime(os.path.join(PROJ, n)),
                            "clips": len(pr.get("clips") or [])})
            except (OSError, ValueError):
                continue
    return jsonify(projects=sorted(out, key=lambda x: -x["saved"]))


@app.post("/api/projects")
def project_new():
    pid = uuid.uuid4().hex[:12]
    os.makedirs(PROJ, exist_ok=True)
    pr = {"name": "פרויקט חדש", "aspect": "9:16", "quality": 1080, "fit": "blur", "duck": True,
          "clips": [], "texts": [], "stickers": [], "audio": []}
    with open(os.path.join(PROJ, pid + ".json"), "w", encoding="utf-8") as f:
        json.dump(pr, f, ensure_ascii=False)
    return jsonify(id=pid, project=pr)


@app.get("/api/projects/<pid>")
def project_get(pid: str):
    path = os.path.join(PROJ, _pid(pid) + ".json")
    if not _pid(pid) or not os.path.exists(path):
        return _err("הפרויקט לא נמצא", 404)
    with open(path, encoding="utf-8") as f:
        return jsonify(id=pid, project=json.load(f))


@app.put("/api/projects/<pid>")
def project_save(pid: str):
    pr = request.get_json(silent=True)
    if not _pid(pid) or not isinstance(pr, dict):
        return _err("פרויקט לא תקין")
    data = json.dumps(pr, ensure_ascii=False)
    if len(data) > 2_000_000:
        return _err("הפרויקט גדול מדי")
    os.makedirs(PROJ, exist_ok=True)
    tmp = os.path.join(PROJ, pid + ".json.part")
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(data)
    os.replace(tmp, os.path.join(PROJ, pid + ".json"))
    return jsonify(ok=True)


@app.delete("/api/projects/<pid>")
def project_delete(pid: str):
    path = os.path.join(PROJ, _pid(pid) + ".json")
    if _pid(pid) and os.path.exists(path):
        os.remove(path)
    return jsonify(ok=True)


def _cached(token: str, tag: str, ext: str, make) -> object:
    """A picture made once per media file (filmstrip, waveform)."""
    src = _path(token)
    if not src:
        abort(404)
    os.makedirs(CACHE, exist_ok=True)
    name = f"{os.path.basename(src)}.{tag}.{ext}"
    dest = os.path.join(CACHE, name)
    if not os.path.exists(dest) or os.path.getmtime(dest) < os.path.getmtime(src):
        try:
            make(src, dest + ".part." + ext)
            os.replace(dest + ".part." + ext, dest)
        except Exception:
            abort(404)
    return send_from_directory(CACHE, name, max_age=86400)


@app.get("/api/filmstrip")
def filmstrip():
    """n frames of a video side by side, 90px high: the clip on the timeline."""
    n = int(_num_arg("n", 10, 2, 30))

    def make(src, dest):
        dur = max(ff.probe(src)["duration"], 0.1)
        ff.run(["-i", src, "-vf", f"fps={n / dur:.5f},scale=-2:90,tile={n}x1", "-frames:v", "1", "-q:v", "5", dest])
    return _cached(request.args.get("token"), f"strip{n}", "jpg", make)


@app.get("/api/wave")
def wave():
    def make(src, dest):
        ff.run(["-i", src, "-filter_complex", "aformat=channel_layouts=mono,showwavespic=s=1200x80:colors=#c4b5fd",
                "-frames:v", "1", dest])
    return _cached(request.args.get("token"), "wave", "png", make)


def _num_arg(name, default, lo, hi):
    try:
        return min(hi, max(lo, float(request.args.get(name, default))))
    except ValueError:
        return default


def _resolve_project(pr: dict) -> dict:
    """The page's project, with media tokens turned into paths."""
    out = dict(pr)
    out["clips"] = [dict(c, path=_path(c.get("src"), IMAGE if c.get("kind") == "image" else VIDEO))
                    for c in (pr.get("clips") or [])[:200]]
    out["stickers"] = [dict(x, path=_path(x.get("src"), IMAGE)) for x in (pr.get("stickers") or [])[:50]]
    out["audio"] = [dict(x, path=_path(x.get("src"), AUDIO + VIDEO)) for x in (pr.get("audio") or [])[:20]]
    out["texts"] = (pr.get("texts") or [])[:100]
    return out


_tx = {}                     # transcripts being made: video token -> state
_tx_lock = threading.Lock()


@app.post("/api/transcribe")
def transcribe():
    """What is said in the video, as editable lines with times. Runs in the
    background; poll GET /api/transcribe?video=..."""
    tok = (request.get_json(silent=True) or {}).get("video")
    video = _path(tok, VIDEO)
    if not video:
        return _err("העלו סרטון קודם")
    if not captions.installed():
        return _err("רכיב התמלול לא מותקן. הריצו שוב את install.bat")
    if not ff.probe(video)["has_audio"]:
        return _err("אין קול בסרטון הזה")
    with _tx_lock:
        st = _tx.get(tok)
        if st and st["status"] in ("running", "done"):
            return jsonify(st)
        st = _tx[tok] = {"status": "running", "progress": 0.0, "message": "מתחיל", "cues": [], "error": ""}

    def prog(p, m):
        st.update(progress=round(float(p), 3), message=m)

    def go():
        try:
            ws = captions.words(video, 0.0, 0.0, prog)
            st.update(cues=[[round(a, 2), round(b, 2), t] for a, b, t in captions.cues(ws, max_chars=48, max_dur=5.0)],
                      status="done", progress=1.0, message="")
        except Exception as e:
            st.update(status="error", error=str(e) or "התמלול נכשל")
    threading.Thread(target=go, daemon=True).start()
    return jsonify(st)


@app.get("/api/transcribe")
def transcribe_state():
    st = _tx.get(request.args.get("video") or "")
    return jsonify(st or {"status": "none"})


@app.get("/api/voices")
def voices_list():
    return jsonify(voices=voice.voices(), effects=voice.effects(), ready=voice.ready())


@app.post("/api/jobs")
def job_create():
    o = request.get_json(silent=True) or {}
    kind = o.get("type")
    if kind == "timeline":
        pr = _resolve_project(o.get("project") or {})
        if not any(c["path"] for c in pr["clips"]):
            return _err("אין בציר הזמן אף קליפ. הוסיפו סרטון או תמונה.")
        if pr.get("subs") and not captions.installed():
            return _err("רכיב הכתוביות האוטומטיות לא מותקן. הריצו שוב את install.bat")
        name = _out_name("edit")
        out = os.path.join(OUT, name)

        def fn(progress, cancel):
            return _finish(out, timeline.render(pr, out, progress, cancel))
        title = "עריכה: " + str((o.get("project") or {}).get("name") or "פרויקט")[:40]
        return jsonify(_public(jobs.add("edit", title, fn, name)))
    video = _path(o.get("video"), VIDEO)
    if not video:
        return _err("העלו סרטון קודם")
    name = _out_name(kind if kind in ("swap", "edit", "ad", "voice", "dub") else "x")
    if o.get("subs") and kind in ("edit", "ad") and o.get("engine") != "ai" and not captions.installed():
        return _err("רכיב הכתוביות האוטומטיות לא מותקן. הריצו שוב את install.bat")
    out = os.path.join(OUT, name)

    if kind == "swap":
        people = _people.get(o.get("video")) or []
        cast = []                               # several people, each with their own new character
        if o.get("cast") is not None:
            for c in (o.get("cast") or [])[:8]:
                p = next((x for x in people if isinstance(c, dict) and x["id"] == c.get("person")), None)
                r = [q for q in (_path(t, IMAGE) for t in (c.get("images") or [])[:6]) if q] if p else []
                if p and r and all(p is not x for x, _ in cast):
                    cast.append((p, r))
            if not cast:
                return _err("בחרו לפחות דמות אחת בסרטון ותנו לה דמות חדשה (מהגלריה או מתמונה)")
        refs = cast[0][1] if cast else [p for p in (_path(t, IMAGE) for t in (o.get("images") or [])[:6]) if p]
        if not refs:
            return _err("העלו תמונה של הדמות החדשה")
        if not o.get("consent"):
            return _err("יש לאשר שיש לכם זכות להשתמש בסרטון ובדמות")
        chosen = None                           # the person picked from the scan
        if isinstance(o.get("person"), int):
            chosen = next((p for p in _people.get(o.get("video")) or [] if p["id"] == o["person"]), None)
        if o.get("engine") == "wan":
            temb = chosen["embedding"] if chosen and len(people) > 1 else None
            flow = os.path.join(FLOWS, FLOW_KINDS["character"])
            prompt, url = (o.get("prompt") or "").strip(), _settings().get("comfy_url", "")
            quality, max_s = o.get("quality") or "auto", float(o.get("max_seconds") or 0)
            draft = bool(o.get("draft"))
            lock = o.get("face_lock", True) is not False
            if draft:                           # quick draft: smallest picture, fewer steps
                quality = "360"
            if len(cast) > 1:                   # one pass per person, each on the previous result
                if not ("character" in comfy.installed_kinds() and comfy.bundle_ready()):
                    return _err("החלפה של כמה דמויות דורשת את המנוע המלא המובנה. בלשונית 'מנוע והגדרות' לחצו 'התקן מנוע מלא'.")

                def fn(progress, cancel):
                    return _finish(out, _cast_passes(cast, video, out, prompt=prompt, url=url, quality=quality,
                                                     max_seconds=max_s, draft=draft, face_lock=lock,
                                                     progress=progress, cancel=cancel))
            elif os.path.exists(flow):            # the user's own workflow wins

                def fn(progress, cancel):
                    return _finish(out, comfy.run(flow, out, video=video, image=refs[0], prompt=prompt, url=url,
                                                  progress=progress, cancel=cancel))
            elif "character" in comfy.installed_kinds() and comfy.bundle_ready():

                def fn(progress, cancel):
                    return _finish(out, comfy.run_recipe("character", out, video=video, image=refs[0], prompt=prompt,
                                                         url=url, quality=quality, max_seconds=max_s,
                                                         target_embedding=temb, models_dir=MODELS, face_lock=lock,
                                                         draft=draft, progress=progress, cancel=cancel))
            else:
                return _err("המנוע המלא עוד לא הותקן. בלשונית 'מנוע והגדרות' לחצו 'התקן מנוע מלא'.")
            title = "החלפת דמות מלאה (Wan)" + (f" · {len(cast)} דמויות" if len(cast) > 1 else "") \
                + (" · טיוטה" if draft else "")
        else:
            if faceswap.missing_models(MODELS):
                return _err("מודלי הפנים עוד לא הותקנו. לחצו 'הורד את מודלי הפנים' בראש הלשונית")
            target, temb = o.get("target") or "largest", None
            if cast:
                target = "cast"
            elif target == "person":
                if not chosen:
                    return _err("בחרו את הדמות להחלפה מתוך הרשימה (אם הרשימה נעלמה, העלו את הסרטון שוב)")
                temb = chosen["embedding"]
            enhance = 0.85 if o.get("enhance") else 0.0
            if enhance and "gfpgan_1.4.onnx" in faceswap.missing_models(MODELS, False):
                enhance = 0.0
            side = int(o.get("max_side") or 1920)
            boost = int(o.get("boost") or 0)
            boost = boost if boost in (0, 1, 2, 4) else 0

            def fn(progress, cancel):
                return _finish(out, faceswap.swap_video(
                    MODELS, video, refs, out, target=target, target_embedding=temb,
                    cast=[(p["embedding"], r) for p, r in cast] or None, enhance=enhance,
                    occlusion=o.get("occlusion", True) is not False, max_side=side, boost=boost,
                    progress=progress, cancel=cancel))
            title = "החלפת פנים" + (f" · {len(cast)} דמויות" if len(cast) > 1 else "")

    elif kind == "edit":
        opts = {k: o.get(k) for k in ("start", "end", "aspect", "fit", "speed", "mirror", "look", "audio",
                                      "volume", "caption", "caption_pos", "quality", "stabilize", "subs")}
        if isinstance(o.get("cues"), list):          # captions with the user's own text
            try:
                opts["cues"] = [[float(c[0]), float(c[1]), str(c[2])[:300]] for c in o["cues"][:2000]]
            except (TypeError, ValueError, IndexError):
                return _err("הכתוביות שנשלחו לא תקינות")
            opts["subs"] = True
        opts["music"] = _path(o.get("music"), AUDIO + VIDEO)
        prompt = (o.get("prompt") or "").strip()
        if o.get("engine") == "ai":
            flow = os.path.join(FLOWS, FLOW_KINDS["edit"])
            if not prompt:
                return _err("כתבו מה לשנות בסרטון")
            url, img = _settings().get("comfy_url", ""), _path(o.get("image"), IMAGE)
            quality, max_s = o.get("quality") or "auto", float(o.get("max_seconds") or 0)
            if os.path.exists(flow):

                def fn(progress, cancel):
                    return _finish(out, comfy.run(flow, out, video=video, image=img, prompt=prompt, url=url,
                                                  progress=progress, cancel=cancel))
            elif "edit" in comfy.installed_kinds() and comfy.bundle_ready():

                def fn(progress, cancel):
                    return _finish(out, comfy.run_recipe("edit", out, video=video, image=img, prompt=prompt, url=url,
                                                         quality=quality, max_seconds=max_s,
                                                         progress=progress, cancel=cancel))
            else:
                return _err("המנוע המלא עוד לא הותקן. בלשונית 'מנוע והגדרות' לחצו 'התקן מנוע מלא'.")
            title = "עריכת AI: " + prompt[:40]
        else:
            def fn(progress, cancel):
                return _finish(out, edit.edit_video(video, out, opts, progress, cancel))
            title = "עריכת סרטון"

    elif kind == "ad":
        if not (o.get("app_name") or "").strip():
            return _err("כתבו את שם האפליקציה")
        opts = {k: o.get(k) for k in ("aspect", "duration", "start", "app_name", "hook", "benefits", "cta",
                                      "tagline", "store", "accent", "fit", "audio", "volume", "style", "subs")}
        opts["icon"] = _path(o.get("icon"), IMAGE)
        opts["screenshots"] = [p for p in (_path(t, IMAGE) for t in (o.get("screenshots") or [])[:5]) if p]
        opts["music"] = _path(o.get("music"), AUDIO + VIDEO)

        names = {"bold": "נועז", "clean": "נקי", "pop": "צבעוני"}
        styles = list(ad.STYLES) if o.get("variants") else [o.get("style") if o.get("style") in ad.STYLES else "bold"]
        made = []
        for st in styles:               # A/B: one job per look, same message
            name = _out_name("ad")
            path = os.path.join(OUT, name)
            op = dict(opts, style=st)

            def fn(progress, cancel, op=op, path=path):
                return _finish(path, ad.build_ad(video, path, op, progress, cancel))
            label = f" ({names[st]})" if len(styles) > 1 else ""
            made.append(jobs.add("ad", "פרסומת: " + opts["app_name"].strip()[:40] + label, fn, name))
        return jsonify(_public(made[0]))
    elif kind == "voice" and o.get("engine") == "cartesia":
        cv, key, tok = str(o.get("cvoice") or ""), _ckey(), o.get("video")
        if not key:
            return _err("חסר מפתח של Cartesia. הדביקו אותו בלשונית \"מנוע והגדרות\".")
        if not cv:
            return _err("בחרו קול מהרשימה")
        if not captions.installed():
            return _err("רכיב התמלול לא מותקן. הריצו שוב את install.bat")
        if not ff.probe(video)["has_audio"]:
            return _err("אין קול בסרטון הזה")

        def fn(progress, cancel):
            cues = _speech_cues(tok, video, progress)
            if not cues:
                raise cartesia.CartesiaError("לא נמצא דיבור בסרטון")
            r = cartesia.speak(video, out, cues, cv, key, keep_rest=False,
                               progress=lambda p, m: progress(0.3 + 0.7 * p, m), cancel=cancel)
            return _finish(out, r)
        title = "שינוי קול: " + (str(o.get("cvoice_name") or "")[:30] or "Cartesia")
    elif kind == "dub":
        key, tok = _ckey(), o.get("video")
        if not key:
            return _err("חסר מפתח של Cartesia. הדביקו אותו בלשונית \"מנוע והגדרות\".")
        cues, only = o.get("cues"), o.get("only")
        try:
            cues = [[float(a), float(b), str(t)[:300]] for a, b, t in cues][:2000]
            only = sorted({int(i) for i in only if 0 <= int(i) < len(cues)})
        except (TypeError, ValueError):
            return _err("הטקסט לא תקין. תמללו שוב.")
        if not only:
            return _err("לא שיניתם אף שורה. ערכו את הטקסט ואז נסו שוב.")
        cv = str(o.get("cvoice") or "speaker")

        def fn(progress, cancel):
            voice_id = cv
            if cv == "speaker":
                progress(0.02, "משכפל את הקול של הדובר")
                voice_id = _speaker_voice(video, cues, key)
            try:
                r = cartesia.speak(video, out, cues, voice_id, key, only=only, keep_rest=True,
                                   progress=progress, cancel=cancel)
            except cartesia.CartesiaError as e:
                if cv != "speaker" or "לא נמצא" not in str(e):
                    raise
                voice_id = _speaker_voice(video, cues, key, fresh=True)   # the clone was deleted in Cartesia
                r = cartesia.speak(video, out, cues, voice_id, key, only=only, keep_rest=True,
                                   progress=progress, cancel=cancel)
            if o.get("subs"):
                progress(0.95, "מוסיף כתוביות")
                tmp = out[:-4] + ".nosubs.mp4"
                os.replace(out, tmp)
                try:
                    r.update(edit.edit_video(tmp, out, {"cues": cues, "subs": True, "aspect": "orig", "audio": "keep"}))
                finally:
                    if os.path.exists(tmp):
                        os.remove(tmp)
            return _finish(out, r)
        title = "טקסט חדש בקול: " + ("הדובר" if cv == "speaker" else str(o.get("cvoice_name") or "")[:30])
    elif kind == "voice":
        vid, fx = str(o.get("voice") or ""), str(o.get("effect") or "")
        sample = _path(o.get("sample"), AUDIO + VIDEO) if o.get("sample") else None
        if o.get("sample") and not sample:
            return _err("קובץ הקול לחיקוי לא נמצא. העלו אותו שוב.")
        if vid and vid not in {v["id"] for v in voice.voices()}:
            return _err("הקול שנבחר לא קיים")
        if fx and fx not in voice.EFFECTS:
            return _err("האפקט שנבחר לא קיים")
        try:
            pitch = max(-12.0, min(12.0, float(o.get("pitch") or 0)))
        except (TypeError, ValueError):
            pitch = 0.0
        if not (vid or sample or fx or pitch):
            return _err("בחרו קול, אפקט או קובץ קול לחיקוי")
        if not ff.probe(video)["has_audio"]:
            return _err("אין קול בסרטון הזה")
        match = o.get("match_pitch", True) is not False

        def fn(progress, cancel):
            return _finish(out, voice.change(video, out, voice=vid, effect=fx, sample=sample or "", pitch=pitch,
                                             match_pitch=match, progress=progress))
        names = {v["id"]: v["name"] for v in voice.voices()}
        label = names.get(vid) or ("קול מקובץ" if sample else "") or voice.EFFECTS.get(fx, ("",))[0] or "שינוי גובה"
        title = "שינוי קול: " + label
    else:
        return _err("סוג משימה לא מוכר")

    return jsonify(_public(jobs.add(kind, title, fn, name)))


def _public(j: dict) -> dict:
    d = {k: j.get(k) for k in ("id", "kind", "title", "status", "progress", "message", "created", "error",
                               "result", "seconds")}
    if j["status"] == "done" and j["output"] and os.path.exists(os.path.join(OUT, j["output"])):
        d.update(token="o:" + j["output"], url="/media/o/" + j["output"],
                 thumb="/media/o/" + j["output"][:-4] + ".jpg")
    return d


@app.get("/api/jobs")
def job_list():
    return jsonify(jobs=[_public(j) for j in jobs.list()])


@app.post("/api/jobs/<jid>/cancel")
def job_cancel(jid: str):
    return jsonify(ok=jobs.cancel(jid))


@app.delete("/api/jobs/<jid>")
def job_delete(jid: str):
    j = jobs.remove(jid)
    if not j:
        return _err("אי אפשר למחוק משימה שרצה עכשיו")
    for p in (os.path.join(OUT, j["output"]), os.path.join(OUT, j["output"][:-4] + ".jpg"),
              os.path.join(OUT, j["output"][:-4] + ".srt")):
        if j["output"] and os.path.exists(p):
            os.remove(p)
    return jsonify(ok=True)


@app.post("/api/window")
def open_another_window():
    """The shortcut was clicked while the studio already runs: open its window."""
    url = request.host_url.rstrip("/")
    window.open_window(url, os.path.join(DATA, "window"))
    return jsonify(ok=True)


def _busy() -> bool:
    return any(j["status"] in ("queued", "running") for j in jobs.list())


def _stop() -> None:
    comfy.stop_bundled()
    os._exit(0)


@app.post("/api/quit")
def quit_app():
    """Lets a newer copy that is starting take over the port."""
    comfy.stop_bundled()
    threading.Timer(0.3, os._exit, (0,)).start()
    return jsonify(ok=True)


def _port_free(port: int) -> bool:
    s = socket.socket()
    try:
        if os.name != "nt":           # Linux/mac: a just-closed studio's TIME_WAIT sockets must not block us
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind(("127.0.0.1", port))
        return True
    except OSError:
        return False
    finally:
        s.close()


def _kill_port_owner(port: int) -> None:
    """Windows: end a leftover studio (a python process) still holding the
    port, e.g. an older version that kept running after an update."""
    if os.name != "nt":
        return
    nowin = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        out = subprocess.run(["netstat", "-ano", "-p", "tcp"], capture_output=True, text=True,
                             creationflags=nowin).stdout
        for line in out.splitlines():
            f = line.split()
            # listening = no remote end; the state word itself is translated on non-English Windows
            if len(f) >= 5 and f[1].endswith(f":{port}") and f[2] in ("0.0.0.0:0", "[::]:0"):
                pid = f[4]
                name = subprocess.run(["tasklist", "/fi", f"PID eq {pid}", "/fo", "csv", "/nh"], capture_output=True,
                                      text=True, creationflags=nowin).stdout.lower()
                if "python" in name:
                    subprocess.run(["taskkill", "/PID", pid, "/T", "/F"], capture_output=True, creationflags=nowin)
    except Exception:
        pass


def _take_port(port: int) -> str:
    """'free' when we can start; 'same' when this version already runs there."""
    if _port_free(port):
        return "free"
    base = f"http://127.0.0.1:{port}"
    try:
        with urllib.request.urlopen(base + "/api/status", timeout=20) as r:
            if json.load(r).get("version") == __version__:
                return "same"
    except Exception:
        pass
    print(f"  Port {port} is in use (probably an older Video Studio) - freeing it...", flush=True)
    try:
        urllib.request.urlopen(urllib.request.Request(base + "/api/quit", data=b"", method="POST"), timeout=5).close()
    except Exception:
        pass
    for attempt in range(20):
        if _port_free(port):
            return "free"
        if attempt == 6:
            _kill_port_owner(port)
        time.sleep(0.5)
    return "busy"


def main():
    port = int(os.environ.get("STUDIO_PORT") or 7860)
    url = f"http://127.0.0.1:{port}"
    if sys.stdout is None or sys.stderr is None:          # started with pythonw (no console): log to a file
        os.makedirs(DATA, exist_ok=True)
        log = open(os.path.join(DATA, "studio.log"), "a", encoding="utf-8", buffering=1)
        sys.stdout = sys.stdout or log
        sys.stderr = sys.stderr or log
    state = _take_port(port)
    if state == "same":
        print(f"\n  Video Studio is already running: {url}\n")
        if not os.environ.get("STUDIO_NO_BROWSER"):
            try:
                urllib.request.urlopen(urllib.request.Request(url + "/api/window", data=b"", method="POST"),
                                       timeout=10).close()
            except Exception:
                webbrowser.open(url)
        return
    if state == "busy":
        print(f"\n  Port {port} is taken by another program, and it would not close.\n"
              "  Restart the computer and open Video Studio again.\n")
        sys.exit(1)
    print(f"\n  Video Studio {__version__} is running:  {url}\n  (close this window to stop)\n")
    if not os.environ.get("STUDIO_NO_UPDATE_CHECK"):
        update.check_soon()
    if os.environ.get("STUDIO_RESTARTED") and not os.environ.get("STUDIO_NO_BROWSER"):
        os.environ.pop("STUDIO_RESTARTED", None)      # after an update: the open window reloads into us
        window.quit_when_closed(_busy, _stop, alive=window.page_alive)
    elif not os.environ.get("STUDIO_NO_BROWSER"):
        def show():
            if window.open_window(url, os.path.join(DATA, "window")):
                window.quit_when_closed(_busy, _stop)      # closing the window closes the studio
        threading.Timer(1.0, show).start()
    atexit.register(comfy.stop_bundled)
    app.run(host="127.0.0.1", port=port, threaded=True, debug=False)


if __name__ == "__main__":
    main()
