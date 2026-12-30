"""Converter + recipe tests (no GPU, no real ComfyUI):  python tests/test_convert.py"""
import json
import os
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from studio import comfy, ff, recipes, wfconvert as wc  # noqa: E402

fails = []


def check(name, cond, info=""):
    print(("  ok   " if cond else "  FAIL ") + name + (f"  ({info})" if info and not cond else ""))
    if not cond:
        fails.append(name)


# ---- widget mapping against a realistic object_info ------------------------
OI = {
    "KSampler": {"input": {"required": {
        "model": ["MODEL"], "seed": ["INT", {"default": 0, "control_after_generate": True}],
        "steps": ["INT", {"default": 20}], "cfg": ["FLOAT", {"default": 8.0}],
        "sampler_name": [["euler", "uni_pc"]], "scheduler": [["simple", "karras"]],
        "positive": ["CONDITIONING"], "negative": ["CONDITIONING"], "latent_image": ["LATENT"],
        "denoise": ["FLOAT", {"default": 1.0}]}},
        "input_order": {"required": ["model", "seed", "steps", "cfg", "sampler_name", "scheduler", "positive",
                                     "negative", "latent_image", "denoise"]}, "output": ["LATENT"]},
    "LoadImage": {"input": {"required": {"image": [["a.png", "b.png"], {"image_upload": True}]}}, "output": ["IMAGE", "MASK"]},
    "SaveVideo": {"input": {"required": {"video": ["VIDEO"], "filename_prefix": ["STRING", {"default": "video/ComfyUI"}],
                                         "format": ["COMFY_DYNAMICCOMBO_V3", {"options": [
                                             {"key": "auto", "inputs": {"required": {"codec": ["COMFY_DYNAMICCOMBO_V3", {"options": [
                                                 {"key": "auto", "inputs": {}}, {"key": "h264", "inputs": {"optional": {}}}]}]}}},
                                             {"key": "mp4", "inputs": {"required": {}}}]}]}},
                  "input_order": {"required": ["video", "filename_prefix", "format"]}, "output_node": True, "output": []},
    "Enc": {"input": {"required": {"clip": ["CLIP"], "text": ["STRING", {"multiline": True}]}}, "output": ["CONDITIONING"]},
    "Clip": {"input": {"required": {"name": [["c.safetensors"]]}}, "output": ["CLIP"]},
    "Make": {"input": {"required": {"cond": ["CONDITIONING"], "image": ["IMAGE"], "width": ["INT", {"default": 64}]}}, "output": ["VIDEO"]},
    "Int": {"input": {"required": {"value": ["INT", {"control_after_generate": True}]}}, "output": ["INT"]},
}
m = wc.map_widgets(OI["KSampler"], [123, "randomize", 6, 1.0, "uni_pc", "simple", 0.8])
check("control_after_generate skipped", m == {"seed": 123, "steps": 6, "cfg": 1.0, "sampler_name": "uni_pc",
                                               "scheduler": "simple", "denoise": 0.8}, m)
check("upload widget skipped", wc.map_widgets(OI["LoadImage"], ["b.png", "image"]) == {"image": "b.png"})
m = wc.map_widgets(OI["SaveVideo"], ["vid/x", "auto", "auto"])
check("dynamic combo nests its child", m == {"filename_prefix": "vid/x", "format": "auto", "format.codec": "auto"}, m)
inp = {"filename_prefix": "x"}
wc.fill_defaults(OI["SaveVideo"], inp)
check("defaults fill dynamic combos", inp == {"filename_prefix": "x", "format": "auto", "format.codec": "auto"}, inp)

