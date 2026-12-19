"""Download the face models once (about 1.1 GB), checking every file."""
import hashlib
import os
import sys
import urllib.request

from .faceswap import MODEL_URL, MODELS

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEST = os.environ.get("STUDIO_MODELS") or os.path.join(ROOT, "models")


def sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def fetch(name: str, digest: str) -> None:
    path = os.path.join(DEST, name)
    if os.path.exists(path) and sha256(path) == digest:
        print(f"  {name}: already here")
        return
    tmp = path + ".part"
    with urllib.request.urlopen(MODEL_URL + name, timeout=60) as r, open(tmp, "wb") as f:
        total = int(r.headers.get("Content-Length") or 0)
        done, step, tty = 0, -1, sys.stdout.isatty()
        while True:
            buf = r.read(1 << 20)
            if not buf:
                break
            f.write(buf)
            done += len(buf)
            if total and tty:
                sys.stdout.write(f"\r  {name}: {done * 100 // total:3d}%  ({done >> 20} / {total >> 20} MB)")
                sys.stdout.flush()
            elif total and done * 10 // total != step:      # a log (the installer): one line per 10%
                step = done * 10 // total
                print(f"  {name}: {step * 10}%  ({done >> 20} / {total >> 20} MB)", flush=True)
    if tty:
        print()
    if sha256(tmp) != digest:
        os.remove(tmp)
        raise SystemExit(f"  {name}: download is corrupt, run install again")
    os.replace(tmp, path)


def main() -> None:
    os.makedirs(DEST, exist_ok=True)
    print(f"Downloading face models to {DEST}")
    for name, (digest, _) in MODELS.items():
        fetch(name, digest)
    print("Models ready.")


if __name__ == "__main__":
    main()
