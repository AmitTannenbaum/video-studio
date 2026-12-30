"""The two built-in ComfyUI jobs and how a video is fed to them.

character - Wan 2.2 Animate, automatic character replacement: the person in
            the video becomes the person in the photo; background, camera and
            motion stay. (pose + face detection, SAM2 mask, Wan 2.2 Animate 14B fp8)
edit      - Wan 2.1 VACE 1.3B: the video's outlines (Canny) + a description
            (+ optional reference picture) -> a re-imagined video.

Both models make 16 fps clips of a few seconds, so a longer video is cut
into segments of up to 81 frames. Each segment after the first is handed the
last frames of the previous one's result to continue (continue_motion), with
the same seed, so the character stays the same person across the cuts.
"""
import copy
import json
import os

from . import wfconvert

HERE = os.path.join(os.path.dirname(__file__), "templates")
FPS = 16
SEG = 81                     # frames per segment (Wan needs 4k+1)
OVERLAP = 1

RECIPES = {
    "character": {"template": "wan22_animate_character_replace.json", "title": "החלפת דמות מלאה (Wan 2.2 Animate)"},
    "edit": {"template": "wan_vace_v2v.json", "title": "עריכה לפי תיאור (Wan VACE)"},
}


def _ui(kind: str) -> dict:
    with open(os.path.join(HERE, RECIPES[kind]["template"]), encoding="utf-8") as f:
        ui = json.load(f)
    if kind == "edit":
        # the template ships the 14B fp16 model (~32GB VRAM); use the 1.3B
        # variant that it also carries, which fits a laptop GPU, and turn on
        # the Canny step so any raw video can be the control video
        for n in ui["nodes"]:
            if n["id"] == 106:
                n["widgets_values"][0] = "wan2.1_vace_1.3B_fp16.safetensors"
            elif n["id"] == 107:
                n["widgets_values"][:2] = ["Wan21_CausVid_bidirect2_T2V_1_3B_lora_rank32.safetensors", 0.7]
            elif n["id"] == 110:
                n["widgets_values"][0] = "umt5_xxl_fp8_e4m3fn_scaled.safetensors"
            elif n["id"] == 147:
                n["mode"] = 0
    return ui


HANDS = ", sharp well-formed hands with five distinct fingers"
PICK_NODE = "StudioPoseAndFaceDetection"
LOW_VRAM = 7.5               # below this (GB): low-memory mode, see low_vram()


def low_vram(vram_gb: float) -> bool:
    """A 4-6GB card: ComfyUI streams the model in from RAM (dynamic VRAM), so
    what has to fit is the work itself: smaller frames, the VAE in tiles and
    the pose detector on the CPU."""
    return 0 < vram_gb < LOW_VRAM


QUALITY = {"360": 640 * 368, "480": 832 * 480, "720": 1280 * 720, "fast": 832 * 480, "high": 1280 * 720}


def size_for(src_w: int, src_h: int, vram_gb: float, quality: str = "auto") -> tuple[int, int]:
    """Output size with the source's shape. auto: ~360p on 4-6GB, ~480p on
    8-12GB, ~720p from 16GB; or a fixed 360 / 480 / 720."""
    if quality in QUALITY:
        area = QUALITY[quality]
    elif vram_gb >= 15.5:
        area = 1280 * 720
    elif low_vram(vram_gb):
        area = 640 * 368
    else:
        area = 832 * 480
    r = (src_w / src_h) if src_h else 16 / 9
    h = (area / r) ** 0.5
    w = h * r
    return max(256, int(round(w / 16)) * 16), max(256, int(round(h / 16)) * 16)


def seg_len(vram_gb: float, w: int, h: int) -> int:
    """Frames per segment. On a small card a bigger picture goes in shorter
    segments, so the work the model holds at once stays about the same as
    360p in full segments."""
    if low_vram(vram_gb) and w * h > 640 * 368 * 1.1:
        return 4 * int(SEG * 640 * 368 / (w * h) / 4) + 1      # 480p -> 49 frames
    return SEG


