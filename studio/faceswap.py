"""Local face replacement, frame after frame. Plain ONNX models through
onnxruntime (DirectML on Windows - any DX12 GPU, CUDA, or CPU); no cloud.

  detect (SCRFD) -> align on 5 landmarks -> identity (ArcFace) ->
  swap (inswapper 128) -> occlusion mask (XSeg) -> optional restore (GFPGAN)
  -> paste back with a feathered mask. Landmarks are smoothed over time so
  the new face does not shimmer between frames.
"""
import os
import threading

import cv2
import numpy as np

from . import ff, hw

ARC = np.array([[38.2946, 51.6963], [73.5318, 51.5014], [56.0252, 71.7366],
                [41.5493, 92.3655], [70.7299, 92.2041]], np.float32)
ARC128 = ARC + np.array([8.0, 0.0], np.float32)
FFHQ512 = np.array([[192.98138, 239.94708], [318.90277, 240.1936], [256.63416, 314.01935],
                    [201.26117, 371.41043], [313.08905, 371.15118]], np.float32)

MODELS = {   # file -> (sha256, required)
    "scrfd_2.5g.onnx": ("2c07342347cef21a619c49dd5664fb8c09570ae9eda5bff3e385c11eafc45ada", True),
    "arcface_w600k_r50.onnx": ("f1f79dc3b0b79a69f94799af1fffebff09fbd78fd96a275fd8f0cbbea23270d1", True),
    "inswapper_128.onnx": ("a290273ed497312095dac48cdef20feec9d5208298223dd01288ab202b54bea7", True),
    "dfl_xseg.onnx": ("af105ae257170fdbc6a03460327b88d5c0b9a659aa4384fb8686ceead7294ad8", False),
    "gfpgan_1.4.onnx": ("accc4757b26bdb89b32b4d3500d4f79c9dff97c1dd7c7104bf9dcb95e3311385", False),
}
MODEL_URL = "https://github.com/facefusion/facefusion-assets/releases/download/models-3.0.0/"


def missing_models(models_dir: str, required_only: bool = True) -> list[str]:
    return [n for n, (_, req) in MODELS.items()
            if (req or not required_only) and not os.path.exists(os.path.join(models_dir, n))]


def umeyama(src: np.ndarray, dst: np.ndarray) -> np.ndarray:
    """Least-squares similarity transform (2x3) taking src points onto dst."""
    n = src.shape[0]
    mu_s, mu_d = src.mean(0), dst.mean(0)
    s, d = src - mu_s, dst - mu_d
    U, S, Vt = np.linalg.svd(d.T @ s / n)
    D = np.eye(2)
    if np.linalg.det(U) * np.linalg.det(Vt) < 0:
        D[1, 1] = -1
    R = U @ D @ Vt
    scale = float((S * np.diag(D)).sum() / max((s ** 2).sum() / n, 1e-9))
    M = np.zeros((2, 3), np.float32)
    M[:, :2] = scale * R
    M[:, 2] = mu_d - scale * R @ mu_s
    return M


def _iou(a, b) -> float:
    x1, y1, x2, y2 = max(a[0], b[0]), max(a[1], b[1]), min(a[2], b[2]), min(a[3], b[3])
    inter = max(0.0, x2 - x1) * max(0.0, y2 - y1)
    ua = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / ua if ua > 0 else 0.0


def _soft_box(size: int, border: float = 0.12, blur: float = 0.10) -> np.ndarray:
    m = np.zeros((size, size), np.float32)
    b = int(size * border)
    m[b:size - b, b:size - b] = 1.0
    return cv2.GaussianBlur(m, (0, 0), size * blur)


