"""Smoke tests: python tests/test_studio.py  (prints ALL PASS).
Face tests run only when the models are installed (install.bat)."""
import io
import shutil
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
TMP = tempfile.mkdtemp(prefix="studio-test-")
os.environ["STUDIO_DATA"] = os.path.join(TMP, "data")
os.environ["STUDIO_WORKFLOWS"] = os.path.join(TMP, "flows")
os.environ.setdefault("STUDIO_MODELS", os.path.join(ROOT, "models"))

from studio import ad, captions, comfy, edit, faceswap, ff, setup_models  # noqa: E402

VID = os.path.join(TMP, "in.mp4")
subprocess.run([ff.exe(), "-y", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=25",
                "-f", "lavfi", "-i", "sine=frequency=300", "-t", "4", "-c:v", "libx264", "-pix_fmt", "yuv420p",
                "-c:a", "aac", "-shortest", VID], check=True)
fails = []


def check(name, cond, info=""):
    print(("  ok   " if cond else "  FAIL ") + name + (f"  ({info})" if info and not cond else ""))
    if not cond:
        fails.append(name)


# ---- ffmpeg helpers / editor / ad ----------------------------------------
info = ff.probe(VID)
check("probe", info["width"] == 640 and info["height"] == 360 and info["has_audio"] and 3.5 < info["duration"] < 4.5, info)
out = os.path.join(TMP, "edit.mp4")
edit.edit_video(VID, out, {"start": 0.5, "end": 3.5, "aspect": "9:16", "fit": "blur", "speed": 1.5, "look": "vivid",
                           "caption": "כיתוב בעברית", "audio": "keep", "quality": 720})
o = ff.probe(out)
check("edit 9:16 + speed", (o["width"], o["height"]) == (720, 1280) and abs(o["duration"] - 2.0) < 0.2 and o["has_audio"], o)
edit.edit_video(VID, out, {"audio": "mute", "aspect": "orig"})
check("edit mute", not ff.probe(out)["has_audio"])
try:
    edit.edit_video(VID, out, {"start": 3.9, "end": 3.95})
    check("edit rejects tiny trim", False)
except RuntimeError:
    check("edit rejects tiny trim", True)

pl = ad.plan({"duration": 15, "screenshots": ["a", "b"]}, 30)
check("ad plan sums to duration", abs(pl["total"] - 15) < 1e-6 and pl["s"] > 0, pl)
pl = ad.plan({"duration": 15}, 2.0)
check("ad plan shortens for a short clip", pl["v"] <= 2.0 and pl["total"] < 15, pl)
out = os.path.join(TMP, "ad.mp4")
r = ad.build_ad(VID, out, {"aspect": "1:1", "duration": 8, "app_name": "TestApp", "hook": "שאלה מעניינת?",
                           "benefits": ["אחד", "שתיים"], "accent": "#ff0055", "store": "ios"})
o = ff.probe(out)
check("ad renders (shortened to the 4s clip)", (o["width"], o["height"]) == (1080, 1080) and o["has_audio"]
      and abs(o["duration"] - r["duration"]) < 0.3 and r["duration"] < 8, (o, r))

# ---- automatic captions (speech model faked; real one below if present) ----
W = [[0.10, 0.40, "שלום"], [0.45, 0.80, "לכולם,"], [0.85, 1.20, "זה"], [1.25, 1.60, "מבחן."],
     [2.60, 2.90, "ועוד"], [2.95, 3.30, "משפט"]]
cs = captions.cues(W)
check("cues break at sentence ends and pauses", [c[2] for c in cs] == ["שלום לכולם, זה מבחן.", "ועוד משפט"], cs)
check("cues never overlap", all(a[1] <= b[0] for a, b in zip(cs, cs[1:])), cs)
check("srt format", captions.srt([[1.5, 3.25, "שלום"]]) == "1\n00:00:01,500 --> 00:00:03,250\nשלום\n\n")
check("retime follows speed and the cut", captions.retime([[1, 2, "a"], [4, 6, "b"], [9, 10, "c"]], 2.0, 2.5)
      == [[0.5, 1.0, "a"], [2.0, 2.5, "b"]])
tr = captions.Track(cs, 640)
check("track shows the right cue", tr.at(0.5)[0] is tr.layers[0] and tr.at(2.0)[0] is None
      and tr.at(3.0)[0] is tr.layers[1])
