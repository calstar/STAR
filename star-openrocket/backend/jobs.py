"""Background jobs for work longer than a request: a thread per job, state
in memory, polled by id. Generalised from the Onshape build's runner in
main.py for the landing dispersion and the historical-wind fetch.

In memory on purpose, like the build: a job is not worth anything across a
restart, and the dispersion's inputs are the spec the client still holds.

A job's thread is started with `threading.Thread`, which does NOT copy the
request's context -- so the request's compute budget (backend/deadline.py)
does not follow the job. That is the point: a 2000-sample dispersion is
minutes of legitimate work. The job's own bound is the spec's sample cap.
"""

from __future__ import annotations

import threading
import time
import traceback
import uuid
from datetime import datetime, timezone
from typing import Any, Callable

#: Kept jobs, newest last. Old finished jobs are dropped past this.
MAX_JOBS = 32

_jobs: dict[str, dict[str, Any]] = {}
_lock = threading.Lock()
#: Per-kind concurrency: a dispersion uses every core already.
_slots: dict[str, threading.Semaphore] = {}
SLOTS = {"dispersion": 1, "winds": 2}


def _slot(kind):
    with _lock:
        if kind not in _slots:
            _slots[kind] = threading.Semaphore(SLOTS.get(kind, 1))
        return _slots[kind]


def submit(kind: str, fn: Callable[[Callable], Any], meta: dict | None = None) -> str:
    """Start `fn(progress)` in a thread. `progress(phase, done, total)` updates
    the job. Returns the job id."""
    job_id = uuid.uuid4().hex
    job = {"id": job_id, "kind": kind, "status": "queued", "phase": "queued",
           "done": 0, "total": 0, "message": "Queued.", "error": None,
           "created": datetime.now(timezone.utc).isoformat(timespec="seconds"),
           "started": None, "finished": None, "meta": meta or {}, "_result": None}
    with _lock:
        _jobs[job_id] = job
        _trim()

    def progress(phase, done, total):
        with _lock:
            job.update(phase=phase, done=int(done), total=int(total),
                       message="%s: %d of %d" % (phase, done, total))

    def runner():
        sem = _slot(kind)
        with sem:
            with _lock:
                job.update(status="running", started=time.time(), message="Running.")
            try:
                res = fn(progress)
                with _lock:
                    job.update(status="done", _result=res, message="Done.")
            except Exception as exc:  # noqa: BLE001 -- reported to the client
                with _lock:
                    job.update(status="error", error="%s: %s" % (type(exc).__name__, exc),
                               message=str(exc), trace=traceback.format_exc(limit=8))
            finally:
                with _lock:
                    job["finished"] = time.time()

    threading.Thread(target=runner, daemon=True, name="job-%s-%s" % (kind, job_id[:8])).start()
    return job_id


def _trim():
    if len(_jobs) <= MAX_JOBS:
        return
    for k in [k for k, j in _jobs.items() if j["status"] in ("done", "error")]:
        if len(_jobs) <= MAX_JOBS:
            break
        del _jobs[k]


def get(job_id: str) -> dict | None:
    with _lock:
        j = _jobs.get(job_id)
        return None if j is None else dict(j)


def result(job_id: str):
    with _lock:
        j = _jobs.get(job_id)
        return None if j is None else j["_result"]


def public(job: dict) -> dict:
    """The job without its result object or trace, for the wire."""
    out = {k: v for k, v in job.items() if not k.startswith("_") and k != "trace"}
    if job.get("started") and job.get("finished"):
        out["elapsed_s"] = job["finished"] - job["started"]
    return out
