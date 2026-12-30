"""Voice changer tests: python tests/test_voice.py  (prints ALL PASS).
The conversion tests run only when the voice model is present
(models/openvoice, downloaded by the app on first use)."""
import os
import subprocess
import sys
import tempfile

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
TMP = tempfile.mkdtemp(prefix="voice-test-")
os.environ["STUDIO_DATA"] = os.path.join(TMP, "data")
os.environ.setdefault("STUDIO_MODELS", os.path.join(ROOT, "models"))

from studio import ff, voice  # noqa: E402

fails = []


def check(name, cond, info=""):
    print(("  ok   " if cond else "  FAIL ") + name + (f"  ({info})" if info and not cond else ""))
    if not cond:
        fails.append(name)


SR = voice.SR
# a video whose sound is real speech: the bundled preview of one voice
SPEECH = os.path.join(ROOT, "studio", "voices", "man_deep.mp3")
VID = os.path.join(TMP, "talk.mp4")
subprocess.run([ff.exe(), "-y", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc2=size=320x240:rate=25",
                "-i", SPEECH, "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", VID], check=True)
MUTE = os.path.join(TMP, "mute.mp4")
subprocess.run([ff.exe(), "-y", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc2=size=320x240:rate=25",
                "-t", "2", "-c:v", "libx264", "-pix_fmt", "yuv420p", MUTE], check=True)