def segments(total: int, seg: int = SEG) -> list[tuple[int, int, int]]:
    """[(start_frame, frames_to_render, frames_to_skip_at_its_start)].
    Each later segment re-renders one frame of the previous one (so motion
    carries over) and drops it when joining."""
    if total <= seg:                    # one clip, padded up to 4k+1 frames
        return [(0, 4 * ((max(total, 1) - 1 + 3) // 4) + 1, 0)]
    out, start = [], 0
    while start < total:
        if start + seg >= total:
            s = max(0, total - seg)
            out.append((s, seg, total - s))      # the tail: keep only what is new
            break
        out.append((start, seg, seg))
        start += seg - OVERLAP
    # turn "keep" into frames to SKIP at the start of each rendered segment
    res, done = [], 0
    for s, n, _ in out:
        skip = done - s if done > s else 0
        res.append((s, n, skip))
        done = s + n
    return res


DRAFT_STEPS = 4   # "quick draft": the distilled LoRA in the template was made for 4 steps; the template uses 6
CARRY = 5    # frames of the previous segment's result handed to the next one (continue_motion)


def chain(total: int, seg: int = SEG, cuts=()) -> list[tuple[int, int, bool, int]]:
    """[(start_frame, frames_to_render, carries_on, end)] for rendering a long
    video in pieces. A piece that carries on starts CARRY frames before the
    previous one ended: those frames are handed to Wan as the motion to
    continue (the previous piece's own result), so the character stays the
    same, and Wan returns only the frames after them. Where the video cuts to
    a new shot (`cuts`, frame numbers), a piece ends exactly at the cut and the
    next one starts fresh there, so any change falls on the cut, where it is
    not seen. `end`: the first frame that is not this piece's to keep."""
    def pad(n):                                     # Wan needs 4k+1 frames
        return 4 * ((max(n, 1) - 1 + 3) // 4) + 1
    cuts = sorted(c for c in set(cuts) if 0 < c < total)
    out, s, carry = [], 0, False
    while s < total:
        new = s + (CARRY if carry else 0)           # the first frame this piece adds
        cut = next((c for c in cuts if new + 8 <= c <= s + seg), None)
        if cut is not None:
            out.append((s, pad(cut - s), carry, cut))
            s, carry = cut, False
            continue
        n = min(seg, max(pad(total - s), 2 * CARRY - 1 if carry else 1))
        end = min(s + n, total)
        nxt = next((c for c in cuts if c > new), None)
        if nxt is not None and end < nxt < end + 8 and nxt - 8 >= new + 8:
            end = nxt - 8                           # end a little early, so the next piece can end on that cut
            n = pad(end - s)
        out.append((s, n, carry, end))
        if end >= total:
            break
        s, carry = end - CARRY, True
    return out


def _find(api: dict, cls: str, title: str = "") -> list[str]:
    return [k for k, v in api.items() if v["class_type"] == cls
            and (not title or title.lower() in str(v.get("_meta", {}).get("title", "")).lower())]


def _prune(api: dict, keep_outputs: list[str]) -> dict:
    need, stack = set(), list(keep_outputs)
    while stack:
        k = stack.pop()
        if k in need or k not in api:
            continue
        need.add(k)
        for v in api[k]["inputs"].values():
            if isinstance(v, list) and len(v) == 2 and isinstance(v[0], str):
                stack.append(v[0])
    return {k: v for k, v in api.items() if k in need}


def build(kind: str, object_info: dict, *, video: str, image: str = "", prompt: str = "",
          width: int = 832, height: int = 480, frames: int = SEG, low_memory: bool = False,
          target: str = "", motion: str = "", draft: bool = False) -> dict:
    """API prompt for one segment. `video`/`image` are names already uploaded
    to ComfyUI's input folder. low_memory: see low_vram(). target: the
    chosen person's face per frame, JSON for StudioPoseAndFaceDetection
    (studio/comfy_nodes) - without it the model takes the largest person."""
    api = wfconvert.convert(_ui(kind), object_info)
    if low_memory:
        for k in _find(api, "VAEDecode"):           # decode a few frames and a patch at a time
            api[k]["class_type"] = "VAEDecodeTiled"
            api[k]["inputs"].update(tile_size=256, overlap=32, temporal_size=32, temporal_overlap=4)
        for k in _find(api, "OnnxDetectionModelLoader"):
            api[k]["inputs"]["onnx_device"] = "CPUExecutionProvider"
    if kind == "character":
        main = [k for k in _find(api, "SaveVideo") if ":" not in k]
        if not main:
            raise wfconvert.ConvertError("בתבנית אין Save Video ראשי")
        api = _prune(api, main[:1])
        api[main[0]]["_meta"]["title"] = "studio_output"
        for k in _find(api, "VHS_LoadVideo"):
            api[k]["inputs"].update(video=video, force_rate=0, frame_load_cap=0, skip_first_frames=0,
                                    select_every_nth=1, custom_width=0, custom_height=0)
        for k in _find(api, "LoadImage"):
            api[k]["inputs"]["image"] = image
        for k, val in ((_find(api, "PrimitiveInt", "width"), width), (_find(api, "PrimitiveInt", "height"), height)):
            for kk in k:
                api[kk]["inputs"]["value"] = val
        for k in _find(api, "CLIPTextEncode", "positive"):
            api[k]["inputs"]["text"] = (prompt or "a person, natural movement, realistic, high quality") + HANDS
        if draft:
            for k in _find(api, "KSampler"):
                st = api[k]["inputs"].get("steps")
                if isinstance(st, int) and st > DRAFT_STEPS:
                    api[k]["inputs"]["steps"] = DRAFT_STEPS
        if motion:      # carry on from the previous segment's last frames
            src = _find(api, "VHS_LoadVideo")
            if src:
                api["studio_motion"] = {"class_type": "VHS_LoadVideo", "_meta": {"title": "studio_motion"},
                                        "inputs": {k: v for k, v in api[src[0]]["inputs"].items() if not isinstance(v, list)}}
                api["studio_motion"]["inputs"]["video"] = motion
                for k in _find(api, "WanAnimateToVideo"):
                    api[k]["inputs"].update(continue_motion=["studio_motion", 0], continue_motion_max_frames=CARRY,
                                            video_frame_offset=0)
        if target:
            for k in _find(api, "PoseAndFaceDetection"):
                api[k]["class_type"] = PICK_NODE
                api[k]["inputs"]["target"] = target
    else:
        outs = _find(api, "SaveVideo")
        if not outs:
            raise wfconvert.ConvertError("בתבנית אין Save Video")
        api = _prune(api, outs[:1])
        api[outs[0]]["_meta"]["title"] = "studio_output"
        for k in _find(api, "LoadVideo"):
            api[k]["inputs"]["file"] = video
        imgs = _find(api, "LoadImage")
        for k in _find(api, "WanVaceToVideo"):
            api[k]["inputs"].update(width=width, height=height, length=frames)
            if not image:
                api[k]["inputs"].pop("reference_image", None)
        if image:
            for k in imgs:
                api[k]["inputs"]["image"] = image
        else:
            for k in imgs:
                api.pop(k, None)
        for k in _find(api, "CreateVideo"):
            api[k]["inputs"]["fps"] = FPS
        for k in _find(api, "CLIPTextEncode", "positive"):
            api[k]["inputs"]["text"] = prompt
    return copy.deepcopy(api)


# ---- what the one-click install puts on the computer ----------------------
HF = "https://huggingface.co/"
MODELS = {   # (folder under ComfyUI/models, file, url, used by)
    "character": [
        ("diffusion_models", "Wan2_2-Animate-14B_fp8_e4m3fn_scaled_KJ.safetensors",
         HF + "Kijai/WanVideo_comfy_fp8_scaled/resolve/main/Wan22Animate/Wan2_2-Animate-14B_fp8_e4m3fn_scaled_KJ.safetensors"),
        ("loras", "WanAnimate_relight_lora_fp16.safetensors",
         HF + "Kijai/WanVideo_comfy/resolve/main/LoRAs/Wan22_relight/WanAnimate_relight_lora_fp16.safetensors"),
        ("loras", "lightx2v_I2V_14B_480p_cfg_step_distill_rank64_bf16.safetensors",
         HF + "Kijai/WanVideo_comfy/resolve/main/Lightx2v/lightx2v_I2V_14B_480p_cfg_step_distill_rank64_bf16.safetensors"),
        ("clip_vision", "clip_vision_h.safetensors",
         HF + "Comfy-Org/Wan_2.1_ComfyUI_repackaged/resolve/main/split_files/clip_vision/clip_vision_h.safetensors"),
        ("detection", "vitpose-l-wholebody.onnx",
         HF + "JunkyByte/easy_ViTPose/resolve/main/onnx/wholebody/vitpose-l-wholebody.onnx"),
        ("detection", "yolov10m.onnx",
         HF + "Wan-AI/Wan2.2-Animate-14B/resolve/main/process_checkpoint/det/yolov10m.onnx"),
        ("sam2", "sam2.1_hiera_base_plus.safetensors",
         HF + "Kijai/sam2-safetensors/resolve/main/sam2.1_hiera_base_plus.safetensors"),
    ],
    "edit": [
        ("diffusion_models", "wan2.1_vace_1.3B_fp16.safetensors",
         HF + "Comfy-Org/Wan_2.1_ComfyUI_repackaged/resolve/main/split_files/diffusion_models/wan2.1_vace_1.3B_fp16.safetensors"),
        ("loras", "Wan21_CausVid_bidirect2_T2V_1_3B_lora_rank32.safetensors",
         HF + "Kijai/WanVideo_comfy/resolve/main/Wan21_CausVid_bidirect2_T2V_1_3B_lora_rank32.safetensors"),
    ],
    "shared": [
        ("text_encoders", "umt5_xxl_fp8_e4m3fn_scaled.safetensors",
         HF + "Comfy-Org/Wan_2.1_ComfyUI_repackaged/resolve/main/split_files/text_encoders/umt5_xxl_fp8_e4m3fn_scaled.safetensors"),
        ("vae", "wan_2.1_vae.safetensors",
         HF + "Comfy-Org/Wan_2.1_ComfyUI_repackaged/resolve/main/split_files/vae/wan_2.1_vae.safetensors"),
    ],
}
