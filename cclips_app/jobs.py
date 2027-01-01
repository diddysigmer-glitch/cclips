"""Job queue: exports and compressions run here, a few at a time, and can wait while you record."""
from __future__ import annotations

import json
import time
import uuid
from dataclasses import dataclass, field

from PySide6.QtCore import QObject, QTimer, Signal

from . import core


@dataclass
class QJob:
    title: str
    kind: str                      # "export" | "compress" | other
    fn: object = None              # fn(emit, cancel) -> result dict (with "size"), runs in a worker thread
    heavy: bool = True             # heavy = CPU/GPU encodes, light = quick jobs (stream copy, fixes)
    out: str = ""
    on_done: object = None
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:8])
    status: str = "queued"         # queued | running | done | failed | cancelled
    progress: float = 0.0
    message: str = ""
    created: float = field(default_factory=time.time)
    started: float = 0.0
    ended: float = 0.0
    task: object = None

    def to_dict(self):
        return dict(id=self.id, title=self.title, kind=self.kind, out=self.out, status=self.status,
                    message=self.message, created=self.created, ended=self.ended)


class JobQueue(QObject):
    changed = Signal()
    jobFinished = Signal(str)      # job id

    def __init__(self, ctx):
        super().__init__()
        self.ctx = ctx
        self.jobs: list[QJob] = []
        self.path = core.data_dir() / "jobs.json"
        self._load()
        self.timer = QTimer(self)
        self.timer.timeout.connect(self._pump)
        self.timer.start(1000)

    # ------------------------------------------------------------------ persistence
    def _load(self):
        try:
            for d in json.loads(self.path.read_text("utf-8"))[:300]:
                j = QJob(d["title"], d["kind"], out=d.get("out", ""), id=d["id"], status=d["status"],
                         message=d.get("message", ""), created=d.get("created", 0), ended=d.get("ended", 0))
                j.progress = 1.0 if j.status == "done" else 0.0
                self.jobs.append(j)
        except Exception:
            pass
        self._apply_cleanup()

    def _apply_cleanup(self):
        days = self.ctx.settings.get("cleanup_jobs", "never")
        if days != "never":
            cut = time.time() - int(days) * 86400
            self.jobs = [j for j in self.jobs if j.status in ("queued", "running") or j.ended > cut]

    def _save(self):
        finished = [j for j in self.jobs if j.status in ("done", "failed", "cancelled")]
        try:
            self.path.write_text(json.dumps([j.to_dict() for j in finished[:300]]), "utf-8")
        except OSError:
            pass

    # ------------------------------------------------------------------ API
    def submit(self, title: str, kind: str, fn, heavy: bool = True, out: str = "", on_done=None) -> QJob:
        j = QJob(title, kind, fn, heavy, out, on_done)
        self.jobs.insert(0, j)
        self.changed.emit()
        self._pump()
        return j

    def get(self, jid: str) -> QJob | None:
        return next((j for j in self.jobs if j.id == jid), None)

    def cancel(self, jid: str):
        j = self.get(jid)
        if not j:
            return
        if j.status == "queued":
            j.status, j.ended, j.message = "cancelled", time.time(), "Cancelled"
            self._save()
            self.changed.emit()
        elif j.status == "running" and j.task:
            j.task.cancel.set()

    def clear_finished(self):
        self.jobs = [j for j in self.jobs if j.status in ("queued", "running")]
        self._save()
        self.changed.emit()

    def active(self) -> list[QJob]:
        return [j for j in self.jobs if j.status in ("queued", "running")]

    def recent_done(self, n=6) -> list[QJob]:
        return [j for j in self.jobs if j.status == "done" and j.out][:n]

    # ------------------------------------------------------------------ scheduling
    def _recording(self) -> bool:
        b = self.ctx.buffer
        return bool(b and b.running and b.recording)

    def _pump(self):
        s = self.ctx.settings
        running = [j for j in self.jobs if j.status == "running"]
        nh = len([j for j in running if j.heavy])
        nl = len([j for j in running if not j.heavy])
        hold = bool(s.get("hold_jobs_while_recording", True)) and self._recording()
        changed = False
        for j in reversed(self.jobs):           # oldest first
            if j.status != "queued":
                continue
            if j.heavy:
                if nh >= int(s.get("heavy_jobs", 1)) or hold:
                    j.message = "Waiting while you record" if hold else "Waiting for a free slot"
                    continue
                nh += 1
            else:
                if nl >= int(s.get("light_jobs", 3)):
                    continue
                nl += 1
            self._start(j)
            changed = True
        if changed:
            self.changed.emit()

    def _start(self, j: QJob):
        j.status, j.started, j.message = "running", time.time(), ""

        def partial(f):
            if isinstance(f, float):
                j.progress = f
                self.changed.emit()

        j.task = self.ctx.run(j.fn, done=lambda r, j=j: self._done(j, r), failed=lambda m, j=j: self._failed(j, m),
                              partial=partial)

    def _done(self, j: QJob, res):
        j.status, j.progress, j.ended, j.task = "done", 1.0, time.time(), None
        if isinstance(res, dict) and "size" in res:
            j.message = core.fmt_size(res["size"]) + ("" if res.get("met_target", True) else "  (slightly over the target)")
        self._finish(j)
        if j.on_done:
            try:
                j.on_done(res)
            except Exception as e:  # noqa: BLE001
                self.ctx.log("Queue", f"{j.title}: {e}")
        self.ctx.clipsChanged.emit()

    def _failed(self, j: QJob, msg: str):
        j.task, j.ended = None, time.time()
        if msg == "Cancelled":
            j.status, j.message = "cancelled", "Cancelled"
        else:
            j.status, j.message = "failed", msg[-300:]
            self.ctx.log("Queue", f"{j.title}: {msg[-400:]}", path=j.out)
        self._finish(j)

    def _finish(self, j: QJob):
        self._save()
        self.changed.emit()
        self.jobFinished.emit(j.id)
        self._pump()
