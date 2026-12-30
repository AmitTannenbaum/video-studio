"""Cartesia voices, against a fake Cartesia server: python tests/test_cartesia.py
(prints ALL PASS). Needs no account and spends no credits."""
import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import wave
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
TMP = tempfile.mkdtemp(prefix="cartesia-test-")
os.environ["STUDIO_DATA"] = os.path.join(TMP, "data")
os.environ.setdefault("STUDIO_MODELS", os.path.join(ROOT, "models"))
os.environ.pop("CARTESIA_API_KEY", None)

SR = 44100
CALLS = []


def _wav(sec: float, hz: float = 220) -> bytes:
    t = np.arange(int(SR * sec)) / SR
    y = (0.3 * np.sin(2 * np.pi * hz * t) * 32767).astype("<i2")
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes(y.tobytes())
    return buf.getvalue()


class Fake(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, body, ctype="application/json"):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _auth(self):
        CALLS.append((self.command, self.path, self.headers.get("Cartesia-Version")))
        if self.headers.get("Authorization") != "Bearer sk_car_good":
            self._send(401, b'{"error":"bad key"}')
            return False
        return True

    def do_GET(self):
        if not self._auth():
            return
        if self.path.startswith("/voices"):
            data = [
                {"id": "he-m", "name": "Noam", "language": "he", "gender": "masculine", "is_owner": False},
                {"id": "he-f", "name": "Ayala", "language": "he", "gender": "feminine", "is_owner": False},
                {"id": "en-1", "name": "Katie", "language": "en", "gender": "feminine", "is_owner": False},
                {"id": "old", "name": "Old", "language": "he", "gender": "masculine", "is_owner": False,
                 "status": "archived"},
            ]
            if "is_owner=true" in self.path:
                data = [{"id": "mine", "name": "הקול שלי", "language": "he", "gender": None, "is_owner": True}]
            self._send(200, json.dumps({"data": data, "has_more": False}).encode())
        else:
            self._send(404, b"{}")

    def do_DELETE(self):
        self._auth()
        self._send(204, b"")

    def do_POST(self):
        if not self._auth():
            return
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        if self.path == "/tts/bytes":
            o = json.loads(body)
            CALLS.append(("TTS", o["transcript"], o["voice"]["id"], o["language"]))
            if o["voice"]["id"] == "gone":
                return self._send(404, b'{"error":"voice not found"}')
            # long text -> long speech, so fitting into the slot is exercised
            return self._send(200, _wav(1.0 + 0.08 * len(o["transcript"])), "audio/wav")
        if self.path == "/voices/clone":
            CALLS.append(("CLONE", len(body), b'name="language"\r\n\r\nhe' in body, b"RIFF" in body))
            return self._send(200, json.dumps({"id": "clone-1", "name": "x"}).encode())
        self._send(404, b"{}")


srv = ThreadingHTTPServer(("127.0.0.1", 0), Fake)
threading.Thread(target=srv.serve_forever, daemon=True).start()
os.environ["STUDIO_CARTESIA_URL"] = f"http://127.0.0.1:{srv.server_address[1]}"

from studio import cartesia, ff  # noqa: E402
from studio import app as appmod  # noqa: E402

fails = []


def check(name, cond, info=""):
    print(("  ok   " if cond else "  FAIL ") + name + (f"  ({info})" if info and not cond else ""))
    if not cond:
        fails.append(name)


def raises(fn, text):
    try:
        fn()
    except cartesia.CartesiaError as e:
        return text in str(e)
    return False


# a 6 s video whose sound is a steady 500 Hz tone ("the original speech")
VID = os.path.join(TMP, "talk.mp4")
subprocess.run([ff.exe(), "-y", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc2=size=320x240:rate=25:d=6",
                "-f", "lavfi", "-i", "sine=frequency=500:sample_rate=44100:d=6", "-c:v", "libx264",
                "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", VID], check=True)
CUES = [[0.5, 1.8, "שורה ראשונה"], [2.5, 3.5, "שורה שנייה"], [4.0, 5.5, "שורה שלישית"]]