class FaceEngine:
    _lock = threading.Lock()

    def __init__(self, models_dir: str, providers: list | None = None, swapper: bool = True):
        import onnxruntime as ort
        self.dir = models_dir
        miss = missing_models(models_dir)
        if miss:
            raise RuntimeError("חסרים קובצי מודל: " + ", ".join(miss) + " - הריצו install.bat")
        self.providers = providers or hw.ort_providers()
        so = ort.SessionOptions()
        so.log_severity_level = 3
        if "DmlExecutionProvider" in self.providers:
            so.enable_mem_pattern = False
            so.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
        self._so, self._ort = so, ort
        self.det = self._load("scrfd_2.5g.onnx")
        self.rec = self._load("arcface_w600k_r50.onnx")
        self.swp = self._load("inswapper_128.onnx") if swapper else None
        self.emap = self._emap(os.path.join(models_dir, "inswapper_128.onnx")) if swapper else None
        self._occ = self._enh = None
        self.mask128 = _soft_box(128)
        self.mask512 = _soft_box(512, 0.10, 0.06)

    def _load(self, name: str):
        path = os.path.join(self.dir, name)
        try:
            return self._ort.InferenceSession(path, sess_options=self._so, providers=self.providers)
        except Exception as e:          # a GPU backend that cannot run this model: use the CPU
            if self.providers == ["CPUExecutionProvider"]:
                raise
            print(f"[faceswap] {name}: GPU backend failed ({e}); using CPU")
            return self._ort.InferenceSession(path, sess_options=self._ort.SessionOptions(),
                                              providers=["CPUExecutionProvider"])

    @staticmethod
    def _emap(path: str) -> np.ndarray:
        import onnx
        from onnx import numpy_helper
        init = onnx.load(path).graph.initializer[-1]
        e = numpy_helper.to_array(init)
        if e.shape != (512, 512):
            raise RuntimeError("inswapper: מטריצת הזהות לא נמצאה בקובץ המודל")
        return e.astype(np.float32)

    @property
    def occ(self):
        if self._occ is None and os.path.exists(os.path.join(self.dir, "dfl_xseg.onnx")):
            self._occ = self._load("dfl_xseg.onnx")
        return self._occ

    @property
    def enh(self):
        if self._enh is None and os.path.exists(os.path.join(self.dir, "gfpgan_1.4.onnx")):
            self._enh = self._load("gfpgan_1.4.onnx")
        return self._enh

    # ---- detection ---------------------------------------------------
    def detect(self, img: np.ndarray, thr: float = 0.5, size: int = 640) -> list[dict]:
        h, w = img.shape[:2]
        r = min(size / w, size / h)
        nw, nh = max(1, int(w * r)), max(1, int(h * r))
        canvas = np.zeros((size, size, 3), np.uint8)
        canvas[:nh, :nw] = cv2.resize(img, (nw, nh), interpolation=cv2.INTER_AREA if r < 1 else cv2.INTER_LINEAR)
        blob = cv2.dnn.blobFromImage(canvas, 1 / 128.0, (size, size), (127.5, 127.5, 127.5), swapRB=True)
        outs = self.det.run(None, {self.det.get_inputs()[0].name: blob})
        by = {1: {}, 4: {}, 10: {}}
        for o in outs:
            o = o.reshape(-1, o.shape[-1])
            by[o.shape[-1]][o.shape[0]] = o
        boxes, kpss, scores = [], [], []
        for n, sc in by[1].items():
            stride = int(round((size * size * 2 / n) ** 0.5))
            g = size // stride
            ys, xs = np.mgrid[:g, :g]
            ctr = np.stack([xs, ys], -1).reshape(-1, 2).astype(np.float32) * stride
            ctr = np.repeat(ctr, 2, axis=0)
            keep = np.where(sc[:, 0] >= thr)[0]
            if not len(keep):
                continue
            c, d, k = ctr[keep], by[4][n][keep] * stride, by[10][n][keep] * stride
            boxes.append(np.stack([c[:, 0] - d[:, 0], c[:, 1] - d[:, 1], c[:, 0] + d[:, 2], c[:, 1] + d[:, 3]], -1))
            kpss.append(k.reshape(-1, 5, 2) + c[:, None, :])
            scores.append(sc[keep, 0])
        if not boxes:
            return []
        boxes, kpss, scores = np.concatenate(boxes) / r, np.concatenate(kpss) / r, np.concatenate(scores)
        order, keep = scores.argsort()[::-1], []
        while len(order):
            i = order[0]
            keep.append(i)
            order = np.array([j for j in order[1:] if _iou(boxes[i], boxes[j]) < 0.4], dtype=int)
        return [{"bbox": boxes[i].astype(np.float32), "kps": kpss[i].astype(np.float32),
                 "score": float(scores[i])} for i in keep]

    def embed(self, img: np.ndarray, kps: np.ndarray) -> np.ndarray:
        crop = cv2.warpAffine(img, umeyama(kps, ARC), (112, 112), borderValue=0.0)
        blob = cv2.dnn.blobFromImage(crop, 1 / 127.5, (112, 112), (127.5, 127.5, 127.5), swapRB=True)
        e = self.rec.run(None, {self.rec.get_inputs()[0].name: blob})[0].ravel()
        return e / max(np.linalg.norm(e), 1e-9)

    def identity(self, images: list[np.ndarray]) -> np.ndarray:
        """Mean identity of the biggest face in each reference photo."""
        embs = []
        for im in images:
            faces = self.detect(im, 0.4)
            if faces:
                f = max(faces, key=lambda f: (f["bbox"][2] - f["bbox"][0]) * (f["bbox"][3] - f["bbox"][1]))
                embs.append(self.embed(im, f["kps"]))
        if not embs:
            raise RuntimeError("לא נמצאו פנים בתמונת הדמות החדשה. העלו תמונה ברורה, מקרוב, עם פנים גלויות.")
        e = np.mean(embs, 0)
        return e / np.linalg.norm(e)

    # ---- swap one face -----------------------------------------------
    def _swap128(self, crop: np.ndarray, latent: np.ndarray) -> np.ndarray:
        blob = cv2.dnn.blobFromImage(crop, 1 / 255.0, (128, 128), (0, 0, 0), swapRB=True)
        out = self.swp.run(None, {"target": blob, "source": latent})[0][0]
        return cv2.cvtColor((out.transpose(1, 2, 0).clip(0, 1) * 255).astype(np.uint8), cv2.COLOR_RGB2BGR)

    def swap_face(self, frame: np.ndarray, kps: np.ndarray, ident: np.ndarray,
                  enhance: float = 0.0, occlusion: bool = True, boost: int = 1) -> None:
        """Replace the face at `kps` in `frame`, in place. boost 2 or 4 runs
        the 128px swapper on boost^2 interleaved sub-images of a bigger crop
        (each one is the whole face, shifted by a sub-pixel) and weaves the
        results back together: a 256 / 512 px face instead of 128."""
        boost = boost if boost in (1, 2, 4) else 1
        size = 128 * boost
        M = umeyama(kps, ARC128 * boost)
        crop = cv2.warpAffine(frame, M, (size, size), flags=cv2.INTER_AREA if boost == 1 else cv2.INTER_CUBIC,
                              borderMode=cv2.BORDER_REPLICATE)
        latent = ident.reshape(1, -1) @ self.emap
        latent = (latent / np.linalg.norm(latent)).astype(np.float32)
        if boost == 1:
            fake = self._swap128(crop, latent)
        else:
            tiles = crop.reshape(128, boost, 128, boost, 3).transpose(1, 3, 0, 2, 4).reshape(boost * boost, 128, 128, 3)
            outs = np.stack([self._swap128(np.ascontiguousarray(t), latent) for t in tiles])
            fake = outs.reshape(boost, boost, 128, 128, 3).transpose(2, 0, 3, 1, 4).reshape(size, size, 3)
        mask = self.mask128 if boost == 1 else cv2.resize(self.mask128, (size, size))
        base_mask = mask
        if occlusion and self.occ is not None:
            x = cv2.resize(crop, (256, 256)).astype(np.float32)[None] / 255.0
            o = self.occ.run(None, {self.occ.get_inputs()[0].name: x})[0][0, :, :, 0].clip(0, 1)
            o = cv2.resize(o, (size, size))
            o = ((cv2.GaussianBlur(o, (0, 0), 2.5 * boost).clip(0.5, 1) - 0.5) * 2)
            mask = np.minimum(mask, o)
        self._paste(frame, fake, mask, M, size)
        if enhance > 0 and self.enh is not None:
            M5 = umeyama(kps, FFHQ512)
            c5 = cv2.warpAffine(frame, M5, (512, 512), borderMode=cv2.BORDER_REPLICATE)
            b = cv2.dnn.blobFromImage(c5, 1 / 127.5, (512, 512), (127.5, 127.5, 127.5), swapRB=True)
            r = self.enh.run(None, {self.enh.get_inputs()[0].name: b})[0][0]
            r = cv2.cvtColor(((r.transpose(1, 2, 0).clip(-1, 1) + 1) * 127.5).astype(np.uint8), cv2.COLOR_RGB2BGR)
            m5 = self.mask512 * float(min(1.0, enhance))
            if mask is not base_mask:           # keep hands/hair that cover the face
                m5 = np.minimum(m5, cv2.warpAffine(
                    mask, _compose(M5, cv2.invertAffineTransform(M)), (512, 512)) + (1 - base_mask.max()))
            self._paste(frame, r, m5, M5, 512)

    @staticmethod
    def _paste(frame: np.ndarray, patch: np.ndarray, mask: np.ndarray, M: np.ndarray, size: int) -> None:
        h, w = frame.shape[:2]
        IM = cv2.invertAffineTransform(M)
        corners = np.array([[0, 0, 1], [size, 0, 1], [size, size, 1], [0, size, 1]], np.float32) @ IM.T
        x1, y1 = np.floor(corners.min(0)).astype(int) - 2
        x2, y2 = np.ceil(corners.max(0)).astype(int) + 2
        x1, y1, x2, y2 = max(0, x1), max(0, y1), min(w, x2), min(h, y2)
        if x2 <= x1 or y2 <= y1:
            return
        IMr = IM.copy()
        IMr[:, 2] -= (x1, y1)
        dsize = (int(x2 - x1), int(y2 - y1))
        up = cv2.INTER_CUBIC if abs(IM[0, 0]) + abs(IM[0, 1]) > 1.0 else cv2.INTER_AREA
        p = cv2.warpAffine(patch, IMr, dsize, flags=up, borderMode=cv2.BORDER_REPLICATE)
        m = cv2.warpAffine(mask, IMr, dsize, flags=cv2.INTER_LINEAR, borderValue=0.0)[..., None]
        roi = frame[y1:y2, x1:x2]
        roi[:] = (p.astype(np.float32) * m + roi.astype(np.float32) * (1 - m)).astype(np.uint8)