real_words = captions.words
captions.words = lambda path, start=0.0, dur=0.0, progress=None, cancel=None: [list(w) for w in W]
try:
    out = os.path.join(TMP, "subs.mp4")
    r = edit.edit_video(VID, out, {"subs": True, "aspect": "16:9", "quality": 360})
    fr = list(ff.read_frames(out, 640, 360))
    srt = open(out[:-4] + ".srt", encoding="utf-8").read()
    check("edit burns captions and saves an .srt", r.get("captions") == 2 and r.get("srt") == "subs.srt"
          and "שלום לכולם" in srt and srt.count("-->") == 2, (r, srt))
    plain = os.path.join(TMP, "nosubs.mp4")
    edit.edit_video(VID, plain, {"aspect": "16:9", "quality": 360})
    fp = list(ff.read_frames(plain, 640, 360))
    diff = lambda i: float(abs(fr[i].astype(int) - fp[i].astype(int))[280:350].mean())
    check("caption visible while spoken, gone in the gap", diff(15) > 8 and diff(60) < 2, (diff(15), diff(60)))
    out = os.path.join(TMP, "ad_subs.mp4")
    r = ad.build_ad(VID, out, {"aspect": "9:16", "duration": 8, "app_name": "TestApp", "subs": True})
    check("ad with captions", r.get("captions") == 2 and ff.probe(out)["has_video"], r)
    own = os.path.join(TMP, "own_subs.mp4")
    r = edit.edit_video(VID, own, {"cues": [[0.2, 1.4, "הטקסט שלי"], [2.0, 3.0, "  "], [5.0, 6.0, "אחרי הסוף"]],
                                   "subs": True, "aspect": "16:9", "quality": 360, "start": 0.5})
    srt = open(own[:-4] + ".srt", encoding="utf-8").read()
    check("edit with your own text: only your lines, empty ones dropped, times follow the cut",
          r.get("captions") == 1 and "הטקסט שלי" in srt and "00:00:00,000 --> 00:00:00,900" in srt, (r, srt))
finally:
    captions.words = real_words
speech = os.environ.get("STUDIO_TEST_SPEECH")      # a Hebrew speech file, to test the real model
if speech and captions.ready():
    ws = captions.words(speech, 0, 20)
    check("real model transcribes Hebrew", len(ws) > 10 and any("\u05d0" <= ch <= "\u05ea" for w in ws for ch in w[2]),
          ws[:5])
else:
    print("  skip real speech test (set STUDIO_TEST_SPEECH and install the model)")

# ---- face-model download: resume, checksum, plain-English CLI ---------------
import hashlib  # noqa: E402
import http.server  # noqa: E402
blobs = {"a.onnx": os.urandom(3 << 20), "b.onnx": os.urandom(1 << 20)}
srv_dir = tempfile.mkdtemp()
for n, b in blobs.items():
    open(os.path.join(srv_dir, n), "wb").write(b)


class _Quiet(http.server.SimpleHTTPRequestHandler):
    def __init__(self, *a, **k):
        super().__init__(*a, directory=srv_dir, **k)

    def log_message(self, *a):
        pass

    def do_GET(self):                                   # honour Range, like GitHub does
        rng = self.headers.get("Range")
        data = blobs.get(self.path.strip("/"))
        if data is None:
            return self.send_error(404)
        start = int(rng.split("=")[1].split("-")[0]) if rng else 0
        self.send_response(206 if rng else 200)
        if rng:
            self.send_header("Content-Range", f"bytes {start}-{len(data) - 1}/{len(data)}")
        self.send_header("Content-Length", str(len(data) - start))
        self.end_headers()
        self.wfile.write(data[start:])


fsrv = ThreadingHTTPServer(("127.0.0.1", 0), _Quiet)
threading.Thread(target=fsrv.serve_forever, daemon=True).start()
real = (setup_models.MODELS, setup_models.MODEL_URL, setup_models.DEST)
setup_models.MODELS = {n: (hashlib.sha256(b).hexdigest(), True) for n, b in blobs.items()}
setup_models.MODEL_URL = f"http://127.0.0.1:{fsrv.server_port}/"
setup_models.DEST = tempfile.mkdtemp()
try:
    part = os.path.join(setup_models.DEST, "a.onnx.dl.part")
    open(part, "wb").write(blobs["a.onnx"][:1 << 20])          # an interrupted earlier try
    seen = []
    r = setup_models.download(lambda p, m: seen.append(p))
    check("models download, resuming a cut transfer", r["downloaded"] == ["a.onnx", "b.onnx"]
          and setup_models.missing() == [] and not os.path.exists(part)
          and open(os.path.join(setup_models.DEST, "a.onnx"), "rb").read() == blobs["a.onnx"], r)
    check("models download reports progress", seen and max(seen) <= 1.0 and seen[-1] > 0.9, seen[-3:])
    os.remove(os.path.join(setup_models.DEST, "b.onnx"))
    setup_models.MODELS["b.onnx"] = ("0" * 64, True)
    try:
        setup_models.download()
        check("corrupt model is refused", False)
    except RuntimeError as e:
        check("corrupt model is refused", "פגום" in str(e) and setup_models.missing() == ["b.onnx"], e)
    so, buf = sys.stdout, io.StringIO()
    sys.stdout = buf
    try:
        setup_models.main()
        code = 0
    except SystemExit as e:
        code = e.code
    finally:
        sys.stdout = so
    txt = buf.getvalue()
    check("CLI failure is plain English for the installer log", code == 1 and txt.isascii()
          and "FAILED" in txt and "checksum" in txt, txt)
