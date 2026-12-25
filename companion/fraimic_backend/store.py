"""SQLite transport journal. Runtime writes are serialized off the event loop."""

from __future__ import annotations

import asyncio
import json
import os
import sqlite3
from collections.abc import Callable
from concurrent.futures import Future
from dataclasses import asdict
from pathlib import Path
from queue import Full, Queue, ShutDown
from threading import Thread
from typing import NamedTuple

from .model import Job


class Transfer(NamedTuple):
    """Only artwork needs an identity after its ticket has been purged."""

    served_at: float
    art_id: str | None
    art_hash: str | None


class JournalWriter:
    """Keep rollback behind the original write, even if its waiter has gone."""

    def __init__(self) -> None:
        # One running call and room for its rollback. Never accumulate panels
        # or recordings in a backlog when the volume stops responding.
        self._queue: Queue[tuple[Callable[[], None], Future[None]]] = Queue(maxsize=1)
        # asyncio.run joins the default executor on exit. A stuck filesystem
        # call must not keep the listener alive after its shutdown deadline.
        Thread(target=self._run, name="fraimic-journal", daemon=True).start()

    def _run(self) -> None:
        while True:
            try:
                operation, done = self._queue.get()
            except ShutDown:
                return
            try:
                operation()
            except Exception as err:
                done.set_exception(err)
            else:
                done.set_result(None)
            finally:
                del operation, done  # Do not retain the last recording while idle.
                self._queue.task_done()

    async def write(self, operation: Callable[[], None]) -> None:
        done: Future[None] = Future()
        # Once accepted, a queued rollback must survive waiter cancellation.
        done.set_running_or_notify_cancel()
        try:
            self._queue.put_nowait((operation, done))
        except (Full, ShutDown) as err:
            raise OSError("Journal writer unavailable") from err
        await asyncio.wrap_future(done)

    def close(self) -> None:
        self._queue.shutdown()


class Store:
    def __init__(self, path: Path) -> None:
        self.path = path

    def load(self) -> tuple[dict[str, Job], dict[str, int | None], dict[str, dict[str, object]]]:
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        with sqlite3.connect(self.path) as db:
            os.chmod(self.path, 0o600)
            db.execute("PRAGMA secure_delete=ON")
            db.execute("CREATE TABLE IF NOT EXISTS jobs (id TEXT PRIMARY KEY, meta TEXT NOT NULL, audio BLOB NOT NULL, asset BLOB NOT NULL)")
            db.execute("CREATE TABLE IF NOT EXISTS devices (id TEXT PRIMARY KEY, wake INTEGER)")
            db.execute("CREATE TABLE IF NOT EXISTS telemetry (id TEXT PRIMARY KEY, data TEXT NOT NULL)")
            db.execute("CREATE TABLE IF NOT EXISTS enrollment (id TEXT PRIMARY KEY, binding TEXT NOT NULL)")
            db.execute("CREATE TABLE IF NOT EXISTS last_transfers (device TEXT, kind TEXT, "
                       "served_at REAL NOT NULL, art_id TEXT, art_hash TEXT, PRIMARY KEY (device, kind))")
            jobs = {}
            for ident, meta, audio, asset in db.execute("SELECT id, meta, audio, asset FROM jobs"):
                jobs[ident] = Job(**json.loads(meta), audio=audio, asset=asset)
            wakes = dict(db.execute("SELECT id, wake FROM devices"))
            telemetry = {ident: json.loads(data) for ident, data in db.execute("SELECT id, data FROM telemetry")}
        return jobs, wakes, telemetry

    def last_transfers(self) -> dict[tuple[str, str], Transfer]:
        with sqlite3.connect(self.path) as db:
            return {(device, kind): Transfer(at, ident, digest) for device, kind, at, ident, digest in
                    db.execute("SELECT device, kind, served_at, art_id, art_hash FROM last_transfers")}

    def enroll(self, device: str, binding: str) -> None:
        with sqlite3.connect(self.path) as db:
            row = db.execute("SELECT binding FROM enrollment WHERE id = ?", (device,)).fetchone()
            if row is not None and row[0] != binding:
                raise ValueError("An enrolled device identity/model changed; use a new device ID")
            db.execute("INSERT OR IGNORE INTO enrollment VALUES (?, ?)", (device, binding))

    def telemetry(self, device: str, data: dict[str, object]) -> None:
        with sqlite3.connect(self.path) as db:
            db.execute("INSERT OR REPLACE INTO telemetry VALUES (?, ?)", (device, json.dumps(data)))

    def save(self, job: Job) -> None:
        meta = asdict(job)
        audio, asset = meta.pop("audio"), meta.pop("asset")
        with sqlite3.connect(self.path) as db:
            db.execute("PRAGMA secure_delete=ON")
            db.execute("INSERT OR REPLACE INTO jobs VALUES (?, ?, ?, ?)",
                       (job.id, json.dumps(meta, separators=(",", ":")), audio, asset))

    def wake(self, device: str, timestamp: int | None) -> None:
        with sqlite3.connect(self.path) as db:
            db.execute("INSERT OR REPLACE INTO devices VALUES (?, ?)", (device, timestamp))

    def delete(self, job: Job, transfer: Transfer | None) -> None:
        with sqlite3.connect(self.path) as db:
            db.execute("PRAGMA secure_delete=ON")
            # Removing the last evidence and saving its replacement must be atomic.
            if transfer is not None:
                db.execute("INSERT OR REPLACE INTO last_transfers VALUES (?, ?, ?, ?, ?)",
                           (job.device, job.kind, *transfer))
            db.execute("DELETE FROM jobs WHERE id = ?", (job.id,))