class FaceLock:
    """Puts the same face (from the character's photo) on the generated
    character in every frame, so it does not drift between segments.
    `point` (optional): where the character's face is, to pick it among others."""

    def __init__(self, models_dir: str, photos: list[str]):
        self.eng = engine(models_dir)
        imgs = [im for im in (cv2.imdecode(np.fromfile(p, np.uint8), cv2.IMREAD_COLOR) for p in photos) if im is not None]
        self.ident = self.eng.identity(imgs)
        self.prev = None            # last face: (bbox, kps), for smoothing and for picking the same one
        self.locked = 0

    def apply(self, frame: np.ndarray, point=None) -> np.ndarray:
        faces = self.eng.detect(frame, 0.45)
        faces = [f for f in faces if f["bbox"][2] - f["bbox"][0] >= 24]
        f = None
        if faces and point is not None:
            px, py = point
            inside = [g for g in faces if g["bbox"][0] - 20 <= px <= g["bbox"][2] + 20 and g["bbox"][1] - 20 <= py <= g["bbox"][3] + 20]
            f = min(inside or faces, key=lambda g: (g["bbox"][0] + g["bbox"][2] - 2 * px) ** 2 + (g["bbox"][1] + g["bbox"][3] - 2 * py) ** 2)
            if not inside and self.prev is not None and _iou(self.prev[0], f["bbox"]) < 0.3:
                f = None
        elif faces and self.prev is not None:
            f = max(faces, key=lambda g: _iou(self.prev[0], g["bbox"]))
            if _iou(self.prev[0], f["bbox"]) < 0.3:
                f = None
        if f is None and faces and point is None:
            f = max(faces, key=lambda g: (g["bbox"][2] - g["bbox"][0]) * (g["bbox"][3] - g["bbox"][1]))
        if f is None:
            self.prev = None
            return frame
        kps = f["kps"]
        if self.prev is not None and _iou(self.prev[0], f["bbox"]) > 0.3:
            size = max(f["bbox"][2] - f["bbox"][0], 1.0)
            a = float(np.clip(float(np.abs(kps - self.prev[1]).mean()) / size / 0.02, 0.35, 1.0))
            kps = a * kps + (1 - a) * self.prev[1]
        self.prev = (f["bbox"], kps)
        frame = frame.copy()
        self.eng.swap_face(frame, kps, self.ident, occlusion=True, boost=auto_boost(kps))
        self.locked += 1
        return frame


