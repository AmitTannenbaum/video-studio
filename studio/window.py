"""The studio's own window: Edge (built into Windows 11) or Chrome in app
mode, so it opens like a program, with no address bar, tabs or browser
menus, and its own icon on the taskbar.

It runs with its own profile folder, so it is a separate instance from the
user's normal browser and we can tell when its last window closes: then
the studio shuts down (after any running job finishes). Falls back to the
default browser when neither Edge nor Chrome is found."""
import os
import shutil
import subprocess
import threading
import time
import webbrowser

_procs = []
_lock = threading.Lock()


def find_browser() -> str:
    """Edge first (always on Windows 10/11), then Chrome."""
    env = os.environ.get("STUDIO_WINDOW_BROWSER")
    if env:
        return env if os.path.exists(env) else ""
    if os.name == "nt":
        roots = [os.environ.get(k, "") for k in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA")]
        rels = [r"Microsoft\Edge\Application\msedge.exe", r"Google\Chrome\Application\chrome.exe"]
        for rel in rels:
            for root in roots:
                p = os.path.join(root, rel) if root else ""
                if p and os.path.exists(p):
                    return p
        return ""
    for name in ("microsoft-edge", "google-chrome", "chromium", "chromium-browser"):
        p = shutil.which(name)
        if p:
            return p
    return ""


def command(exe: str, url: str, profile: str) -> list:
    return [exe, f"--app={url}", f"--user-data-dir={profile}", "--window-size=1440,920",
            "--no-first-run", "--no-default-browser-check", "--disable-background-mode", "--disable-features=Translate,TranslateUI",
            "--lang=he"] + os.environ.get("STUDIO_WINDOW_ARGS", "").split()


def open_window(url: str, profile: str) -> bool:
    """Open the studio window. True when it is our own app window (tracked)."""
    exe = find_browser()
    if not exe:
        webbrowser.open(url)
        return False
    os.makedirs(profile, exist_ok=True)
    try:
        p = subprocess.Popen(command(exe, url, profile), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except OSError:
        webbrowser.open(url)
        return False
    with _lock:
        _procs.append(p)
    return True


def any_open() -> bool:
    with _lock:
        _procs[:] = [p for p in _procs if p.poll() is None]
        return bool(_procs)


_last_ping = [time.time()]


def ping() -> None:
    """The page says it is still open (every few seconds)."""
    _last_ping[0] = time.time()


def page_alive(timeout: float = 150.0) -> bool:
    """For a studio that did not open the window itself (it restarted after an
    update, into the window that was already open): is that page still there?
    Generous, because a minimized window's timers can slow to once a minute."""
    return time.time() - _last_ping[0] < timeout


def quit_when_closed(busy, stop, poll: float = 2.0, grace: float = 4.0, alive=None) -> threading.Thread:
    """Call stop() once every window is closed and busy() is False.
    `grace`: a new window opened right after the last one closed (a reload,
    or the shortcut clicked again) keeps the studio running.
    `alive`: how to tell the window is open; default = our window processes."""
    alive = alive or any_open

    def loop():
        closed_since = None
        while True:
            time.sleep(poll)
            if alive():
                closed_since = None
                continue
            closed_since = closed_since or time.time()
            if time.time() - closed_since >= grace and not busy():
                stop()
                return
    t = threading.Thread(target=loop, daemon=True)
    t.start()
    return t