finally:
    setup_models.MODELS, setup_models.MODEL_URL, setup_models.DEST = real
    fsrv.shutdown()

# ---- certificate the machine does not trust: fall back to curl ---------------
import ssl  # noqa: E402
from studio import setup_comfy  # noqa: E402
cdir = tempfile.mkdtemp()
subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2", "-subj", "/CN=127.0.0.1",
                "-addext", "subjectAltName=IP:127.0.0.1", "-keyout", os.path.join(cdir, "k.pem"),
                "-out", os.path.join(cdir, "c.pem")], check=True, capture_output=True)
hsrv = ThreadingHTTPServer(("127.0.0.1", 0), _Quiet)
ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
ctx.load_cert_chain(os.path.join(cdir, "c.pem"), os.path.join(cdir, "k.pem"))
hsrv.socket = ctx.wrap_socket(hsrv.socket, server_side=True)
threading.Thread(target=hsrv.serve_forever, daemon=True).start()
url = f"https://127.0.0.1:{hsrv.server_port}/a.onnx"
dst = os.path.join(tempfile.mkdtemp(), "a.onnx")
os.environ.pop("STUDIO_TEST_CURL", None)
try:
    setup_comfy._download(url, dst, None, 0, 1, "בדיקה")
    check("untrusted certificate without curl explains itself", False)
except setup_comfy.SetupError as e:
    check("untrusted certificate without curl explains itself", "תעודת האבטחה" in str(e) and not os.path.exists(dst), e)
wrap = os.path.join(cdir, "curl.sh")                  # stands in for Windows' curl.exe, which trusts what Windows trusts
open(wrap, "w").write(f'#!/bin/sh\nexec curl --cacert {os.path.join(cdir, "c.pem")} "$@"\n')
os.chmod(wrap, 0o755)
os.environ["STUDIO_TEST_CURL"] = wrap
open(dst + ".part", "wb").write(blobs["a.onnx"][:1 << 20])     # resume works through curl too
seen = []
try:
    setup_comfy._download(url, dst, lambda p, m: seen.append(p), 0, 1, "בדיקה")
    ok = open(dst, "rb").read() == blobs["a.onnx"]
except setup_comfy.SetupError as e:
    ok = e
check("untrusted certificate: curl fallback downloads and resumes", ok is True and not os.path.exists(dst + ".part"), ok)
os.environ.pop("STUDIO_TEST_CURL", None)
hsrv.shutdown()

# ---- ComfyUI bridge against a fake local server ---------------------------
WF = {"1": {"class_type": "VHS_LoadVideo", "inputs": {"video": "x.mp4"}, "_meta": {"title": "Load Video"}},
      "2": {"class_type": "LoadImage", "inputs": {"image": "x.png"}, "_meta": {"title": "Reference image"}},
      "3": {"class_type": "CLIPTextEncode", "inputs": {"text": "old"}, "_meta": {"title": "Positive"}},
      "4": {"class_type": "CLIPTextEncode", "inputs": {"text": "bad"}, "_meta": {"title": "Negative Prompt"}},
      "5": {"class_type": "KSampler", "inputs": {"seed": 1}},
      "6": {"class_type": "VHS_VideoCombine", "inputs": {}}}
got = {}


class Fake(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _json(self, obj):
        b = json.dumps(obj).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        if self.path == "/system_stats":
            self._json({"devices": [{"name": "cuda:0 Fake RTX", "vram_total": 8 * 2 ** 30}]})
        elif self.path.startswith("/history/"):
            self._json({"p1": {"status": {"status_str": "success", "completed": True},
                               "outputs": {"6": {"gifs": [{"filename": "res.mp4", "subfolder": "", "type": "output"}]}}}})
        elif self.path.startswith("/view?"):
            with open(os.path.join(TMP, "silent.mp4"), "rb") as f:
                b = f.read()
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b)

    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"]))
        if self.path == "/upload/image":
            got.setdefault("uploads", []).append(len(body))
            self._json({"name": f"up{len(got['uploads'])}.bin", "subfolder": ""})
        elif self.path == "/prompt":
            got["wf"] = json.loads(body)["prompt"]
            self._json({"prompt_id": "p1"})