def auto_boost(kps: np.ndarray) -> int:
    """Swap resolution worth spending on a face of this size in the frame:
    the eye-to-mouth span is ~40% of the 128px swap crop."""
    span = float(np.linalg.norm(kps[[0, 1]].mean(0) - kps[[3, 4]].mean(0)))
    face = span / 0.32
    return 1 if face < 170 else 2 if face < 360 else 4


def _compose(A: np.ndarray, B: np.ndarray) -> np.ndarray:
    """2x3 affine A after 2x3 affine B."""
    A3, B3 = np.vstack([A, [0, 0, 1]]), np.vstack([B, [0, 0, 1]])
    return (A3 @ B3)[:2].astype(np.float32)


_engine: FaceEngine | None = None
_finder: FaceEngine | None = None


def engine(models_dir: str) -> FaceEngine:
    global _engine
    with FaceEngine._lock:
        if _engine is None:
            _engine = FaceEngine(models_dir)
        return _engine


def finder(models_dir: str) -> FaceEngine:
    """Detection + identity only, on the CPU: used next to ComfyUI, which
    needs the whole graphics card for itself."""
    global _finder
    with FaceEngine._lock:
        if _finder is None:
            _finder = FaceEngine(models_dir, ["CPUExecutionProvider"], swapper=False)
        return _finder