# ---- the pieces that need no model ----------------------------------------
t = np.arange(SR * 2) / SR
tone = (0.3 * np.sin(2 * np.pi * 150 * t) + 0.15 * np.sin(2 * np.pi * 300 * t)).astype(np.float32)
spec = voice.spectrogram(tone)
check("spectrogram: OpenVoice shape [513, T]", spec.shape == (513, 1 + (len(tone) - voice.HOP) // voice.HOP), spec.shape)
check("spectrogram: the 150 Hz partial is the peak", abs(spec.mean(1).argmax() * SR / voice.N_FFT - 150) < 25)
check("pitch: a 150 Hz voice reads as 150", abs(voice.pitch_hz(tone) - 150) < 6, voice.pitch_hz(tone))
check("pitch: silence reads as 0", voice.pitch_hz(np.zeros(SR * 2, np.float32)) == 0)
check("pitch filter: none for no change", voice._pitch_filter(1.0) == "")
up = voice.read(VID, SR, voice._pitch_filter(1.5))
base = voice.read(VID, SR)
check("pitch filter: up a fifth keeps the length", abs(len(up) - len(base)) < SR * 0.1, (len(up), len(base)))
check("pitch filter: the voice really goes up", voice.pitch_hz(up) > voice.pitch_hz(base) * 1.3,
      (voice.pitch_hz(up), voice.pitch_hz(base)))

vs = voice.voices()
check("voices: 12 built-in, men, women and a child, each with a preview",
      len(vs) == 12 and {v["gender"] for v in vs} == {"m", "f", "c"}
      and all(os.path.exists(os.path.join(ROOT, "studio", "voices", v["id"] + ".mp3")) for v in vs), vs[:1])
check("voices: the tone vectors are not sent to the page", all("tone" not in v for v in vs))
check("voices: every tone vector has 256 numbers", all(len(voice._voice(v["id"])["tone"]) == 256 for v in vs))

for eid in voice.EFFECTS:
    out = os.path.join(TMP, f"fx_{eid}.mp4")
    r = voice.change(VID, out, effect=eid)
    i = ff.probe(out)
    check(f"effect {eid}: video kept whole, new sound", i["has_video"] and i["has_audio"]
          and abs(i["duration"] - ff.probe(VID)["duration"]) < 0.3 and r["effect"] == voice.EFFECTS[eid][0], i)
out = os.path.join(TMP, "pitch.mp4")
voice.change(VID, out, pitch=-7)
check("pitch only: no model needed, lower voice", voice.pitch_hz(voice.read(out)) < voice.pitch_hz(base) * 0.88,
      (voice.pitch_hz(voice.read(out)), voice.pitch_hz(base)))

for args, msg in (({}, "בחרו"), ({"effect": "nope"}, "האפקט")):
    try:
        voice.change(VID, os.path.join(TMP, "x.mp4"), **args)
        check("refuses " + str(args), False)
    except voice.VoiceError as e:
        check("refuses " + str(args), msg in str(e), str(e))
try:
    voice.change(MUTE, os.path.join(TMP, "x.mp4"), effect="echo")
    check("refuses a video with no sound", False)
except voice.VoiceError as e:
    check("refuses a video with no sound", "אין קול" in str(e), str(e))

# ---- the API ---------------------------------------------------------------
from studio import app as webapp  # noqa: E402

c = webapp.app.test_client()
j = c.get("/api/voices").get_json()
check("api: voices and effects listed", len(j["voices"]) == 12 and len(j["effects"]) == len(voice.EFFECTS))
check("api: a voice preview is served", c.get("/media/v/child.mp3").status_code == 200)
with open(VID, "rb") as f:
    tok = c.post("/api/upload", data={"file": (f, "talk.mp4")}, content_type="multipart/form-data").get_json()["token"]
for body, msg in (({}, "בחרו"), ({"voice": "nope"}, "לא קיים"), ({"effect": "nope"}, "לא קיים"),
                  ({"sample": "u:missing.wav"}, "לא נמצא")):
    r = c.post("/api/jobs", json=dict(body, type="voice", video=tok))
    check("api refuses " + str(body), r.status_code == 400 and msg in r.get_json()["error"], r.get_json())
r = c.post("/api/jobs", json={"type": "voice", "video": tok, "effect": "radio"})
check("api: an effect job starts", r.status_code == 200 and r.get_json()["kind"] == "voice", r.get_json())
jid = r.get_json()["id"]
import time  # noqa: E402
for _ in range(120):
    jj = [x for x in c.get("/api/jobs").get_json()["jobs"] if x["id"] == jid][0]
    if jj["status"] in ("done", "error"):
        break
    time.sleep(0.5)
check("api: the effect job finishes with a playable video", jj["status"] == "done" and jj.get("url"), jj)

# ---- conversion (needs the model) ------------------------------------------
if voice.ready():
    tgt = voice._voice("woman_mid")
    out = os.path.join(TMP, "woman.mp4")
    r = voice.change(VID, out, voice="woman_mid")
    y = voice.read(out)
    t_out = voice.tone_color(y); t_out /= np.linalg.norm(t_out)
    t_tgt = np.array(tgt["tone"]); t_tgt /= np.linalg.norm(t_tgt)
    t_src = voice.tone_color(base); t_src /= np.linalg.norm(t_src)
    check("convert: sounds like the new voice, not the old one", float(t_out @ t_tgt) > float(t_out @ t_src) + 0.1,
          (float(t_out @ t_tgt), float(t_out @ t_src)))
    check("convert: a man's voice goes up to a woman's pitch", abs(voice.pitch_hz(y) - tgt["f0"]) < 35,
          (voice.pitch_hz(y), tgt["f0"], r["pitch_shift"]))
    check("convert: same length, picture copied", abs(len(y) - len(base)) < SR * 0.15 and ff.probe(out)["width"] == 320)
    out2 = os.path.join(TMP, "nomatch.mp4")
    r2 = voice.change(VID, out2, voice="woman_mid", match_pitch=False)
    check("convert: pitch matching can be turned off", r2["pitch_shift"] == 1.0, r2)
    ref = os.path.join(ROOT, "studio", "voices", "woman_young.mp3")
    out3 = os.path.join(TMP, "clone.mp4")
    r3 = voice.change(VID, out3, sample=ref)
    t3 = voice.tone_color(voice.read(out3)); t3 /= np.linalg.norm(t3)
    t_ref = voice.tone_color(voice.read(ref)); t_ref /= np.linalg.norm(t_ref)
    check("clone: takes the voice from a file", float(t3 @ t_ref) > float(t3 @ t_src) and r3["voice"] == "הקול מהקובץ",
          (float(t3 @ t_ref), float(t3 @ t_src)))
else:
    print("  (voice model not present: conversion tests skipped)")

print("ALL PASS" if not fails else f"{len(fails)} FAILED: {fails}")
