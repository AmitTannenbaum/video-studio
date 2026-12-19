"""Download the face models once (about 1.1 GB), checking every file.
Resumes where it stopped and retries, so a dropped connection costs nothing.
Used by install.bat and by the "download models" button in the studio."""
import contextlib
import hashlib
import os
import sys

from .faceswap import MODEL_URL, MODELS

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEST = os.environ.get("STUDIO_MODELS") or os.path.join(ROOT, "models")


def sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def missing() -> list[str]:
    return [n for n in MODELS if not os.path.exists(os.path.join(DEST, n))]


def download(progress=None, cancel=None) -> dict:
    """Every model that is not here yet. Raises RuntimeError (Hebrew) on failure."""
    from .setup_comfy import SetupError, _download
    os.makedirs(DEST, exist_ok=True)
    todo = missing()
    for i, name in enumerate(todo):
        if cancel is not None and cancel.is_set():
            raise RuntimeError("ההורדה בוטלה")
        digest = MODELS[name][0]
        path = os.path.join(DEST, name)
        tmp = path + ".dl"
        p0, p1 = i / len(todo), (i + 1) / len(todo)
        try:
            _download(MODEL_URL + name, tmp, progress, p0, p1, f"מודל {i + 1} מתוך {len(todo)} ({name})")
        except SetupError as e:
            raise RuntimeError(str(e)) from (e.__context__ or e)
        if sha256(tmp) != digest:
            os.remove(tmp)
            raise RuntimeError(f"הקובץ {name} הגיע פגום. נסו שוב.") from ValueError(f"{name}: checksum mismatch")
        os.replace(tmp, path)
    return {"downloaded": todo}


def main() -> None:
    """Command line (install.bat). Prints plain English only: inside Setup.exe
    the output is a pipe in the system code page, where Hebrew could crash."""
    try:
        sys.stdout.reconfigure(errors="replace")     # e.g. a Hebrew user name in the path
    except (AttributeError, ValueError):
        pass
    out = sys.stdout
    print(f"Downloading face models to {DEST}", flush=True)
    last = [-1]

    def progress(p, _msg):
        step = int(p * 20)
        if step != last[0]:
            last[0] = step
            out.write(f"  face models: {step * 5}%\n")
            out.flush()

    try:
        with open(os.devnull, "w", encoding="utf-8") as quiet, contextlib.redirect_stdout(quiet):
            download(progress)
    except RuntimeError as e:
        why = repr(e.__cause__ or e).encode("ascii", "replace").decode()
        out.write(f"\nFAILED to download the face models: {why}\nRun install.bat again to resume.\n")
        sys.exit(1)
    print("Models ready.", flush=True)


if __name__ == "__main__":
    main()