subprocess.run([ff.exe(), "-y", "-loglevel", "error", "-i", VID, "-an", "-c", "copy", os.path.join(TMP, "silent.mp4")], check=True)
srv = ThreadingHTTPServer(("127.0.0.1", 0), Fake)
threading.Thread(target=srv.serve_forever, daemon=True).start()
url = f"http://127.0.0.1:{srv.server_port}"
wfp = os.path.join(TMP, "wf.json")
with open(wfp, "w") as f:
    json.dump(WF, f)
img = os.path.join(TMP, "ref.png")
ff.imwrite(img, __import__("numpy").zeros((64, 64, 3), "uint8"))
check("comfy slots", comfy.slots(WF) == {"video": ("1", "video"), "image": ("2", "image"), "prompt": ("3", "text")}, comfy.slots(WF))
out = os.path.join(TMP, "comfy.mp4")
res = comfy.run(wfp, out, video=VID, image=img, prompt="new prompt", url=url)
w = got["wf"]
check("comfy fills inputs", w["1"]["inputs"]["video"] == "up1.bin" and w["2"]["inputs"]["image"] == "up2.bin"
      and w["3"]["inputs"]["text"] == "new prompt" and w["4"]["inputs"]["text"] == "bad", w)
check("comfy reseeds", w["5"]["inputs"]["seed"] != 1)
check("comfy result gets the original sound back", ff.probe(out)["has_audio"] and res["device"] == "cuda:0 Fake RTX")
for bad in ("http://example.com:8188", "https://127.0.0.1:8188", "http://192.168.1.5:8188"):
    try:
        comfy._local(bad)
        check("comfy refuses non-local " + bad, False)
    except comfy.ComfyError:
        check("comfy refuses non-local " + bad, True)
try:
    comfy.check_workflow({"nodes": [], "links": []})
    check("comfy accepts editor-format workflows", True)
except comfy.ComfyError:
    check("comfy accepts editor-format workflows", False)
srv.shutdown()

# ---- the timeline renderer ------------------------------------------------
from studio import timeline  # noqa: E402
P = timeline.normalize({"aspect": "9:16", "quality": 720, "clips": [
    {"path": VID, "in": 0, "out": 2, "trans": {"type": "slideleft", "dur": 5}},
    {"path": VID, "in": 0, "out": 0.4, "speed": 2, "trans": {"type": "fade", "dur": 0.3}},
    {"path": VID, "in": 1, "out": 2, "trans": {"type": "bogus"}},
    {"path": "/nope.mp4"}],
    "texts": [{"text": "  "}, {"text": "x", "start": -3, "end": 99}]})
cl = P["clips"]
check("timeline: missing files dropped, sizes from the format", len(cl) == 3 and (P["w"], P["h"]) == (720, 1280))
check("timeline: a transition is at most ~half the shorter clip", cl[0]["trans"]["dur"] == 0.09 and cl[1]["trans"]["dur"] == 0.09,
      [c["trans"] for c in cl])
check("timeline: unknown transition = cut; starts follow the overlaps",
      cl[2]["trans"]["type"] == "none" and abs(cl[1]["start"] - 1.91) < 1e-6 and abs(P["total"] - (2 + 0.2 + 1 - 0.18)) < 1e-6,
      (cl[1]["start"], P["total"]))
check("timeline: empty text dropped, times clamped", len(P["texts"]) == 1 and P["texts"][0]["start"] == 0
      and P["texts"][0]["end"] == P["total"], P["texts"])
for st in timeline.STYLES:
    lay = timeline.text_layer({"text": "שלום Hello", "size": 0.08, "color": "#ffcc00", "bg": "#7c5cff", "style": st,
                               "weight": 800}, 720)
    check(f"timeline: text style '{st}' draws", lay is not None and lay.shape[2] == 4 and lay[..., 3].max() == 255)
try:
    timeline.normalize({"clips": [{"path": "/nope.mp4"}]})
    check("timeline: nothing to render is explained", False)
except timeline.TimelineError:
    check("timeline: nothing to render is explained", True)

# ---- web app ------------------------------------------------------------
from studio import app as webapp  # noqa: E402

