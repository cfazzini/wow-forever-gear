"""Sims on another computer: the shared site's queue, and the worker that serves it.

The site (hosted mode) can't reach your desktop, so the desktop reaches the site: the
worker (python -m gearfinder worker) asks the site for sims over HTTPS with its worker
key, runs them with its own copy of wowsimcli, and sends the results back. A sim is a
small JSON setup in and wowsimcli's JSON out, the same run_job() the site would run.

While a worker is connected (it asks at least every ~25 s), every sim batch goes to it.
When none is, or the one doing a batch stops answering, the site runs what's left
itself, so the page never waits on a computer that's switched off.
"""
from __future__ import annotations

import json
import logging
import os
import platform
import threading
import time
import urllib.error
import urllib.request
import uuid
from collections import deque

from . import wowsims as W

log = logging.getLogger("gearfinder")

ALIVE = 40          # a worker that hasn't asked for work in this many seconds is gone
TAKEN_TIMEOUT = 180  # a sim a worker took but hasn't answered in this long goes back
POLL_WAIT = 25      # how long a worker's request for work waits (under Cloudflare's 100 s)
MAX_TAKE = 64


class SimHub:
    """The site's side: run_batch() for wowsims.RUNNER, take()/finish() for workers."""

    def __init__(self):
        self._cv = threading.Condition()
        self._queue: deque[str] = deque()
        self._jobs: dict[str, dict] = {}
        self.workers: dict[str, dict] = {}     # worker id -> {name, seen, version, ...}

    # -- workers -------------------------------------------------------------------
    def _alive(self, version: str | None) -> list[dict]:
        now = time.time()
        return [w for w in self.workers.values()
                if now - w["seen"] < ALIVE and (version is None or w.get("version") == version)]

    def status(self, version: str | None = None) -> list[dict]:
        now = time.time()
        return [{"id": k, "name": w["name"], "connected": now - w["seen"] < ALIVE,
                 "version": w.get("version"), "matches": w.get("version") == version,
                 "slots": w.get("slots"), "host": w.get("host"), "sims": w.get("sims", 0),
                 "seen": int(w["seen"])}
                for k, w in self.workers.items()]

    def _seen(self, worker: dict, info: dict) -> dict:
        w = self.workers.get(worker["id"])
        if w is None or time.time() - w["seen"] >= ALIVE:
            log.info("sim worker %s connected (%s, WoWSims %s, %s at once)", worker["name"],
                     str(info.get("host") or "?")[:60], info.get("version"), info.get("slots"))
        w = self.workers.setdefault(worker["id"], {"sims": 0})
        w.update(name=worker["name"], seen=time.time(),
                 version=str(info.get("version") or "")[:40] or None,
                 slots=max(1, min(int(info.get("slots") or 1), 32)),
                 host=str(info.get("host") or "")[:60] or None)
        return w

    def take(self, worker: dict, info: dict, version: str | None, wait: float = POLL_WAIT) -> dict:
        """A worker asking for work: up to a few sims per free slot, waiting up to
        `wait` seconds for some to come in. A worker with another WoWSims version
        gets none, only the version to fetch."""
        with self._cv:
            w = self._seen(worker, info)
            if version is None:               # the site has no WoWSims yet
                self._cv.wait(wait)
                return {"version": None, "jobs": []}
            if w["version"] != version:       # the worker fetches this version, then asks again
                return {"version": version, "jobs": []}
            want = min(MAX_TAKE, w["slots"] * 4)
            deadline = time.time() + wait
            while not self._queue:
                left = deadline - time.time()
                if left <= 0:
                    break
                self._cv.wait(min(left, 5))
                w["seen"] = time.time()
            jobs = []
            while self._queue and len(jobs) < want:
                jid = self._queue.popleft()
                j = self._jobs.get(jid)
                if j is None or j["state"] != "queued":
                    continue
                j.update(state="taken", by=worker["id"], at=time.time())
                jobs.append({"id": jid, "setup": j["setup"]})
            return {"version": version, "jobs": jobs}

    def finish(self, worker: dict, results: list) -> int:
        """A worker's answers: [{"id", "result", "stderr"} or {"id", "error"}]."""
        n = 0
        with self._cv:
            w = self.workers.get(worker["id"])
            if w is not None:
                w["seen"] = time.time()
            for r in results if isinstance(results, list) else []:
                j = self._jobs.get(str(r.get("id"))) if isinstance(r, dict) else None
                if j is None or j["state"] == "done" or j.get("by") != worker["id"]:
                    continue
                j["out"] = ({"error": str(r["error"])[:500]} if r.get("error")
                            else {"result": r.get("result") or {}, "stderr": str(r.get("stderr") or "")[:5000]})
                j["state"] = "done"
                n += 1
            if w is not None:
                w["sims"] = w.get("sims", 0) + n
            self._cv.notify_all()
        return n

    # -- the site's side -------------------------------------------------------------
    def run_batch(self, sd: W.SimData, setups: list[dict], progress=None) -> list[dict]:
        if not setups:
            return []
        if not self._alive(sd.version):
            return W.run_local(sd.exe, setups, progress)
        t0 = time.monotonic()
        ids = []
        with self._cv:
            for st in setups:
                jid = uuid.uuid4().hex
                self._jobs[jid] = {"setup": st, "state": "queued"}
                self._queue.append(jid)
                ids.append(jid)
            self._cv.notify_all()
        try:
            local_left = self._wait(sd, ids, progress)
            if local_left:
                log.warning("sim worker stopped answering: running %d of %d sims here",
                            len(local_left), len(ids))
                outs = W.run_local(sd.exe, [self._jobs[j]["setup"] for j in local_left])
                for j, o in zip(local_left, outs):
                    self._jobs[j]["out"] = o
            log.info("  %d sims on the sim worker in %.1fs", len(ids) - len(local_left),
                     time.monotonic() - t0)
            return [self._jobs[j]["out"] for j in ids]
        finally:
            with self._cv:
                for j in ids:
                    self._jobs.pop(j, None)

    def _wait(self, sd: W.SimData, ids: list[str], progress) -> list[str]:
        """Wait for the workers; the sims they won't do (none left alive) come back
        to be run here."""
        last = -1
        with self._cv:
            while True:
                jobs = [self._jobs[j] for j in ids]
                done = sum(j["state"] == "done" for j in jobs)
                if done != last and progress:
                    progress(done, len(ids))
                last = done
                if done == len(ids):
                    return []
                now = time.time()
                for jid, j in zip(ids, jobs):         # taken by a worker that went quiet
                    if j["state"] == "taken" and now - j["at"] > TAKEN_TIMEOUT:
                        j["state"] = "queued"
                        self._queue.append(jid)
                if not self._alive(sd.version):
                    left = [jid for jid, j in zip(ids, jobs) if j["state"] != "done"]
                    for jid in left:
                        self._jobs[jid]["state"] = "local"
                    return left
                self._cv.wait(1)