def band(y, a, b, hz):
    """How much of `hz` is in y between a and b seconds."""
    seg = y[int(a * SR):int(b * SR)]
    if not len(seg):
        return 0.0
    spec = np.abs(np.fft.rfft(seg * np.hanning(len(seg))))
    f = np.fft.rfftfreq(len(seg), 1 / SR)
    return float(spec[(f > hz - 15) & (f < hz + 15)].max() / (spec.max() + 1e-9))


# ---- key -----------------------------------------------------------------
check("no key: a clear message, nothing sent", raises(lambda: cartesia.voices(""), "חסר מפתח") and not CALLS)
check("wrong key: says the key is wrong", raises(lambda: cartesia.check("sk_car_bad"), "לא תקין"))
cartesia.check("sk_car_good")
check("every request names the API version", all(c[2] == cartesia.VERSION for c in CALLS if len(c) == 3), CALLS[:2])

# ---- voices --------------------------------------------------------------
vs = cartesia.voices("sk_car_good")
ids = [v["id"] for v in vs]
check("voices: own voices first, then native Hebrew; no English or archived ones",
      ids == ["mine", "he-m", "he-f"], ids)
check("voices: gender as m / f", {v["id"]: v["gender"] for v in vs} == {"mine": "", "he-m": "m", "he-f": "f"})
n = len(CALLS)
cartesia.voices("sk_car_good")
check("voices: cached, not fetched again", len(CALLS) == n)

# ---- speech --------------------------------------------------------------
y = cartesia.tts("שלום", "he-m", "sk_car_good")
check("tts: Hebrew, 44.1 kHz samples", abs(len(y) / SR - 1.32) < 0.02 and CALLS[-1][3] == "he", (len(y), CALLS[-1]))
p = cartesia.preview("he-f", os.path.join(TMP, "prev"), "sk_car_good")
n = len(CALLS)
p2 = cartesia.preview("he-f", os.path.join(TMP, "prev"), "sk_car_good")
check("preview: made once and kept", p == p2 and os.path.getsize(p) > 1000 and len(CALLS) == n)
long = np.zeros(SR * 3, np.float32)
check("fit: long speech is sped up to the room", abs(len(cartesia._fit(long, 2.0)) / SR - 2.0) < 0.05)
check("fit: never more than 1.6x faster", len(cartesia._fit(long, 1.0)) / SR > 1.8)
check("fit: short speech is left alone", len(cartesia._fit(long, 5.0)) == len(long))

# whole track in a new voice
out = os.path.join(TMP, "all.mp4")
r = cartesia.speak(VID, out, CUES, "he-m", "sk_car_good", keep_rest=False)
a = cartesia.read(out)
check("new voice: every line said, video length kept",
      r["lines"] == 3 and abs(ff.probe(out)["duration"] - ff.probe(VID)["duration"]) < 0.15, r)
check("new voice: the new voice is heard during a line", band(a, 0.6, 1.6, 220) > 0.5, band(a, 0.6, 1.6, 220))
check("new voice: the original sound is gone", band(a, 0.6, 1.6, 500) < 0.1 and band(a, 4.1, 5.4, 500) < 0.1
      and np.abs(a[:int(0.45 * SR)]).max() < 0.02)

# only an edited line, the rest stays as it was
out = os.path.join(TMP, "edit.mp4")
cues = [list(c) for c in CUES]
cues[1][2] = "טקסט חדש"
r = cartesia.speak(VID, out, cues, "he-m", "sk_car_good", only=[1], keep_rest=True)
a = cartesia.read(out)
said = [c[1] for c in CALLS if c[0] == "TTS"][-1]
check("edit: only the changed line is sent", r["lines"] == 1 and said == "טקסט חדש", (r, said))
check("edit: the new words replace the old ones in that line",
      band(a, 2.6, 3.4, 220) > 0.5 and band(a, 2.6, 3.4, 500) < 0.1, (band(a, 2.6, 3.4, 220), band(a, 2.6, 3.4, 500)))
check("edit: the other lines keep the original sound", band(a, 0.6, 1.6, 500) > 0.5 and band(a, 4.1, 5.4, 500) > 0.5)
cues[1][2] = "  "
r = cartesia.speak(VID, os.path.join(TMP, "del.mp4"), cues, "he-m", "sk_car_good", only=[1], keep_rest=True)
a = cartesia.read(os.path.join(TMP, "del.mp4"))
check("edit: an emptied line is silenced", r == {"lines": 0, "removed": 1} and np.abs(a[int(2.6 * SR):int(3.4 * SR)]).max() < 0.02, r)