c = webapp.app.test_client()
st = c.get("/api/status").get_json()
check("status reports the full-engine install state", "bundle" in st and st["bundle"]["installed"] == []
      and any("NVIDIA" in p for p in st["bundle"]["problems"]), st.get("bundle"))
check("install refuses without an NVIDIA card", c.post("/api/setup-comfy").status_code == 400)
from studio import setup_comfy as _sc  # noqa: E402
_real = (_sc.hw.nvidia, _sc.ram_gb)
try:
    _sc.ram_gb = lambda: 31.7
    _sc.hw.nvidia = lambda: {"name": "RTX 3050 Ti Laptop", "vram_gb": 4.0}
    st4 = _sc.check(["character", "edit"])
    _sc.hw.nvidia = lambda: {"name": "GT 1030", "vram_gb": 2.0}
    st2 = _sc.check(["character", "edit"])
    _sc.hw.nvidia = lambda: {"name": "RTX 3050 Ti Laptop", "vram_gb": 4.0}
    _sc.ram_gb = lambda: 16.0
    st16 = _sc.check(["character", "edit"])
finally:
    _sc.hw.nvidia, _sc.ram_gb = _real
check("4GB card + 32GB RAM: install allowed, low-memory warning",
      not [p for p in st4["problems"] if "כרטיס" in p or "זיכרון" in p] and any("חסכוני" in w for w in st4["warnings"]), st4)
check("2GB card or 16GB RAM: refused", any("כרטיס" in p for p in st2["problems"]) and any("24GB" in p for p in st16["problems"]),
      (st2["problems"], st16["problems"]))
check("refuses foreign Host", c.get("/", headers={"Host": "evil.example"}).status_code == 403)
check("refuses foreign Origin", c.post("/api/jobs", json={}, headers={"Origin": "http://evil.example"}).status_code == 403)
with open(VID, "rb") as f:
    up = c.post("/api/upload", data={"file": (io.BytesIO(f.read()), "clip.mp4")}).get_json()
check("upload video", up.get("kind") == "video" and up["token"].startswith("u:"), up)
check("rejects path tricks", webapp._path("u:../jobs.json") == "" and webapp._path("u:..\\x") == "")
r = c.post("/api/jobs", json={"type": "edit", "video": up["token"], "aspect": "1:1", "end": 2})
jid = r.get_json()["id"]
for _ in range(120):
    j = next(x for x in c.get("/api/jobs").get_json()["jobs"] if x["id"] == jid)
    if j["status"] in ("done", "error"):
        break
    time.sleep(0.25)
check("job runs to done", j["status"] == "done" and j.get("url"), j)
check("result is served", c.get(j["url"]).status_code == 200)
png = io.BytesIO(__import__("cv2").imencode(".png", __import__("numpy").zeros((8, 8, 3), "uint8"))[1].tobytes())
im = c.post("/api/upload", data={"file": (png, "face.png")}).get_json()
r = c.post("/api/jobs", json={"type": "swap", "video": up["token"], "images": [im["token"]]})
check("swap needs consent", r.status_code == 400 and "זכות" in r.get_json()["error"], r.get_json())
r = c.post("/api/jobs", json={"type": "swap", "video": up["token"], "images": [im["token"]], "consent": True, "engine": "wan"})
check("full swap explains it is not installed", r.status_code == 400 and "התקן מנוע מלא" in r.get_json()["error"], r.get_json())
check("ad needs app name", c.post("/api/jobs", json={"type": "ad", "video": up["token"]}).status_code == 400)

# the character gallery
g = c.get("/api/characters").get_json()["characters"]
check("gallery: the 50 built-in characters, served, with gender and age", len(g) == 50 and all(x["builtin"] for x in g)
      and {x["gender"] for x in g} == {"m", "f"} and {x["age"] for x in g} == {"18-29", "30-44", "45-59", "60-85"}
      and c.get(g[0]["url"]).status_code == 200 and webapp._path(g[0]["token"], webapp.IMAGE), g[:1])
check("gallery: no path tricks", webapp._path("c:../app.py") == "" and webapp._path("c:..\\x") == "")
with open(os.path.join(ROOT, "studio", "characters", "char01.jpg"), "rb") as f:
    mine = c.post("/api/upload", data={"file": (io.BytesIO(f.read()), "me.jpg")}).get_json()
r = c.post("/api/characters", json={"token": mine["token"], "name": "אני"}).get_json()
g2 = c.get("/api/characters").get_json()["characters"]
check("gallery: a photo of mine is kept, with its name, listed first", len(g2) == 51 and g2[0]["name"] == "אני" and not g2[0]["builtin"]
      and c.get(r["character"]["url"]).status_code == 200, r)