# -- the worker: runs on the fast computer ---------------------------------------------
class Worker:
    def __init__(self, server: str, key: str, folder, slots: int | None = None):
        self.server = server.rstrip("/")
        self.key = key
        self.folder = folder
        self.slots = slots or W.parallel_sims()
        self.sd: W.SimData | None = None

    def _post(self, path: str, body: dict, timeout: float) -> dict:
        req = urllib.request.Request(
            self.server + path, data=json.dumps(body).encode(), method="POST",
            headers={"Content-Type": "application/json", "Authorization": f"Bearer {self.key}",
                     "User-Agent": "gearfinder-sim-worker"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read() or b"{}")

    def _version(self) -> str | None:
        if self.sd is None and W.SimData.available(self.folder):
            self.sd = W.SimData(self.folder)
        return self.sd.version if self.sd else None

    def _match(self, version: str) -> None:
        print(f"The site uses WoWSims {version}: downloading it ...", flush=True)
        W.update(self.folder, log=lambda m: print("  " + m, flush=True), tag=version)
        self.sd = None

    def run(self, stop: threading.Event | None = None) -> None:
        from concurrent.futures import ThreadPoolExecutor
        stop = stop or threading.Event()
        info = {"slots": self.slots, "host": f"{platform.node()} ({os.cpu_count()} cores)"}
        print(f"Sim worker for {self.server}: up to {self.slots} sims at once. "
              "Ctrl+C to stop.", flush=True)
        backoff, said_ok, total = 2, False, 0
        with ThreadPoolExecutor(self.slots) as pool:
            while not stop.is_set():
                try:
                    got = self._post("/api/worker/next", {**info, "version": self._version()},
                                     timeout=POLL_WAIT + 20)
                    backoff = 2
                    if not said_ok:
                        print("Connected. Waiting for sims ...", flush=True)
                        said_ok = True
                    want = got.get("version")
                    if want and want != self._version():
                        try:
                            self._match(want)
                        except Exception as e:  # noqa: BLE001 - keep the worker running
                            print(f"Couldn't download WoWSims {want}: {e}", flush=True)
                            stop.wait(60)
                        continue
                    jobs = got.get("jobs") or []
                    if not jobs:
                        continue
                    t0 = time.monotonic()
                    outs = list(pool.map(lambda j: W.run_job(self.sd.exe, j["setup"]), jobs))
                    self._post("/api/worker/done",
                               {"results": [{"id": j["id"], **o} for j, o in zip(jobs, outs)]},
                               timeout=60)
                    total += len(jobs)
                    print(f"  {len(jobs)} sims in {time.monotonic() - t0:.1f}s "
                          f"({total} so far)", flush=True)
                except urllib.error.HTTPError as e:
                    if e.code in (401, 403):
                        raise SystemExit("The site doesn't accept this worker key (revoked, or "
                                         "the wrong site). Make a new one in the Admin panel.")
                    print(f"The site answered {e.code}; trying again in {backoff}s", flush=True)
                    said_ok = False
                    stop.wait(backoff)
                    backoff = min(backoff * 2, 60)
                except (urllib.error.URLError, OSError, ValueError) as e:
                    print(f"Can't reach the site ({getattr(e, 'reason', e)}); trying again "
                          f"in {backoff}s", flush=True)
                    said_ok = False
                    stop.wait(backoff)
                    backoff = min(backoff * 2, 60)
