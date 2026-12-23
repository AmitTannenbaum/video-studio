"""One-click install of ComfyUI + Wan 2.2 Animate (full character
replacement) and Wan VACE 1.3B (edit by description), next to the studio.

Pinned versions, so the built-in workflows always match the nodes:
everything goes to <studio>/comfyui. Needs an NVIDIA card (8GB+), ~45GB
of disk, and an internet connection for the downloads (once).

    python -m studio.setup_comfy [--only character|edit]
"""
import ctypes
import io
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.request
import zipfile

from . import comfy, hw, recipes

BUNDLE = comfy.BUNDLE
PINS = {  # folder -> (github repo, commit)
    "ComfyUI": ("comfyanonymous/ComfyUI", "3345662d7ab15b79fad722a618152b8d3d4dc7a7"),
    "custom_nodes/ComfyUI-VideoHelperSuite": ("Kosinkadink/ComfyUI-VideoHelperSuite", "079c7abc852394afeec2f516696b13372e23fb35"),
    "custom_nodes/ComfyUI-KJNodes": ("kijai/ComfyUI-KJNodes", "01cec8f4519e35fdbd4f3e40c8e72bcf3fe692db"),
    "custom_nodes/ComfyUI-segment-anything-2": ("kijai/ComfyUI-segment-anything-2", "0c35fff5f382803e2310103357b5e985f5437f32"),
    "custom_nodes/ComfyUI-WanAnimatePreprocess": ("kijai/ComfyUI-WanAnimatePreprocess", "0e0b6a2a555625acf4d4aefb780e27d06937132f"),
}
TORCH_INDEX = "https://download.pytorch.org/whl/cu128"
_NOWIN = getattr(subprocess, "CREATE_NO_WINDOW", 0)


class SetupError(RuntimeError):
    pass


def _say(progress, p, msg):
    print(f"[{int(p * 100):3d}%] {msg}", flush=True)
    if progress:
        progress(p, msg)


def ram_gb() -> float:
    try:
        if os.name == "nt":
            class MS(ctypes.Structure):
                _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                            ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                            ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                            ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                            ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]
            m = MS()
            m.dwLength = ctypes.sizeof(MS)
            ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m))
            return round(m.ullTotalPhys / 2 ** 30, 1)
        return round(os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") / 2 ** 30, 1)
    except Exception:
        return 0.0


def check(kinds: list[str]) -> dict:
    """What this computer has, and whether the install can go ahead."""
    gpu = hw.nvidia()
    os.makedirs(BUNDLE, exist_ok=True)
    free = round(shutil.disk_usage(BUNDLE).free / 2 ** 30, 1)
    need = 8 + (30 if "character" in kinds else 0) + (6 if "edit" in kinds else 0)
    problems, warnings = [], []
    if not gpu:
        problems.append("לא נמצא כרטיס NVIDIA. החלפת דמות מלאה דורשת כרטיס NVIDIA.")
    elif gpu["vram_gb"] < 3.5:
        problems.append(f"לכרטיס {gpu['name']} יש {gpu['vram_gb']}GB. צריך לפחות 4GB (ועדיף 8GB ומעלה).")
    elif gpu["vram_gb"] < 7.5:
        if ram_gb() and ram_gb() < 23:
            problems.append(f"עם {gpu['vram_gb']}GB בכרטיס המסך צריך לפחות 24GB זיכרון במחשב, ויש {ram_gb()}GB.")
        else:
            warnings.append(f"מצב חסכוני (ניסיוני): לכרטיס יש {gpu['vram_gb']}GB, אז המודל יוזרם אליו בחלקים מהזיכרון. "
                            "העבודה תהיה ברזולוציה נמוכה (כ-360p) ואיטית מאוד: בערך 20 עד 60 דקות לכל 5 שניות וידאו. "
                            "ייתכן שזה לא יעבוד בכלל. התחילו מקטע קצר (הגדרה 'לעבד עד' 3 שניות).")
    elif gpu["vram_gb"] < 11.5:
        warnings.append("עם 8GB בכרטיס זה יעבוד ב-480p ולאט (בערך 10-20 דקות לכל 5 שניות וידאו).")
    if free < need:
        problems.append(f"צריך כ-{need}GB פנויים בדיסק, יש {free}GB.")
    ram = ram_gb()
    if "character" in kinds and ram and ram < 31:
        warnings.append(f"במחשב {ram}GB זיכרון. מומלץ 32GB; עם פחות העיבוד יהיה איטי או ייכשל.")
    return {"gpu": gpu, "free_gb": free, "need_gb": need, "ram_gb": ram, "problems": problems, "warnings": warnings}


def _uv() -> str:
    for c in (shutil.which("uv"), os.path.expanduser("~/.local/bin/uv.exe"), os.path.expanduser("~/.local/bin/uv")):
        if c and os.path.exists(c):
            return c
    raise SetupError("לא נמצא uv. הריצו קודם את install.bat.")


def _sh(cmd: list[str], progress, p, msg, cwd=None):
    _say(progress, p, msg)
    r = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, creationflags=_NOWIN)
    if r.returncode != 0:
        raise SetupError(f"{msg} נכשל:\n{(r.stderr or r.stdout)[-1500:]}")