check("gallery: built-in ones cannot be deleted", c.delete("/api/characters/char01.jpg").status_code == 400)
check("gallery: mine can", c.delete("/api/characters/" + r["character"]["token"][2:]).status_code == 200
      and len(c.get("/api/characters").get_json()["characters"]) == 50)
r = c.post("/api/jobs", json={"type": "swap", "video": up["token"], "images": [g[3]["token"]], "consent": True, "engine": "wan"})
check("gallery character accepted as the new character", r.status_code == 400 and "התקן מנוע מלא" in r.get_json()["error"], r.get_json())

# several people, each with their own new character
r = c.post("/api/jobs", json={"type": "swap", "video": up["token"], "consent": True, "engine": "wan",
                              "cast": [{"person": 5, "images": [g[0]["token"]]}]})
check("cast: an unknown person is refused", r.status_code == 400 and "לפחות דמות אחת" in r.get_json()["error"], r.get_json())
webapp._people[up["token"]] = [{"id": 0, "embedding": [1.0] + [0.0] * 511}, {"id": 1, "embedding": [0.0, 1.0] + [0.0] * 510}]
cast2 = [{"person": 0, "images": [g[0]["token"]]}, {"person": 1, "images": [g[5]["token"]]}]
r = c.post("/api/jobs", json={"type": "swap", "video": up["token"], "consent": True, "engine": "wan", "cast": cast2})
check("cast with Wan needs the built-in engine", r.status_code == 400 and "המנוע המלא" in r.get_json()["error"], r.get_json())
calls = []
_real_rr = webapp.comfy.run_recipe


def _fake_rr(kind, dest, *, video, image, target_embedding, max_seconds, progress=None, **kw):
    calls.append((os.path.basename(video), os.path.basename(image), target_embedding[:2], max_seconds, os.path.basename(dest)))
    progress(0.5, "x")
    shutil.copy(video, dest)
    return {"render": "640x368", "note": "n" if len(calls) == 1 else ""}


webapp.comfy.run_recipe = _fake_rr
try:
    cout = os.path.join(TMP, "cast.mp4")
    prog = []
    res = webapp._cast_passes([(webapp._people[up["token"]][0], ["/a/char01.jpg"]), (webapp._people[up["token"]][1], ["/a/char06.jpg"])],
                              VID, cout, prompt="", url="", quality="auto", max_seconds=3, draft=False,
                              progress=lambda p, m: prog.append((round(p, 2), m)), cancel=None)
finally:
    webapp.comfy.run_recipe = _real_rr
check("cast with Wan: one pass per person, the second on the first one's result",
      [x[1] for x in calls] == ["char01.jpg", "char06.jpg"] and calls[0][0] == "in.mp4" and calls[1][0] == calls[0][4]
      and calls[1][4] == "cast.mp4" and calls[0][2] == [1.0, 0.0] and calls[1][2] == [0.0, 1.0], calls)
check("cast with Wan: only the first pass is cut short; temp file removed; progress over both",
      calls[0][3] == 3 and calls[1][3] == 0 and not os.path.exists(cout[:-4] + ".pass0.mp4") and os.path.exists(cout)
      and prog == [(0.25, "דמות 1 מתוך 2 · x"), (0.75, "דמות 2 מתוך 2 · x")] and res["passes"] == 2
      and res["note"] == "דמות 1: n", (prog, res))

# the timeline editor: projects, pictures for the timeline, export
pid = c.post("/api/projects").get_json()["id"]
pr = {"name": "בדיקה", "aspect": "1:1", "quality": 720, "fit": "blur", "clips": [
    {"src": up["token"], "kind": "video", "in": 0.5, "out": 2.5, "speed": 2, "trans": {"type": "fade", "dur": 0.4}},
    {"src": g[0]["token"], "kind": "image", "dur": 1.5}],
    "texts": [{"text": "שלום", "start": 0, "end": 1.5, "style": "outline", "anim": "pop"}],
    "stickers": [{"src": g[1]["token"], "start": 0.2, "end": 2, "w": 0.2}], "audio": [{"src": up["token"], "start": 0.5, "volume": 0.5}]}
check("project saved and read back", c.put("/api/projects/" + pid, json=pr).status_code == 200
      and c.get("/api/projects/" + pid).get_json()["project"]["name"] == "בדיקה"
      and any(x["id"] == pid for x in c.get("/api/projects").get_json()["projects"]))