def face_points(models_dir: str, frames, embedding, thr: float = 0.30, recheck: int = 8) -> list:
    """Where the chosen person's face is in each frame: [[x, y] | None, ...].
    A frame where they are not seen (turned away, out of shot) gets None.
    Identity is checked every `recheck` frames; in between, the face that
    continues the last confirmed one (same place, same size) is taken as is."""
    eng = finder(models_dir)
    temb = np.asarray(embedding, np.float32)
    out, last, checked = [], None, -999
    for i, fr in enumerate(frames):
        faces = [f for f in eng.detect(fr, 0.45) if min(f["bbox"][2] - f["bbox"][0], f["bbox"][3] - f["bbox"][1]) >= 12]
        pick = None
        if last is not None and i - checked < recheck:
            near = max(faces, key=lambda f: _iou(f["bbox"], last), default=None)
            if near is not None and _iou(near["bbox"], last) > 0.4:
                pick = near
        if pick is None:
            best = thr
            for f in faces:
                sim = float(eng.embed(fr, f["kps"]) @ temb)
                if last is not None and _iou(f["bbox"], last) > 0.2:
                    sim += 0.05      # the same place as a moment ago: a small vote for continuity
                if sim > best:
                    best, pick = sim, f
            if pick is not None:
                checked = i
        if pick is None:
            out.append(None)
            if i - checked >= recheck:
                last = None
            continue
        x1, y1, x2, y2 = (float(v) for v in pick["bbox"])
        out.append([round((x1 + x2) / 2, 1), round((y1 + y2) / 2, 1)])
        last = pick["bbox"]
    return out