def _fetch_repo(folder: str, repo: str, sha: str, progress, p) -> None:
    dest = os.path.join(BUNDLE, "ComfyUI" if folder == "ComfyUI" else os.path.join("ComfyUI", folder))
    stamp = os.path.join(dest, ".studio_pin")
    if os.path.exists(stamp) and open(stamp).read().strip() == sha:
        return
    _say(progress, p, f"מוריד {repo}")
    with urllib.request.urlopen(f"https://codeload.github.com/{repo}/zip/{sha}", timeout=300) as r:
        data = r.read()
    z = zipfile.ZipFile(io.BytesIO(data))
    top = z.namelist()[0].split("/")[0]
    tmp = dest + ".new"
    shutil.rmtree(tmp, ignore_errors=True)
    os.makedirs(tmp)
    for m in z.infolist():
        rel = m.filename[len(top) + 1:]
        if not rel or rel.startswith("..") or os.path.isabs(rel):
            continue
        out = os.path.join(tmp, rel)
        if m.is_dir():
            os.makedirs(out, exist_ok=True)
        else:
            os.makedirs(os.path.dirname(out), exist_ok=True)
            with z.open(m) as src, open(out, "wb") as f:
                shutil.copyfileobj(src, f)
    if folder == "ComfyUI" and os.path.isdir(dest):
        # keep models / custom nodes / inputs / outputs across a version change
        for keep in ("models", "custom_nodes", "input", "output", "user"):
            src = os.path.join(dest, keep)
            if os.path.isdir(src):
                shutil.rmtree(os.path.join(tmp, keep), ignore_errors=True)
                shutil.move(src, os.path.join(tmp, keep))
    shutil.rmtree(dest, ignore_errors=True)
    os.replace(tmp, dest)
    with open(stamp, "w") as f:
        f.write(sha)


def _cert_error(e: BaseException) -> bool:
    import ssl
    r = getattr(e, "reason", e)
    return isinstance(r, ssl.SSLCertVerificationError) or "CERTIFICATE_VERIFY_FAILED" in str(e)


def _curl() -> str:
    """Windows' own curl.exe checks certificates with Windows itself (like the
    browser), so it gets through where Python's check fails."""
    if os.environ.get("STUDIO_TEST_CURL"):
        return os.environ["STUDIO_TEST_CURL"]
    return (shutil.which("curl.exe") or "") if os.name == "nt" else ""


def _curl_download(exe: str, url: str, part: str, progress, p0: float, p1: float, label: str) -> None:
    total = 0
    try:
        r = subprocess.run([exe, "-sIL", url], capture_output=True, text=True, timeout=60, creationflags=_NOWIN)
        for line in r.stdout.splitlines():          # after redirects the last one is the file's
            if line.lower().startswith("content-length:"):
                total = int(line.split(":", 1)[1].strip() or 0)
    except Exception:
        pass
    base = [exe, "-L", "--fail", "-sS", "--retry", "5", "--retry-delay", "5", "-C", "-", "-o", part]
    for extra in (["--ssl-revoke-best-effort"], []):   # older curl.exe does not know the flag
        p = subprocess.Popen(base + extra + [url], stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                             creationflags=_NOWIN)
        while p.poll() is None:
            time.sleep(1)
            done = os.path.getsize(part) if os.path.exists(part) else 0
            if total:
                _say(progress, p0 + (p1 - p0) * min(1.0, done / total),
                     f"מוריד {label}: {done >> 20:,} / {total >> 20:,} MB")
            else:
                _say(progress, p0, f"מוריד {label}: {done >> 20:,} MB")
        err = (p.stderr.read() or b"").decode(errors="replace").strip()
        if p.returncode == 2 and extra:
            continue
        if p.returncode != 0:
            raise SetupError(f"ההורדה של {label} נכשלה: {err or 'curl ' + str(p.returncode)}. "
                             "הריצו שוב כדי להמשיך מאותה נקודה.")
        return