check("project ids are checked", c.get("/api/projects/..%2Fjobs").status_code in (400, 404) and c.put("/api/projects/x", json={}).status_code == 400)
fs = c.get("/api/filmstrip?n=4&token=" + up["token"])
wv = c.get("/api/wave?token=" + up["token"])
check("filmstrip and waveform pictures", fs.status_code == 200 and fs.data[:2] == b"\xff\xd8" and wv.status_code == 200
      and wv.data[:4] == b"\x89PNG", (fs.status_code, wv.status_code))
check("filmstrip refuses unknown media", c.get("/api/filmstrip?token=u:nope.mp4").status_code == 404)
check("export needs a clip", c.post("/api/jobs", json={"type": "timeline", "project": {"clips": []}}).status_code == 400)
jid = c.post("/api/jobs", json={"type": "timeline", "project": pr}).get_json()["id"]
for _ in range(400):
    j = next(x for x in c.get("/api/jobs").get_json()["jobs"] if x["id"] == jid)
    if j["status"] in ("done", "error"):
        break
    time.sleep(0.25)
o = ff.probe(os.path.join(os.environ["STUDIO_DATA"], "outputs", j["url"].split("/")[-1])) if j.get("url") else {}
# 1s video (2x) + 1.5s picture - 0.4s fade = 2.1s, 720x720 with sound
check("timeline export: length, size, sound", j["status"] == "done" and abs(o.get("duration", 0) - 2.1) < 0.1
      and (o["width"], o["height"]) == (720, 720) and o["has_audio"], (j.get("error"), o))
c.delete("/api/projects/" + pid)
check("project deleted", c.get("/api/projects/" + pid).status_code == 404)
real_dl = webapp.setup_models.download
webapp.setup_models.download = lambda progress=None, cancel=None: {"downloaded": []}
r = c.post("/api/setup-models")
if faceswap.missing_models(os.environ["STUDIO_MODELS"], False):
    check("models button starts a download job", r.status_code == 200 and r.get_json().get("kind") == "models",
          r.get_json())
else:
    check("models button refuses when all models are here", r.status_code == 400, r.get_json())
webapp.setup_models.download = real_dl
check("status reports the running version", st.get("version") == __import__("studio").__version__, st.get("version"))
check("status reports the captions model", set(st.get("captions", {})) == {"installed", "ready"}, st.get("captions"))

# ---- face tracking with several faces (detector faked, no models needed) ----
import numpy as _np  # noqa: E402


class _FakeEngine:
    providers = ["fake"]

    def __init__(self):
        self.n, self.calls = 0, 0

    def identity(self, imgs):
        return _np.ones(512, _np.float32)

    def detect(self, frame, thr=0.5):
        self.n += 1
        faces = []
        for x in (60, 400):                           # two people; the second drops out every 3rd frame
            if x == 400 and self.n % 3 == 0:
                continue
            k = _np.array([[x + 20, 60], [x + 60, 60], [x + 40, 80], [x + 25, 100], [x + 55, 100]], _np.float32)
            faces.append({"bbox": _np.array([x, 30, x + 80, 130], _np.float32), "kps": k, "score": 0.9})
        return faces[::-1] if self.n % 2 else faces    # detection order follows confidence, so it flips

    def embed(self, frame, kps):
        return _np.ones(512, _np.float32) / _np.sqrt(512)

    def swap_face(self, frame, kps, ident, **kw):
        self.calls += 1


ref = os.path.join(TMP, "ref.png")
ff.imwrite(ref, _np.zeros((64, 64, 3), _np.uint8))
real_engine, fake = faceswap.engine, _FakeEngine()
faceswap.engine = lambda d: fake
try:
    for tg in ("all", "largest"):
        fake.n = fake.calls = 0
        try:
            r = faceswap.swap_video("x", VID, [ref], os.path.join(TMP, f"multi_{tg}.mp4"), target=tg, max_side=640)
            check(f"tracking several faces ({tg})", r["faces_swapped"] == fake.calls > 0, r)
        except Exception as e:
            check(f"tracking several faces ({tg})", False, repr(e))
finally:
    faceswap.engine = real_engine

# ---- faces (only with models) ------------------------------------------
if not faceswap.missing_models(os.environ["STUDIO_MODELS"]):
    import cv2
    import numpy as np
    eng = faceswap.engine(os.environ["STUDIO_MODELS"])
    blank = np.full((480, 640, 3), 128, np.uint8)
    check("no faces in a blank frame", eng.detect(blank) == [])
    try:
        eng.identity([blank])
        check("identity explains a faceless photo", False)
    except RuntimeError:
        check("identity explains a faceless photo", True)
    src = np.random.default_rng(0).normal(size=(5, 2)).astype(np.float32) * 30 + 100
    M = np.array([[1.3, -0.4, 12], [0.4, 1.3, -7]], np.float32)
    dst = src @ M[:, :2].T + M[:, 2]
    check("umeyama recovers a similarity", np.allclose(faceswap.umeyama(src, dst), M, atol=1e-3))