# ---- who is in the video -------------------------------------------------
def find_people(models_dir: str, video: str, out_dir: str, samples: int = 0) -> list[dict]:
    """Sample frames, group faces by identity, save one thumbnail per person.
    -> [{id, thumb, count, embedding}] biggest/most frequent first."""
    eng = engine(models_dir)
    info = ff.probe(video)
    w, h = ff.fit(info["width"], info["height"], 1280)
    dur = max(info["duration"], 0.1)
    samples = samples or int(min(40, max(12, dur * 2)))
    people: list[dict] = []
    for i in range(samples):
        t = dur * (i + 0.5) / samples
        fr = next(ff.read_frames(video, w, h, start=t, duration=0.5), None)
        if fr is None:
            continue
        for f in eng.detect(fr):
            x1, y1, x2, y2 = f["bbox"]
            if min(x2 - x1, y2 - y1) < 28:
                continue
            e = eng.embed(fr, f["kps"])
            area = float((x2 - x1) * (y2 - y1))
            hit = next((p for p in people if float(p["emb"] @ e) > 0.38), None)
            if hit is None:
                hit = {"emb": e, "sum": e.copy(), "count": 0, "best": 0.0, "img": None}
                people.append(hit)
            else:
                hit["sum"] += e
                hit["emb"] = hit["sum"] / np.linalg.norm(hit["sum"])
            hit["count"] += 1
            if area > hit["best"]:
                pad = 0.45 * max(x2 - x1, y2 - y1)
                cx, cy = (x1 + x2) / 2, (y1 + y2) / 2
                s = max(x2 - x1, y2 - y1) / 2 + pad
                a, b, c, d = int(max(0, cx - s)), int(max(0, cy - s)), int(min(w, cx + s)), int(min(h, cy + s))
                hit["best"], hit["img"] = area, fr[b:d, a:c].copy()
    merged: list[dict] = []          # one person seen from two angles can start two groups
    for p in sorted(people, key=lambda p: p["count"], reverse=True):
        hit = next((q for q in merged if float(q["emb"] @ p["emb"]) > 0.42), None)
        if hit is None:
            merged.append(p)
            continue
        hit["sum"] += p["sum"]
        hit["emb"] = hit["sum"] / np.linalg.norm(hit["sum"])
        hit["count"] += p["count"]
        if p["best"] > hit["best"]:
            hit["best"], hit["img"] = p["best"], p["img"]
    people = merged
    people.sort(key=lambda p: (p["count"], p["best"]), reverse=True)
    res = []
    for i, p in enumerate(people[:8]):
        name = f"person{i}.jpg"
        ff.imwrite(os.path.join(out_dir, name), cv2.resize(p["img"], (160, 160), interpolation=cv2.INTER_AREA))
        res.append({"id": i, "thumb": name, "count": p["count"], "embedding": [float(v) for v in p["emb"]]})
    return res


