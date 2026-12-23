"""The studio's ComfyUI node that follows the chosen person:  python tests/test_pick.py

Runs the node over the REAL PoseAndFaceDetection and YOLO selection code of
ComfyUI-WanAnimatePreprocess (the pinned commit; taken from the bundled
ComfyUI if it is there, else downloaded), with the ONNX models and torch
replaced by stand-ins: two people in the frame, the node must keep the one
the studio points at, frame after frame, and hand SAM2 that one's box.
"""
import importlib.util
import io
import os
import sys
import tempfile
import types
import urllib.request
import zipfile

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from studio import setup_comfy  # noqa: E402

fails = []


def check(name, cond, info=""):
    print(("  ok   " if cond else "  FAIL ") + name + (f"  ({info})" if info and not cond else ""))
    if not cond:
        fails.append(name)


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, os.path.join(path, "__init__.py"), submodule_search_locations=[path])
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


pick = load("studio_pick", os.path.join(ROOT, "studio", "comfy_nodes", "studio_pick"))

# ---- the choice itself -------------------------------------------------------
A = [100, 50, 300, 470, 0.9, 0]     # big person on the left
B = [500, 80, 640, 470, 0.8, 0]     # smaller person on the right
check("face inside a box picks that box", pick.choose([A, B], [570, 120], None) == 1)
check("no face: follows the box from the frame before", pick.choose([A, B], None, B[:4]) == 1)
check("no face, nothing before: no opinion", pick.choose([A, B], None, None) == -1)
check("face outside every box: falls back to the frame before", pick.choose([A, B], [5, 5], B[:4]) == 1)
front = [380, 60, 700, 470, 0.9, 0]     # someone in front whose box also holds B's face
check("overlapping boxes: the one whose head is where the face is",
      pick.choose([front, B], [570, 105], None) == 1 and pick.choose([front, B], [540, 100], None) == 0)
check("points: leading frames without a face take the first seen face",
      pick.parse_points('{"points": [null, null, [1, 2], null]}') == [[1, 2], [1, 2], [1, 2], None])
check("points: bad input is no points", pick.parse_points("not json") == [] and pick.parse_points("") == [])

# ---- the real upstream node ---------------------------------------------------
repo, sha = setup_comfy.PINS["custom_nodes/ComfyUI-WanAnimatePreprocess"]
src = os.path.join(setup_comfy.BUNDLE, "ComfyUI", "custom_nodes", "ComfyUI-WanAnimatePreprocess")
if not os.path.exists(os.path.join(src, "nodes.py")):
    tmp = tempfile.mkdtemp(prefix="wap-")
    with urllib.request.urlopen(f"https://codeload.github.com/{repo}/zip/{sha}", timeout=120) as r:
        zipfile.ZipFile(io.BytesIO(r.read())).extractall(tmp)
    src = os.path.join(tmp, os.listdir(tmp)[0])

# what nodes.py imports from ComfyUI and torch
torch = types.ModuleType("torch")
torch.Tensor = type("Tensor", (), {})
torch.from_numpy = lambda a: a
sys.modules["torch"] = torch
fp = types.ModuleType("folder_paths")
fp.models_dir = tempfile.mkdtemp()
fp.folder_names_and_paths = {"detection": ([], {".onnx"})}
fp.filename_list_cache = {}
fp.add_model_folder_path = lambda *a, **k: None
fp.get_filename_list = lambda *a: []
sys.modules["folder_paths"] = fp
comfy_pkg, mm, cu = types.ModuleType("comfy"), types.ModuleType("comfy.model_management"), types.ModuleType("comfy.utils")
mm.get_torch_device = mm.unet_offload_device = lambda: "cpu"
cu.ProgressBar = type("ProgressBar", (), {"__init__": lambda s, n: None, "update_absolute": lambda s, *a: None,
                                          "update": lambda s, *a: None})
comfy_pkg.model_management, comfy_pkg.utils = mm, cu
sys.modules.update({"comfy": comfy_pkg, "comfy.model_management": mm, "comfy.utils": cu})
if "onnxruntime" not in sys.modules:
    try:
        import onnxruntime  # noqa: F401
    except ImportError:
        sys.modules["onnxruntime"] = types.ModuleType("onnxruntime")