else:
    print("  skip face tests (models not installed)")

# ---- the app window ---------------------------------------------------------
from studio import window  # noqa: E402

cmd = window.command("edge.exe", "http://127.0.0.1:7860", "C:\\p")
check("window: app mode, own profile, no browser chrome", cmd[1] == "--app=http://127.0.0.1:7860"
      and "--user-data-dir=C:\\p" in cmd and "--no-first-run" in cmd, cmd)
os.environ["STUDIO_WINDOW_BROWSER"] = os.path.join(TMP, "none.exe")
check("window: a missing browser is not used", window.find_browser() == "")
del os.environ["STUDIO_WINDOW_BROWSER"]
stopped, busy = [], [True]
p1 = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(1.5)"])
window._procs.append(p1)
window.quit_when_closed(lambda: busy[0], lambda: stopped.append(time.time()), poll=0.2, grace=0.5)
time.sleep(1.0)
check("window: the studio keeps running while its window is open", not stopped)
time.sleep(1.8)
check("window: ...and while a job still runs after the window closed", not stopped)
busy[0] = False
time.sleep(1.0)
check("window: closes itself once the window is closed and the jobs are done", len(stopped) == 1)

# ---- updates -----------------------------------------------------------------
import zipfile  # noqa: E402
from studio import update  # noqa: E402

check("update: versions compare as numbers", update.parse("1.10.0") > update.parse("1.9.3") > update.parse("1.9"))
check("update: notes for one version", update.notes_for("# x\n## 1.6.0\n- a\n- b\n\n## 1.5.0\n- old\n", "1.6.0") == "a\nb")
inst = os.path.join(TMP, "inst")
os.makedirs(os.path.join(inst, "data", "outputs")); os.makedirs(os.path.join(inst, "studio"))
for rel, txt in (("data/outputs/mine.mp4", "mine"), ("studio/__init__.py", '__version__ = "1.0.0"\n'),
                 ("requirements.txt", "flask\n"), ("studio/old.py", "old")):
    with open(os.path.join(inst, *rel.split("/")), "w") as f:
        f.write(txt)
buf = io.BytesIO()
with zipfile.ZipFile(buf, "w") as z:
    z.writestr("video-studio-main/studio/__init__.py", '__version__ = "2.0.0"\n')
    z.writestr("video-studio-main/studio/new.py", "new")
    z.writestr("video-studio-main/requirements.txt", "flask\n")
    z.writestr("video-studio-main/data/outputs/mine.mp4", "REPLACED")
    z.writestr("video-studio-main/models/x.onnx", "REPLACED")
r = update._apply(buf.getvalue(), inst)
rd = lambda rel: open(os.path.join(inst, *rel.split("/"))).read()  # noqa: E731
check("update: new program files copied over", r["version"] == "2.0.0" and "2.0.0" in rd("studio/__init__.py")
      and rd("studio/new.py") == "new" and rd("studio/old.py") == "old", r)
check("update: your results and models are never touched", rd("data/outputs/mine.mp4") == "mine"
      and not os.path.exists(os.path.join(inst, "models")))
check("update: same libraries = no reinstall", r["requirements_changed"] is False)
buf2 = io.BytesIO()
with zipfile.ZipFile(buf2, "w") as z:
    z.writestr("video-studio-main/studio/__init__.py", '__version__ = "2.1.0"\n')
    z.writestr("video-studio-main/requirements.txt", "flask\nnumpy\n")
check("update: new libraries are noticed", update._apply(buf2.getvalue(), inst)["requirements_changed"] is True)
try:
    update._apply(b"not a zip", inst)
    check("update: a broken download is refused", False)
except update.UpdateError:
    check("update: a broken download is refused", True)
check("update: no leftovers", not [d for d in os.listdir(inst) if d.startswith("studio-update-")])
window._last_ping[0] = time.time() - 200
check("window: after an update, a page that stopped calling counts as closed", not window.page_alive())
window.ping()
check("window: ...and one that calls counts as open", window.page_alive())

print("ALL PASS" if not fails else f"{len(fails)} FAILED: {fails}")
sys.exit(1 if fails else 0)