# ---- the whole video -----------------------------------------------------
def swap_video(models_dir: str, video: str, refs: list[str], out: str, *, target="largest",
               target_embedding=None, cast=None, enhance: float = 0.0, occlusion: bool = True, boost: int = 0,
               max_side: int = 1920, progress=None, cancel=None) -> dict:
    """target: 'largest' | 'all' | 'person' (with target_embedding) | 'cast'.
    cast: [(embedding of a person in the video, [photos of who replaces them]), ...]:
    several people swapped in one pass, each with their own new character.
    boost: 1/2/4 = 128/256/512 px swap; 0 = pick per face by its size."""
    eng = engine(models_dir)

    def ident_of(paths):
        imgs = [im for im in (cv2.imdecode(np.fromfile(p, np.uint8), cv2.IMREAD_COLOR) for p in paths) if im is not None]
        return eng.identity(imgs)
    if target == "person" and target_embedding is not None:
        cast = [(target_embedding, refs)]
    if cast:
        target = "cast"
        temb = np.stack([np.asarray(e, np.float32) for e, _ in cast])       # (people, 512)
        idents = [ident_of(r) for _, r in cast]
    else:
        idents = [ident_of(refs)]
    info = ff.probe(video)
    if not info["has_video"]:
        raise RuntimeError("הקובץ שהועלה אינו סרטון קריא")
    w, h = ff.fit(info["width"], info["height"], max_side)
    fps = info["fps"]
    total = max(1, int(info["duration"] * fps))
    tmp = out + ".video.mp4"
    wr = ff.Writer(tmp, w, h, fps)
    tracks: list[dict] = []
    others: list[dict] = []         # faces already checked and found to be nobody we replace
    prev_gray = None
    n = swapped = 0
    try:
        for frame in ff.read_frames(video, w, h):
            if cancel is not None and cancel.is_set():
                raise ff.Cancelled()
            frame = frame.copy()
            faces = eng.detect(frame)
            if target == "largest" and faces:
                faces = [max(faces, key=lambda f: (f["bbox"][2] - f["bbox"][0]) * (f["bbox"][3] - f["bbox"][1]))]
            elif target == "cast":
                taken, still = {}, []
                for f in faces:     # a face that continues a confirmed track needs no new check
                    t = max(tracks, key=lambda t: _iou(t["bbox"], f["bbox"]), default=None)
                    x = max(others, key=lambda t: _iou(t["bbox"], f["bbox"]), default=None)
                    if t is not None and _iou(t["bbox"], f["bbox"]) > 0.5 and n - t.get("checked", -99) < 12:
                        f["checked"], f["who"], f["sim"] = t.get("checked", n), t["who"], t.get("sim", 1.0)
                    elif x is not None and _iou(x["bbox"], f["bbox"]) > 0.5 and n - x["checked"] < 12:
                        still.append({"bbox": f["bbox"], "checked": x["checked"]})
                        continue
                    else:
                        sims = temb @ eng.embed(frame, f["kps"])
                        j = int(np.argmax(sims))
                        if float(sims[j]) <= 0.30:
                            still.append({"bbox": f["bbox"], "checked": n})
                            continue
                        f["checked"], f["who"], f["sim"] = n, j, float(sims[j])
                    o = taken.get(f["who"])         # one face per person in a frame: the surer one
                    if o is None or f["sim"] > o["sim"]:
                        taken[f["who"]] = f
                faces, others = list(taken.values()), still
            gray = cv2.cvtColor(cv2.resize(frame, (w // 4, h // 4)), cv2.COLOR_BGR2GRAY)
            new_tracks = []
            for f in faces:
                t = max(tracks, key=lambda t: _iou(t["bbox"], f["bbox"]), default=None)
                if t is not None and _iou(t["bbox"], f["bbox"]) > 0.3:
                    tracks = [x for x in tracks if x is not t]      # by identity: == on numpy dicts throws
                    size = max(f["bbox"][2] - f["bbox"][0], 1.0)
                    move = float(np.abs(f["kps"] - t["kps"]).mean()) / size
                    a = float(np.clip(move / 0.02, 0.35, 1.0))     # still face: smooth; fast move: follow
                    f["kps"] = a * f["kps"] + (1 - a) * t["kps"]
                f["miss"] = 0
                f.setdefault("who", 0)
                new_tracks.append(f)
            for t in tracks:        # a face the detector lost for a frame or two: hold it
                if t["miss"] < 2 and prev_gray is not None and target != "cast":
                    x1, y1, x2, y2 = (np.clip(t["bbox"], 0, None) / 4).astype(int)
                    a, b = gray[y1:y2, x1:x2], prev_gray[y1:y2, x1:x2]
                    if a.size and float(cv2.absdiff(a, b).mean()) < 10:
                        t["miss"] += 1
                        new_tracks.append(t)
            tracks, prev_gray = new_tracks, gray
            for f in tracks:
                b = boost or auto_boost(f["kps"])
                eng.swap_face(frame, f["kps"], idents[f["who"]], enhance=enhance, occlusion=occlusion, boost=b)
                swapped += 1
            wr.write(frame)
            n += 1
            if progress and n % 3 == 0:
                progress(min(0.98, n / total), f"פריים {n} מתוך {total}")
        wr.close()
    except BaseException:
        wr.close(ok=False)
        if os.path.exists(tmp):
            os.remove(tmp)
        raise
    if n == 0:
        raise RuntimeError("לא נקראו פריימים מהסרטון")
    ff.mux_audio(tmp, video, out)
    return {"frames": n, "faces_swapped": swapped, "width": w, "height": h, "fps": fps,
            "providers": eng.providers}