def _download(url: str, path: str, progress, p0: float, p1: float, label: str) -> None:
    """Resumable download with progress between p0 and p1."""
    if os.path.exists(path):
        return
    os.makedirs(os.path.dirname(path), exist_ok=True)
    part = path + ".part"
    have = os.path.getsize(part) if os.path.exists(part) else 0
    req = urllib.request.Request(url, headers={"Range": f"bytes={have}-"} if have else {})
    for attempt in range(5):
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                if have and r.status != 206:
                    have = 0                        # server ignored Range: start over
                total = have + int(r.headers.get("Content-Length") or 0)
                with open(part, "ab" if have else "wb") as f:
                    done, last = have, 0.0
                    while True:
                        buf = r.read(4 << 20)
                        if not buf:
                            break
                        f.write(buf)
                        done += len(buf)
                        if total and time.time() - last > 1:
                            last = time.time()
                            _say(progress, p0 + (p1 - p0) * done / total,
                                 f"מוריד {label}: {done >> 20:,} / {total >> 20:,} MB")
            break
        except Exception as e:
            if _cert_error(e):                      # retrying will not help; let Windows check it
                exe = _curl()
                if not exe:
                    raise SetupError(f"ההורדה של {label} נכשלה: המחשב לא מאשר את תעודת האבטחה של שרת ההורדות "
                                     f"(בדרך כלל אנטי-וירוס או רשת ארגונית שבודקים את התעבורה). פרטים: {e}")
                _curl_download(exe, url, part, progress, p0, p1, label)
                break
            if attempt == 4:
                raise SetupError(f"ההורדה של {label} נכשלה: {e}. הריצו שוב כדי להמשיך מאותה נקודה.")
            time.sleep(5 * (attempt + 1))
            have = os.path.getsize(part) if os.path.exists(part) else 0
            req = urllib.request.Request(url, headers={"Range": f"bytes={have}-"} if have else {})
    os.replace(part, path)


def install(kinds: list[str] | None = None, progress=None, cancel=None) -> dict:
    kinds = kinds or ["character", "edit"]
    st = check(kinds)
    if st["problems"]:
        raise SetupError(" ".join(st["problems"]))
    uv = _uv()
    steps = list(PINS.items())
    for i, (folder, (repo, sha)) in enumerate(steps):
        _fetch_repo(folder, repo, sha, progress, 0.02 + 0.06 * i / len(steps))
    py = comfy.bundle_python()
    if not os.path.exists(py):
        _sh([uv, "venv", "--python", "3.12", os.path.join(BUNDLE, ".venv")], progress, 0.09, "יוצר סביבת Python ל-ComfyUI")
    _sh([uv, "pip", "install", "--python", py, "torch", "torchvision", "torchaudio", "--index-url", TORCH_INDEX],
        progress, 0.10, "מתקין PyTorch עם CUDA (כ-3GB)")
    reqs = [os.path.join(BUNDLE, "ComfyUI", "requirements.txt")]
    for folder in PINS:
        r = os.path.join(BUNDLE, "ComfyUI", folder, "requirements.txt")
        if folder != "ComfyUI" and os.path.exists(r):
            reqs.append(r)
    args = [uv, "pip", "install", "--python", py]
    for r in reqs:
        args += ["-r", r]
    _sh(args + ["huggingface_hub"], progress, 0.16, "מתקין את הספריות של ComfyUI והתוספים")
    files = [m for k in kinds for m in recipes.MODELS[k]] + recipes.MODELS["shared"]
    span = 0.78 / max(1, len(files))
    for i, (folder, name, url) in enumerate(files):
        if cancel is not None and cancel.is_set():
            raise SetupError("ההתקנה בוטלה")
        _download(url, os.path.join(BUNDLE, "ComfyUI", "models", folder, name), progress,
                  0.2 + span * i, 0.2 + span * (i + 1), name)
    comfy.sync_nodes()
    done = sorted(set(kinds) | set(comfy.installed_kinds()))
    with open(os.path.join(BUNDLE, "installed.json"), "w", encoding="utf-8") as f:
        json.dump({"kinds": done, "pins": {k: v[1] for k, v in PINS.items()}, "at": time.time()}, f)
    _say(progress, 1.0, "ההתקנה הסתיימה")
    return {"kinds": done, "warnings": st["warnings"]}


def main():
    kinds = ["character", "edit"]
    if "--only" in sys.argv:
        kinds = [sys.argv[sys.argv.index("--only") + 1]]
    st = check(kinds)
    for w in st["warnings"]:
        print("שימו לב:", w)
    if st["problems"]:
        for p in st["problems"]:
            print("לא ניתן להתקין:", p)
        sys.exit(1)
    try:
        install(kinds)
    except SetupError as e:
        print(e)
        sys.exit(1)


if __name__ == "__main__":
    main()