# a graph with a subgraph (promoted widget, unbound input), a reroute and a bypassed node
SUB = {"id": "sub-1", "name": "S",
       "inputs": [{"name": "image", "linkIds": [101]}, {"name": "width", "linkIds": [102]}, {"name": "text", "linkIds": [103]}],
       "outputs": [{"name": "VIDEO", "linkIds": [104]}],
       "nodes": [
           {"id": 1, "type": "Clip", "widgets_values": ["c.safetensors"], "inputs": [], "outputs": [{"type": "CLIP"}]},
           {"id": 2, "type": "Enc", "title": "Positive", "widgets_values": ["inner default"],
            "inputs": [{"name": "clip", "link": 100}, {"name": "text", "link": 103, "widget": {"name": "text"}}]},
           {"id": 3, "type": "Make", "widgets_values": [64],
            "inputs": [{"name": "cond", "link": 105}, {"name": "image", "link": 101}, {"name": "width", "link": 102, "widget": {"name": "width"}}]},
       ],
       "links": [{"id": 100, "origin_id": 1, "origin_slot": 0, "target_id": 2, "target_slot": 0},
                 {"id": 101, "origin_id": -10, "origin_slot": 0, "target_id": 3, "target_slot": 1},
                 {"id": 102, "origin_id": -10, "origin_slot": 1, "target_id": 3, "target_slot": 2},
                 {"id": 103, "origin_id": -10, "origin_slot": 2, "target_id": 2, "target_slot": 1},
                 {"id": 105, "origin_id": 2, "origin_slot": 0, "target_id": 3, "target_slot": 0},
                 {"id": 104, "origin_id": 3, "origin_slot": 0, "target_id": -20, "target_slot": 0}]}
UI = {"nodes": [
    {"id": 10, "type": "LoadImage", "title": "Reference Image", "widgets_values": ["a.png", "image"], "outputs": [{"type": "IMAGE"}, {"type": "MASK"}]},
    {"id": 11, "type": "Reroute", "inputs": [{"name": "", "link": 1}], "outputs": [{"type": "IMAGE"}]},
    {"id": 12, "type": "sub-1", "inputs": [{"name": "image", "link": 2}], "widgets_values": [512],
     "properties": {"proxyWidgets": [["-1", "width"], ["-1", "text"]]}},
    {"id": 13, "type": "SaveVideo", "widgets_values": ["out/x", "auto", "auto"], "inputs": [{"name": "video", "link": 3}]},
    {"id": 14, "type": "MarkdownNote", "widgets_values": ["hi"]},
    {"id": 15, "type": "SaveVideo", "mode": 2, "widgets_values": ["muted", "auto", "auto"], "inputs": [{"name": "video", "link": None}]},
], "links": [[1, 10, 0, 11, 0, "IMAGE"], [2, 11, 0, 12, 0, "IMAGE"], [3, 12, 0, 13, 0, "VIDEO"]],
    "definitions": {"subgraphs": [SUB]}}
api = wc.convert(UI, OI)
check("subgraph flattened with prefixed ids", set(api) == {"10", "12:1", "12:2", "12:3", "13"}, sorted(api))
check("reroute resolved", api["12:3"]["inputs"]["image"] == ["10", 0], api.get("12:3"))
check("promoted widget value bound", api["12:3"]["inputs"]["width"] == 512, api.get("12:3"))
check("unbound promoted input keeps inner value", api["12:2"]["inputs"]["text"] == "inner default", api.get("12:2"))
check("output wired through the subgraph", api["13"]["inputs"]["video"] == ["12:3", 0], api.get("13"))
check("titles kept", api["10"]["_meta"]["title"] == "Reference Image")
try:
    wc.convert({"nodes": [{"id": 1, "type": "Nope", "widgets_values": []}], "links": []}, {})
    check("no output node is an error", False)
except wc.ConvertError:
    check("no output node is an error", True)


# ---- the two bundled templates: structure ---------------------------------
def fake_info(ui: dict) -> dict:
    """object_info shaped after the template itself (names as wired there)."""
    subs = {s["id"] for s in (ui.get("definitions") or {}).get("subgraphs", [])}
    nodes = ui["nodes"] + [n for s in (ui.get("definitions") or {}).get("subgraphs", []) for n in s["nodes"]]
    real = {"PrimitiveInt": ["value"], "LoadImage": ["image"], "LoadVideo": ["file"], "CLIPTextEncode": ["text"],
            "CreateVideo": ["fps"], "WanVaceToVideo": ["width", "height", "length", "batch_size", "strength"],
            "OnnxDetectionModelLoader": ["vitpose_model", "yolo_model", "onnx_device"]}
    oi = {}
    for n in nodes:
        t = n["type"]
        if t in subs or t in wc.VIRTUAL:
            continue
        req = {i["name"]: [i.get("type") or "*"] for i in n.get("inputs") or [] if not i.get("widget")}
        wv = n.get("widgets_values")
        if isinstance(wv, dict):
            for k in wv:
                req.setdefault(k, ["STRING", {}])
        else:
            names = real.get(t) or [i["widget"]["name"] for i in n.get("inputs") or [] if i.get("widget")]
            vals = [v for v in (wv or []) if not (isinstance(v, str) and v in wc.CONTROL)]
            if t in ("LoadImage", "LoadVideo"):
                vals = vals[:1]
            for j, v in enumerate(vals):
                req.setdefault(names[j] if j < len(names) else f"w{j}", ["STRING", {}])
        oi.setdefault(t, {"input": {"required": {}}, "output_node": t in ("SaveVideo",)})["input"]["required"].update(req)
    return oi


