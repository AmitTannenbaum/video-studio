"""What this computer can run."""
import platform
import shutil
import subprocess

_NOWIN = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_cache: dict = {}


def ort_providers() -> list[str]:
    """Fastest available onnxruntime backends, in order."""
    try:
        import onnxruntime as ort
        avail = ort.get_available_providers()
    except Exception:
        return ["CPUExecutionProvider"]
    order = ["CUDAExecutionProvider", "DmlExecutionProvider", "CoreMLExecutionProvider", "CPUExecutionProvider"]
    return [p for p in order if p in avail] or ["CPUExecutionProvider"]


def nvidia() -> dict | None:
    """{'name':..., 'vram_gb':...} of the first NVIDIA card, or None."""
    if "nvidia" in _cache:
        return _cache["nvidia"]
    res = None
    exe = shutil.which("nvidia-smi")
    if exe:
        try:
            r = subprocess.run([exe, "--query-gpu=name,memory.total", "--format=csv,noheader,nounits"],
                               capture_output=True, text=True, timeout=8, creationflags=_NOWIN)
            name, mem = [s.strip() for s in r.stdout.strip().splitlines()[0].split(",")[:2]]
            res = {"name": name, "vram_gb": round(float(mem) / 1024, 1)}
        except Exception:
            res = None
    _cache["nvidia"] = res
    return res


def summary() -> dict:
    prov = ort_providers()
    gpu = nvidia()
    accel = {"CUDAExecutionProvider": "NVIDIA CUDA", "DmlExecutionProvider": "DirectML (כרטיס המסך)",
             "CoreMLExecutionProvider": "CoreML"}.get(prov[0], "מעבד בלבד (איטי)")
    if gpu and gpu["vram_gb"] >= 15:
        wan = "מתאים למודל המלא (Wan 2.2 Animate) באיכות גבוהה"
    elif gpu and gpu["vram_gb"] >= 7.5:
        wan = "מתאים ל-Wan 2.2 Animate בגרסה דחוסה (GGUF), 480p, לאט"
    elif gpu and gpu["vram_gb"] >= 3.5:
        wan = "מצב חסכוני ניסיוני: רזולוציה נמוכה ואיטי מאוד"
    elif gpu:
        wan = "זיכרון המסך קטן מדי להחלפת דמות מלאה; החלפת פנים עובדת"
    else:
        wan = "לא נמצא כרטיס NVIDIA: החלפת דמות מלאה לא אפשרית במחשב הזה; החלפת פנים עובדת"
    return {"os": platform.system() + " " + platform.release(), "providers": prov, "accel": accel,
            "gpu": gpu, "wan_note": wan, "wan_capable": bool(gpu and gpu["vram_gb"] >= 3.5)}
