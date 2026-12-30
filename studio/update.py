"""Updates in one click, from the studio's public GitHub repository.

On start the studio reads the version number published there. When it is
newer, the page shows a "עדכן" button: it downloads the source zip of the
main branch, copies the program files over this folder (your results,
models, ComfyUI and Python stay as they are), then this studio exits and
the new version starts (installing new libraries first when requirements.txt
changed) and the open window reloads into it."""
import io
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import urllib.request
import zipfile

from . import __version__

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REPO = "AmitTannenbaum/video-studio"
VERSION_URL = os.environ.get("STUDIO_UPDATE_VERSION_URL") or \
    f"https://raw.githubusercontent.com/{REPO}/main/studio/__init__.py"
CHANGES_URL = os.environ.get("STUDIO_UPDATE_CHANGES_URL") or \
    f"https://raw.githubusercontent.com/{REPO}/main/CHANGES.md"
ZIP_URL = os.environ.get("STUDIO_UPDATE_ZIP_URL") or \
    f"https://codeload.github.com/{REPO}/zip/refs/heads/main"
# never overwritten: the user's things, and what install.bat / the engine set up
KEEP = {".venv", "data", "models", "comfyui", "workflows", ".git"}
UNKEY = r"Software\Microsoft\Windows\CurrentVersion\Uninstall\VideoStudio"
_NOWIN = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_state = {"checked": False, "available": "", "notes": "", "updating": False, "error": "", "message": "", "latest": ""}
_lock = threading.Lock()


class UpdateError(RuntimeError):
    pass


def parse(v: str) -> tuple:
    return tuple(int(x) for x in re.findall(r"\d+", v or "")[:3]) or (0,)


def _get(url: str, timeout: float = 20) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "VideoStudio/" + __version__, "Cache-Control": "no-cache"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def notes_for(changes: str, version: str) -> str:
    """The lines under '## <version>' in CHANGES.md."""
    out, on = [], False
    for line in changes.splitlines():
        if line.startswith("## "):
            if on:
                break
            on = line[3:].strip().split()[0] == version if line[3:].strip() else False
            continue
        if on and line.strip():
            out.append(line.strip().lstrip("-* ").strip())
    return "\n".join(out[:8])


def check() -> dict:
    """Ask GitHub for the newest version (a few seconds at most; quiet when offline)."""
    try:
        m = re.search(r'__version__\s*=\s*"([^"]+)"', _get(VERSION_URL, 8).decode("utf-8", "replace"))
        latest = m.group(1) if m else ""
    except Exception:
        latest = ""
    notes = ""
    if latest and parse(latest) > parse(__version__):
        try:
            notes = notes_for(_get(CHANGES_URL, 8).decode("utf-8", "replace"), latest)
        except Exception:
            pass
    with _lock:
        _state.update(checked=True, available=latest if latest and parse(latest) > parse(__version__) else "",
                      notes=notes, latest=latest)
        return dict(_state)


def check_soon() -> None:
    threading.Thread(target=check, daemon=True).start()


def state() -> dict:
    with _lock:
        return dict(_state, current=__version__)


def _apply(data: bytes, root: str) -> dict:
    """Copy the program files from the zip over `root`. Returns what changed."""
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile:
        raise UpdateError("קובץ העדכון הגיע פגום. נסו שוב.")
    names = zf.namelist()
    top = names[0].split("/")[0] + "/" if names else ""
    if not any(n == top + "studio/__init__.py" for n in names):
        raise UpdateError("קובץ העדכון לא נראה כמו הסטודיו")
    m = re.search(r'__version__\s*=\s*"([^"]+)"', zf.read(top + "studio/__init__.py").decode("utf-8", "replace"))
    new_version = m.group(1) if m else ""
    old_req = ""
    if os.path.exists(os.path.join(root, "requirements.txt")):
        with open(os.path.join(root, "requirements.txt"), encoding="utf-8", errors="replace") as f:
            old_req = f.read()
    tmp = tempfile.mkdtemp(prefix="studio-update-", dir=root)
    try:
        files = []
        for n in names:
            rel = n[len(top):]
            if not rel or n.endswith("/") or rel.split("/")[0] in KEEP or ".." in rel.split("/"):
                continue
            dst = os.path.join(tmp, *rel.split("/"))
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            with zf.open(n) as src, open(dst, "wb") as out:
                shutil.copyfileobj(src, out)
            files.append(rel)
        for rel in files:                           # everything unpacked fine: now replace
            dst = os.path.join(root, *rel.split("/"))
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            os.replace(os.path.join(tmp, *rel.split("/")), dst)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    with open(os.path.join(root, "requirements.txt"), encoding="utf-8", errors="replace") as f:
        req_changed = f.read() != old_req
    return {"version": new_version, "files": len(files), "requirements_changed": req_changed}


def _set_registry_version(v: str) -> None:
    if os.name != "nt" or not v:
        return
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, UNKEY, 0, winreg.KEY_SET_VALUE) as k:
            winreg.SetValueEx(k, "DisplayVersion", 0, winreg.REG_SZ, v)
    except OSError:
        pass


def _restart(root: str, reinstall: bool = False) -> None:
    """Start the new version once this one has exited (the caller exits right
    after). The open window reloads itself into it. With `reinstall`, new
    libraries are installed first, while no studio holds the files open."""
    exe = sys.executable
    if os.name == "nt":
        w = os.path.join(os.path.dirname(exe), "pythonw.exe")
        exe = w if os.path.exists(w) else exe
    env = dict(os.environ, STUDIO_RESTARTED="1")
    flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    if os.name == "nt":
        steps = "timeout /t 2 /nobreak >nul"
        if reinstall:
            steps += f' & call "{os.path.join(root, "install.bat")}" /quiet'
        steps += f' & start "" "{exe}" -m studio'
        subprocess.Popen(["cmd.exe", "/c", steps], cwd=root, env=env, creationflags=flags | _NOWIN, close_fds=True,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    else:
        subprocess.Popen(["sh", "-c", f'sleep 2; exec "{exe}" -m studio'], cwd=root, env=env, close_fds=True,
                         start_new_session=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def run(root: str = ROOT, restart: bool = True, progress=None) -> dict:
    """Download, apply, install libraries if needed, restart."""
    with _lock:
        if _state["updating"]:
            raise UpdateError("העדכון כבר רץ")
        _state.update(updating=True, error="")
    try:
        if progress:
            progress("מוריד את הגרסה החדשה")
        try:
            data = _get(ZIP_URL, 120)
        except Exception:
            raise UpdateError("לא הצלחתי להוריד את העדכון. בדקו את החיבור לאינטרנט ונסו שוב.")
        if progress:
            progress("מעתיק את הקבצים")
        res = _apply(data, root)
        _set_registry_version(res["version"])
        if restart:
            _restart(root, reinstall=res["requirements_changed"])
        return res
    except Exception as e:
        with _lock:
            _state.update(updating=False, error=str(e))
        raise