for kind in ("character", "edit"):
    ui = recipes._ui(kind)
    oi = fake_info(ui)
    api = recipes.build(kind, oi, video="seg.mp4", image="ref.png" if kind == "character" else "", prompt="a knight",
                        width=480, height=848, frames=81)
    dangling = [(k, n) for k, v in api.items() for n, x in v["inputs"].items()
                if isinstance(x, list) and len(x) == 2 and isinstance(x[0], str) and x[0] not in api]
    outs = [k for k, v in api.items() if v["class_type"] == "SaveVideo"]
    check(f"{kind}: no dangling links", not dangling, dangling)
    check(f"{kind}: exactly one output, marked", len(outs) == 1 and api[outs[0]]["_meta"]["title"] == "studio_output", outs)
    if kind == "character":
        v = [x for x in api.values() if x["class_type"] == "VHS_LoadVideo"]
        check("character: video fed, no frame cap", v and v[0]["inputs"]["video"] == "seg.mp4" and v[0]["inputs"]["frame_load_cap"] == 0)
        check("character: reference image fed", any(x["inputs"].get("image") == "ref.png" for x in api.values() if x["class_type"] == "LoadImage"))
        wh = sorted((x["_meta"]["title"], x["inputs"]["value"]) for x in api.values() if x["class_type"] == "PrimitiveInt" and x["_meta"]["title"] in ("Width", "Height"))
        check("character: size follows the video", wh == [("Height", 848), ("Width", 480)], wh)
        check("character: prompt fed (+ a word for the hands)", any(x["inputs"].get("text") == "a knight" + recipes.HANDS for x in api.values() if x["class_type"] == "CLIPTextEncode"))
        check("character: pose + mask nodes kept", {"PoseAndFaceDetection", "Sam2Segmentation", "WanAnimateToVideo"} <= {x["class_type"] for x in api.values()})
    else:
        types = {x["class_type"] for x in api.values()}
        check("edit: Canny turned on", "Canny" in types, types)
        check("edit: 1.3B model chosen", any(x["inputs"].get("unet_name", x["inputs"].get("w0")) == "wan2.1_vace_1.3B_fp16.safetensors"
                                            for x in api.values() if x["class_type"] == "UNETLoader"))
        check("edit: no reference image -> LoadImage dropped", "LoadImage" not in types)
        vace = [x for x in api.values() if x["class_type"] == "WanVaceToVideo"][0]["inputs"]
        check("edit: size + length set", (vace["width"], vace["height"], vace["length"]) == (480, 848, 81), vace)

# ---- low-memory mode (4-6GB cards) ----------------------------------------
check("size: 4GB card -> ~360p, keeps the shape", (recipes.size_for(1920, 1080, 4.0), recipes.size_for(1080, 1920, 4.0))
      == ((640, 368), (368, 640)), (recipes.size_for(1920, 1080, 4.0), recipes.size_for(1080, 1920, 4.0)))
check("size: 8GB card unchanged, 'fast' still 480p on 4GB",
      recipes.size_for(1920, 1080, 8.0) == (848, 480) == recipes.size_for(1920, 1080, 4.0, "fast"))
