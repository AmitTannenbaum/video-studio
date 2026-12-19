"""One job at a time (a GPU cannot share), with progress the page can poll."""
import json
import os
import queue
import threading
import time
import traceback
import uuid

from . import ff


class Jobs:
    def __init__(self, path: str):
        self.path = path
        self.lock = threading.RLock()
        self.items: dict[str, dict] = {}
        self.cancels: dict[str, threading.Event] = {}
        self.q: queue.Queue = queue.Queue()
        try:
            with open(path, encoding="utf-8") as f:
                for j in json.load(f):
                    if j.get("status") in ("queued", "running"):    # the app was closed mid-job
                        j["status"], j["error"] = "error", "התוכנה נסגרה באמצע העיבוד"
                    self.items[j["id"]] = j
        except Exception:
            pass
        threading.Thread(target=self._work, daemon=True).start()

    def _save(self):
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(list(self.items.values()), f, ensure_ascii=False)
        os.replace(tmp, self.path)

    def add(self, kind: str, title: str, fn, output: str) -> dict:
        """fn(progress(p, msg), cancel_event) -> result dict; writes `output`."""
        j = {"id": uuid.uuid4().hex[:12], "kind": kind, "title": title, "status": "queued",
             "progress": 0.0, "message": "ממתין בתור", "created": time.time(), "output": output,
             "error": "", "result": {}}
        with self.lock:
            self.items[j["id"]] = j
            self.cancels[j["id"]] = threading.Event()
            self._save()
        self.q.put((j["id"], fn))
        return j

    def _work(self):
        while True:
            jid, fn = self.q.get()
            with self.lock:
                j, ev = self.items.get(jid), self.cancels.get(jid)
                if not j or j["status"] != "queued":
                    continue
                j.update(status="running", message="מתחיל", started=time.time())

            def progress(p, msg="", j=j):
                j["progress"], j["message"] = float(p), msg or j["message"]

            try:
                res = fn(progress, ev)
                with self.lock:
                    j.update(status="done", progress=1.0, message="מוכן", result=res or {},
                             seconds=round(time.time() - j["started"], 1))
            except ff.Cancelled:
                j.update(status="cancelled", message="בוטל")
            except Exception as e:
                traceback.print_exc()
                j.update(status="error", error=str(e) or e.__class__.__name__, message="נכשל")
            with self.lock:
                self.cancels.pop(jid, None)
                self._save()

    def cancel(self, jid: str) -> bool:
        with self.lock:
            j = self.items.get(jid)
            if not j or j["status"] not in ("queued", "running"):
                return False
            if j["status"] == "queued":
                j.update(status="cancelled", message="בוטל")
                self._save()
            self.cancels[jid].set() if jid in self.cancels else None
            return True

    def remove(self, jid: str) -> dict | None:
        with self.lock:
            j = self.items.get(jid)
            if not j or j["status"] in ("queued", "running"):
                return None
            del self.items[jid]
            self._save()
            return j

    def list(self) -> list[dict]:
        with self.lock:
            return sorted((dict(j) for j in self.items.values()), key=lambda j: -j["created"])