wap = load("wap_pkg", src)
reg = types.ModuleType("nodes")
reg.NODE_CLASS_MAPPINGS = wap.NODE_CLASS_MAPPINGS
sys.modules["nodes"] = reg
Yolo = sys.modules["wap_pkg.models.onnx_models"].Yolo

H, W, N = 480, 832, 6
# person A (big, left) all along; person B (right) walks left; B is the chosen one
boxes_at = lambda i: [[60, 40, 360, 470, 0.92, 0], [520 - 30 * i, 120, 700 - 30 * i, 470, 0.85, 0]]


class FakeSession:
    def __init__(self):
        self.frame = -1

    def get_inputs(self):
        return [types.SimpleNamespace(name="images", shape=[1, 3, 640, 640])]

    def run(self, names, feeds):
        self.frame += 1
        return [np.zeros((1, 1, 6), np.float32)]


def make_yolo():
    y = object.__new__(Yolo)
    y.__dict__.update(threshold_conf=0.05, threshold_multi_persons=0.1, threshold_iou=0.5, threshold_bbox_shape_ratio=0.4,
                      input_resolution=(640, 640), cat_id=[1], select_type="max", strict=True, sorted_func=None,
                      input_width=640, input_height=640, session=FakeSession())
    y.postprocess = lambda output, shape_raw, cat_id=[1]: np.array(boxes_at(y.session.frame), np.float32)
    y.reinit = y.cleanup = lambda: None
    return y


class FakePose:
    """Body keypoints spread over whichever box it is handed (via center/scale)."""
    def __init__(self):
        self.centers = []

    def reinit(self):
        pass

    cleanup = reinit

    def __call__(self, img, center, scale):
        c = np.array(center, np.float32).reshape(2)
        self.centers.append(c)
        pts = np.zeros((1, 133, 3), np.float32)
        pts[0, :, 0], pts[0, :, 1], pts[0, :, 2] = c[0], c[1], 0.9
        pts[0, 23:91, 0] += np.linspace(-15, 15, 68)          # a face, so its crop is not empty
        pts[0, 23:91, 1] += np.linspace(-80, -50, 68)
        return pts


images = types.SimpleNamespace(shape=(N, H, W, 3), numpy=lambda: np.random.rand(N, H, W, 3).astype(np.float32))
face_of_b = lambda i: [(520 - 30 * i + 700 - 30 * i) / 2, 160]

# without a target: the original behaviour, the bigger person A
pose = FakePose()
model = {"yolo": make_yolo(), "vitpose": pose}
out = pick.StudioPoseAndFaceDetection().process(model, images, W, H, target="")
check("no target: same as the original node (the largest person)",
      out[3] == [(60, 40, 360, 470)] and all(abs(c[0] - 210) < 1 for c in pose.centers), (out[3], pose.centers[:2]))

# B's face given in every other frame only
pts = [face_of_b(i) if i % 2 == 0 else None for i in range(N)]
pose = FakePose()
yolo = make_yolo()
model = {"yolo": yolo, "vitpose": pose}
out = pick.StudioPoseAndFaceDetection().process(model, images, W, H,
                                                target=__import__("json").dumps({"points": pts}))
want = [(520 - 30 * i + 700 - 30 * i) / 2 for i in range(N)]
check("target: SAM2 gets the chosen person's box", out[3] == [(520, 120, 700, 470)], out[3])
check("target: pose follows the chosen person in every frame, also where the face was not seen",
      [round(float(c[0])) for c in pose.centers] == [round(x) for x in want], ([round(float(c[0])) for c in pose.centers], want))
check("target: the detector is left as it was", yolo.sorted_func is None)
fb = out[4]
check("target: face crops are the chosen person's", all(abs((b[0] + b[2]) / 2 - x) < 40 for b, x in zip(fb, want)), fb)

# the first frames do not show the face: still B, from frame 0 (SAM2 starts there)
pts = [None, None, face_of_b(2), None, None, None]
pose = FakePose()
out = pick.StudioPoseAndFaceDetection().process({"yolo": make_yolo(), "vitpose": pose}, images, W, H,
                                                target=__import__("json").dumps({"points": pts}))
check("face first seen in frame 3: frame 0 already picks the chosen person", out[3][0][0] >= 400, out[3])

print("ALL PASS" if not fails else f"{len(fails)} FAILED: {fails}")
sys.exit(1 if fails else 0)