check("low_vram only for 4-7.5GB", [recipes.low_vram(v) for v in (0, 4.0, 6.0, 8.0, 24.0)] == [False, True, True, False, False])
for kind in ("character", "edit"):
    oi = fake_info(recipes._ui(kind))
    normal = recipes.build(kind, oi, video="s.mp4", image="r.png" if kind == "character" else "", prompt="x")
    low = recipes.build(kind, oi, video="s.mp4", image="r.png" if kind == "character" else "", prompt="x", low_memory=True)
    ct = lambda a: sorted(v["class_type"] for v in a.values())
    tiled = [v["inputs"] for v in low.values() if v["class_type"] == "VAEDecodeTiled"]
    check(f"{kind} low memory: VAE decodes in tiles, wired like before",
          "VAEDecode" in ct(normal) and "VAEDecode" not in ct(low) and len(tiled) == 1
          and {"samples", "vae", "tile_size", "overlap", "temporal_size", "temporal_overlap"} <= set(tiled[0])
          and [c if c != "VAEDecodeTiled" else "VAEDecode" for c in ct(low)] == ct(normal), tiled)
    if kind == "character":
        dev = lambda a: [v["inputs"]["onnx_device"] for v in a.values() if v["class_type"] == "OnnxDetectionModelLoader"]
        check("character low memory: pose detector on the CPU",
              dev(normal) == ["CUDAExecutionProvider"] and dev(low) == ["CPUExecutionProvider"], (dev(normal), dev(low)))

# ---- 480p on a small card, the chosen person, delivered size --------------
check("size: 480 / 360 on request, whatever the card",
      recipes.size_for(1920, 1080, 4.0, "480") == (848, 480) and recipes.size_for(1920, 1080, 24.0, "360") == (640, 368))
check("segments: 480p on 4GB goes in 45-frame segments, 360p and 8GB stay at 81",
      (recipes.seg_len(4.0, 848, 480), recipes.seg_len(4.0, 640, 368), recipes.seg_len(8.0, 848, 480)) == (45, 81, 81))
def _covered(segs):
    got, done = [], 0
    for s0, n, carry, end in segs:
        assert s0 == (done - recipes.CARRY if carry else done), segs      # carries on from the last kept frames, or starts fresh where the last one ended
        got += list(range(s0 + (recipes.CARRY if carry else 0), end))
        assert end <= s0 + n, segs
        done = end
    return got


ch = recipes.chain(112, 45)
check("chain of 45: 7s covered once, each piece carries on from the last 5 frames",
      _covered(ch) == list(range(112)) and all((n - 1) % 4 == 0 for _, n, _, _ in ch) and ch[0] == (0, 45, False, 45)
      and all(c for _, _, c, _ in ch[1:]), ch)
check("chain: short video = one piece; tail piece only as long as needed",
      recipes.chain(30, 81) == [(0, 33, False, 30)] and recipes.chain(90, 81) == [(0, 81, False, 81), (76, 17, True, 90)],
      recipes.chain(90, 81))
cc = recipes.chain(200, 45, cuts=[30, 33, 120])
check("chain: pieces end exactly on the cuts and the next starts fresh there; nothing missed or doubled",
      _covered(cc) == list(range(200)) and cc[0] == (0, 33, False, 30) and cc[1][:3] == (30, 45, False)
      and any(x[0] == 120 and not x[2] for x in cc) and all((n - 1) % 4 == 0 for _, n, _, _ in cc), cc)
mot = recipes.build("character", fake_info(recipes._ui("character")), video="s.mp4", image="r.png", motion="m.mp4")
wan = [v for v in mot.values() if v["class_type"] == "WanAnimateToVideo"]
check("continue_motion: the previous frames are loaded and wired into Wan",
      mot.get("studio_motion", {}).get("inputs", {}).get("video") == "m.mp4" and wan
      and wan[0]["inputs"]["continue_motion"] == ["studio_motion", 0]
      and wan[0]["inputs"]["continue_motion_max_frames"] == recipes.CARRY, wan)
check("delivered size: back up toward the source, never below the render",
      (comfy.out_size(1920, 1080, 640, 368), comfy.out_size(640, 360, 848, 480), comfy.out_size(3840, 2160, 848, 480))
      == ((1878, 1080), (848, 480), (1920, 1086)),
      (comfy.out_size(1920, 1080, 640, 368), comfy.out_size(640, 360, 848, 480), comfy.out_size(3840, 2160, 848, 480)))
