"""Video Studio's own ComfyUI node: Wan Animate's pose and face detection,
but for the person the user picked instead of whoever is biggest.

PoseAndFaceDetection (ComfyUI-WanAnimatePreprocess) asks its YOLO detector
for one person per frame and keeps the largest. The detector has a
`sorted_func(bboxes, shape) -> index` hook; this node fills it, frame by frame,
from `target`: JSON {"points": [[x, y] | null, ...]}, the picked person's face
centre in each frame (in the frames' pixels), found by the studio with its
face-identity model. A frame without a point follows the box picked in the
frame before. Everything else is the original node, unchanged.

The studio copies this folder into ComfyUI/custom_nodes before it starts
ComfyUI.
"""
import json


def iou(a, b) -> float:
    x1, y1, x2, y2 = max(a[0], b[0]), max(a[1], b[1]), min(a[2], b[2]), min(a[3], b[3])
    inter = max(0.0, x2 - x1) * max(0.0, y2 - y1)
    ua = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / ua if ua > 0 else 0.0


def choose(boxes, point, prev):
    """Index of the box that belongs to the picked person. boxes: [x1, y1,
    x2, y2, ...]. point: that person's face centre, or None. prev: the box
    picked in the frame before, or None. -> index, or -1 for "no opinion"."""
    if not len(boxes):
        return -1
    if point is not None:
        px, py = float(point[0]), float(point[1])
        best, bi = None, -1
        for i, b in enumerate(boxes):
            x1, y1, x2, y2 = (float(v) for v in b[:4])
            w, h = max(x2 - x1, 1.0), max(y2 - y1, 1.0)
            if not (x1 - 0.1 * w <= px <= x2 + 0.1 * w and y1 - 0.1 * h <= py <= y2 + 0.1 * h):
                continue
            # a face sits near the top middle of its body's box
            d = abs(px - (x1 + x2) / 2) / w + abs(py - (y1 + 0.13 * h)) / h
            if best is None or d < best:
                best, bi = d, i
        if bi >= 0:
            return bi
    if prev is not None:
        scores = [iou(prev, [float(v) for v in b[:4]]) for b in boxes]
        i = max(range(len(boxes)), key=lambda k: scores[k])
        if scores[i] > 0.1:
            return i
    return -1


class _Follow:
    """Stands in for the YOLO detector: the same calls, one frame per call,
    with sorted_func pointed at the picked person for that frame."""

    def __init__(self, det, points):
        self.det, self.points, self.frame, self.prev = det, points, 0, None

    def __getattr__(self, name):
        return getattr(self.det, name)

    def __call__(self, *args, **kwargs):
        point = self.points[self.frame] if self.frame < len(self.points) else None
        self.frame += 1
        fallback = self.det.sorted_func
        picked = {}

        def sorted_func(bboxes, shape_raw):
            i = choose(bboxes, point, self.prev)
            if i < 0:
                if fallback is not None:
                    i = fallback(bboxes, shape_raw)
                else:       # the detector's own pick: the largest box
                    i = max(range(len(bboxes)), key=lambda k: (bboxes[k][2] - bboxes[k][0]) * (bboxes[k][3] - bboxes[k][1]))
            picked["box"] = [float(v) for v in bboxes[i][:4]]
            return i

        self.det.sorted_func = sorted_func
        try:
            out = self.det(*args, **kwargs)
        finally:
            self.det.sorted_func = fallback
        if picked:
            self.prev = picked["box"]
        return out


def parse_points(target: str) -> list:
    try:
        pts = (json.loads(target or "{}") or {}).get("points") or []
    except (ValueError, AttributeError):
        return []
    pts = [p if isinstance(p, (list, tuple)) and len(p) == 2 else None for p in pts]
    # SAM2 takes its prompt box from the first frame only and tracks it from
    # there, so the first frames must already point at the chosen person:
    # until their face is first seen, use the place where it is.
    first = next((p for p in pts if p is not None), None)
    for i, p in enumerate(pts):
        if p is not None:
            break
        pts[i] = first
    return pts


def _original():
    import nodes          # ComfyUI's registry, filled once every custom node has loaded
    cls = nodes.NODE_CLASS_MAPPINGS.get("PoseAndFaceDetection")
    if cls is None:
        raise RuntimeError("ComfyUI-WanAnimatePreprocess is not installed")
    return cls


class StudioPoseAndFaceDetection:
    @classmethod
    def INPUT_TYPES(s):
        return {
            "required": {
                "model": ("POSEMODEL",),
                "images": ("IMAGE",),
                "width": ("INT", {"default": 832, "min": 64, "max": 2048, "step": 1}),
                "height": ("INT", {"default": 480, "min": 64, "max": 2048, "step": 1}),
                "target": ("STRING", {"default": "", "multiline": False}),
            },
            "optional": {
                "retarget_image": ("IMAGE", {"default": None}),
                "face_padding": ("INT", {"default": 0, "min": 0, "max": 512, "step": 1}),
            },
        }

    RETURN_TYPES = ("POSEDATA", "IMAGE", "STRING", "BBOX", "BBOX,")
    RETURN_NAMES = ("pose_data", "face_images", "key_frame_body_points", "bboxes", "face_bboxes")
    FUNCTION = "process"
    CATEGORY = "WanAnimatePreprocess"
    DESCRIPTION = "PoseAndFaceDetection that follows one chosen person (Video Studio)."

    def process(self, model, images, width, height, target="", retarget_image=None, face_padding=0):
        points = parse_points(target)
        if retarget_image is not None:      # that path calls the detector once more, first
            points = [None] + points
        m = dict(model)
        if points:
            m["yolo"] = _Follow(model["yolo"], points)
        return _original()().process(m, images, width, height, retarget_image=retarget_image,
                                     face_padding=face_padding)


NODE_CLASS_MAPPINGS = {"StudioPoseAndFaceDetection": StudioPoseAndFaceDetection}
NODE_DISPLAY_NAME_MAPPINGS = {"StudioPoseAndFaceDetection": "Pose and Face Detection (chosen person)"}