# clone
vid = cartesia.clone(cartesia.read(VID), CUES, "קול מהסרטון", "sk_car_good")
c = [x for x in CALLS if x[0] == "CLONE"][-1]
check("clone: sends a wav of the speech, in Hebrew", vid == "clone-1" and c[2] and c[3] and c[1] < 16e6, c)
check("clone: too little speech is refused",
      raises(lambda: cartesia.clone(np.zeros(SR * 2, np.float32), [[0, 1, "x"]], "x", "sk_car_good"), "4 שניות"))

# ---- the app ---------------------------------------------------------------
cl = appmod.app.test_client()
j = cl.get("/api/status").get_json()
check("status: not connected at first", j["cartesia"] == {"connected": False, "masked": ""}, j.get("cartesia"))
up = cl.post("/api/upload", data={"file": (open(VID, "rb"), "talk.mp4")}, content_type="multipart/form-data")
tok = up.get_json()["token"]
check("jobs: a Cartesia voice needs the key first",
      "חסר מפתח" in cl.post("/api/jobs", json={"type": "voice", "engine": "cartesia", "cvoice": "he-m",
                                               "video": tok}).get_json().get("error", ""))
cl.post("/api/settings", json={"comfy_url": ""})
rv = cl.post("/api/settings", json={"cartesia_key": "sk_car_bad"})
check("settings: a wrong key is not saved", rv.status_code >= 400 and "לא תקין" in rv.get_json()["error"])
rv = cl.post("/api/settings", json={"cartesia_key": "sk_car_good"})
st = json.load(open(os.path.join(TMP, "data", "settings.json"), encoding="utf-8"))
check("settings: a good key is saved next to the other settings",
      rv.status_code == 200 and st.get("cartesia_key") == "sk_car_good" and "comfy_url" in st, st)
cl.post("/api/settings", json={"comfy_url": ""})
st = json.load(open(os.path.join(TMP, "data", "settings.json"), encoding="utf-8"))
check("settings: saving ComfyUI keeps the key", st.get("cartesia_key") == "sk_car_good", st)
j = cl.get("/api/status").get_json()
check("status: connected, the key itself is never sent to the page",
      j["cartesia"]["connected"] and "sk_car_good" not in json.dumps(j), j["cartesia"])
check("voices api", [v["id"] for v in cl.get("/api/cartesia/voices").get_json()["voices"]] == ["mine", "he-m", "he-f"])
rv = cl.get("/api/cartesia/preview/he-m")
check("preview api returns audio", rv.status_code == 200 and rv.data[:4] == b"RIFF")
check("preview api refuses odd ids", cl.get("/api/cartesia/preview/..%2Fx").status_code == 404)

rv = cl.post("/api/jobs", json={"type": "dub", "video": tok, "cues": CUES, "only": []})
check("dub: nothing changed is refused", rv.status_code >= 400 and "לא שיניתם" in rv.get_json()["error"])
rv = cl.post("/api/jobs", json={"type": "dub", "video": tok, "cues": "x", "only": [0]})
check("dub: broken text is refused", rv.status_code >= 400)
cues = [list(c) for c in CUES]
cues[0][2] = "משהו אחר"
rv = cl.post("/api/jobs", json={"type": "dub", "video": tok, "cues": cues, "only": [0], "cvoice": "speaker"})
job = rv.get_json()
import time  # noqa: E402
for _ in range(120):
    jj = [x for x in cl.get("/api/jobs").get_json()["jobs"] if x["id"] == job["id"]][0]
    if jj["status"] in ("done", "error"):
        break
    time.sleep(0.5)
check("dub job: clones the speaker once, says the new line", jj["status"] == "done" and jj["result"]["lines"] == 1
      and [c for c in CALLS if c[0] == "TTS"][-1][1:3] == ("משהו אחר", "clone-1"), jj)
known = json.load(open(os.path.join(TMP, "data", "cartesia_clones.json"), encoding="utf-8"))
check("dub job: the clone is remembered for this video", list(known.values()) == ["clone-1"], known)

print("ALL PASS" if not fails else f"{len(fails)} FAILED: {fails}")
srv.shutdown()
sys.exit(1 if fails else 0)