oi = fake_info(recipes._ui("character"))
plain = recipes.build("character", oi, video="s.mp4", image="r.png")
picked = recipes.build("character", oi, video="s.mp4", image="r.png", target='{"points": [[1, 2]]}')
pk = [v for v in picked.values() if v["class_type"] == recipes.PICK_NODE]
orig = [v for v in plain.values() if v["class_type"] == "PoseAndFaceDetection"]
check("chosen person: detection node swapped, same wiring, target added",
      len(pk) == 1 and len(orig) == 1 and "PoseAndFaceDetection" not in {v["class_type"] for v in picked.values()}
      and {k: v for k, v in pk[0]["inputs"].items() if k != "target"} == orig[0]["inputs"]
      and pk[0]["inputs"]["target"] == '{"points": [[1, 2]]}', pk)

# ---- segmented run against a fake ComfyUI --------------------------------
TMP = tempfile.mkdtemp(prefix="studio-conv-")
SRC = os.path.join(TMP, "src.mp4")
subprocess.run([ff.exe(), "-y", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=30",
                "-f", "lavfi", "-i", "sine=frequency=300", "-t", "7", "-c:v", "libx264", "-pix_fmt", "yuv420p",
                "-c:a", "aac", "-shortest", SRC], check=True)
CLIP = os.path.join(TMP, "clip.mp4")      # what the fake "model" returns: 81 frames, silent
subprocess.run([ff.exe(), "-y", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc=size=848x480:rate=16",
                "-frames:v", "81", "-c:v", "libx264", "-pix_fmt", "yuv420p", CLIP], check=True)
OI_CHAR = fake_info(recipes._ui("character"))
for c in ("WanAnimateToVideo", "VHS_LoadVideo", "PoseAndFaceDetection", "Sam2Segmentation"):
    OI_CHAR.setdefault(c, {"input": {"required": {}}})
seen = {"prompts": 0, "uploads": 0, "vram": 8}


class Fake(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, b, ctype="application/json"):
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        if self.path == "/system_stats":
            self._send(json.dumps({"devices": [{"name": "cuda:0 Fake", "vram_total": seen["vram"] * 2 ** 30}]}).encode())
        elif self.path == "/object_info":
            self._send(json.dumps(OI_CHAR).encode())
        elif self.path.startswith("/history/"):
            pid = self.path.split("/")[-1]
            self._send(json.dumps({pid: {"status": {"status_str": "success", "completed": True}, "outputs": {
                "19": {"images": [{"filename": "res.mp4", "subfolder": "", "type": "output"}]}}}}).encode())
        elif self.path.startswith("/view?"):
            with open(CLIP, "rb") as f:
                self._send(f.read(), "video/mp4")

    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"]))
        if self.path == "/upload/image":
            seen["uploads"] += 1
            self._send(json.dumps({"name": f"up{seen['uploads']}.mp4", "subfolder": ""}).encode())
        elif self.path == "/prompt":
            seen["prompts"] += 1
            seen["last"] = json.loads(body)["prompt"]
            seen.setdefault("all", []).append(seen["last"])
            self._send(json.dumps({"prompt_id": f"p{seen['prompts']}"}).encode())


srv = ThreadingHTTPServer(("127.0.0.1", 0), Fake)
threading.Thread(target=srv.serve_forever, daemon=True).start()
img = os.path.join(TMP, "ref.png")
ff.imwrite(img, __import__("numpy").zeros((64, 64, 3), "uint8"))
out = os.path.join(TMP, "out.mp4")
res = comfy.run_recipe("character", out, video=SRC, image=img, prompt="", url=f"http://127.0.0.1:{srv.server_port}")
o = ff.probe(out)
frames = sum(1 for _ in ff.read_frames(out, 64, 64))
check("segmented run: 7s at 16fps = 112 frames in 2 segments", res["segments"] == 2 and frames == 112, (res, frames))
check("segmented run: original sound added back", o["has_audio"] and abs(o["duration"] - 7) < 0.3, o)
check("segmented run: size follows the video (16:9 -> 848x480)", (o["width"], o["height"]) == (848, 480), o)
check("segmented run: one upload per segment, the photo, and the carried frames", seen["uploads"] == 4 and seen["prompts"] == 2,
      seen["uploads"])


def _seeds(api):
    return sorted({v["inputs"][k] for v in api.values() for k in ("seed", "noise_seed") if isinstance(v["inputs"].get(k), int)}
                  | {v["inputs"]["value"] for v in api.values() if v["class_type"] == "PrimitiveInt"
                     and "seed" in str(v.get("_meta", {}).get("title", "")).lower()})


a1, a2 = seen["all"][-2:]
check("segmented run: same seed in every segment, second one carries on from the first",
      _seeds(a1) and _seeds(a1) == _seeds(a2) and "studio_motion" not in a1 and "studio_motion" in a2, (_seeds(a1), _seeds(a2)))
check("segmented run on 8GB: full VAE decode", "VAEDecode" in {v["class_type"] for v in seen["last"].values()})
seen["vram"] = 4
comfy.run_recipe("character", out, video=SRC, image=img, prompt="", url=f"http://127.0.0.1:{srv.server_port}",
                 max_seconds=2)
o = ff.probe(out)
types = {v["class_type"] for v in seen["last"].values()}
check("segmented run on a 4GB card: low-memory prompt, 640x368",
      "VAEDecodeTiled" in types and "VAEDecode" not in types and (o["width"], o["height"]) == (640, 368), (types, o))

# the chosen person: points found per segment and handed to our node
from studio import faceswap  # noqa: E402
calls = []


def fake_points(models_dir, frames, emb):
    n = sum(1 for _ in frames)
    calls.append(n)
    return [[10.0, 20.0] if i % 2 else None for i in range(n)]


faceswap.face_points = fake_points
seen["vram"] = 8
res = comfy.run_recipe("character", out, video=SRC, image=img, prompt="", url=f"http://127.0.0.1:{srv.server_port}",
                       max_seconds=2, target_embedding=[0.0] * 512, models_dir="x", face_lock=False)
check("chosen person, ComfyUI without our node: falls back to the largest, says so",
      "note" in res and not calls and "PoseAndFaceDetection" in {v["class_type"] for v in seen["last"].values()}, res)
OI_CHAR[recipes.PICK_NODE] = {"input": {"required": {}}}
res = comfy.run_recipe("character", out, video=SRC, image=img, prompt="", url=f"http://127.0.0.1:{srv.server_port}",
                       max_seconds=2, target_embedding=[0.0] * 512, models_dir="x", face_lock=False)
pk = [v for v in seen["last"].values() if v["class_type"] == recipes.PICK_NODE]
pts = json.loads(pk[0]["inputs"]["target"])["points"] if pk else []
check("chosen person: one point per segment frame reaches the node", calls == [33] and len(pts) == 33
      and pts[1] == [10.0, 20.0] and pts[0] is None and "note" not in res, (calls, len(pts), res))

# a bigger source comes back bigger than the render
BIG = os.path.join(TMP, "big.mp4")
subprocess.run([ff.exe(), "-y", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc2=size=1280x720:rate=30",
                "-t", "1", "-c:v", "libx264", "-pix_fmt", "yuv420p", BIG], check=True)
seen["vram"] = 4
res = comfy.run_recipe("character", out, video=BIG, image=img, prompt="", url=f"http://127.0.0.1:{srv.server_port}",
                       quality="480")
o = ff.probe(out)
check("480p on a 4GB card: rendered 848x480, delivered at the source size (1272x720)",
      res["render"] == "848x480" and (o["width"], o["height"]) == (1272, 720), (res, o))
seen["vram"] = 4
res = comfy.run_recipe("character", out, video=BIG, image=img, prompt="", url=f"http://127.0.0.1:{srv.server_port}",
                       quality="480", draft=True)
ks = [v["inputs"]["steps"] for v in seen["last"].values() if v["class_type"] == "KSampler"]
check("quick draft: 360p whatever the quality, 4 steps, marked as a draft",
      res["render"] == "640x368" and ks == [recipes.DRAFT_STEPS] and res.get("draft"), (res, ks))
ks = [v["inputs"]["steps"] for v in recipes.build("character", OI_CHAR, video="s.mp4", image="r.png").values()
      if v["class_type"] == "KSampler"]
check("full quality keeps the template's 6 steps", ks == [6], ks)
srv.shutdown()

print("ALL PASS" if not fails else f"{len(fails)} FAILED: {fails}")
sys.exit(1 if fails else 0)
