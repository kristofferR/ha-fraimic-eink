"""An allowlisted stock protocol listener with a per-frame HA bridge."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import secrets
import sqlite3
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import replace
from functools import partial
from pathlib import Path
from urllib.parse import urlsplit

import aiohttp
from aiohttp import web

from .model import (
    ART_TTL, ASSET_TTL, JOB_TTL, MAX_AUDIO, MAX_JOBS, MAX_JSON, MAX_PANEL, MAX_PANEL_ATTEMPTS,
    MAX_STORAGE, TERMINAL, Device, Job, origin, validate_panel, validate_wav,
)
from .store import JournalWriter, Store, Transfer

VoiceProcessor = Callable[[Device, Job], Awaitable[bytes]]
# Fraimic's own API, used only when HA's voice mode hands a recording to
# Fraimic's voice art. The poll, its only firmware channel, is never forwarded.
VENDOR_URL = "https://origin.fraimic.com"
_NO_USER = object()
_LOGGER = logging.getLogger(__name__)
TRANSFER_TIMEOUT = 6  # Allow SQLite's five-second busy timeout.
VOICE_RECOVERY_DELAYS = (1, 2, 4, 8)  # Part of the existing 480-second finalize budget.
MAX_VOICE_HINTS = 64  # At most 2,111 bytes of comma-separated job IDs.


class _VoiceNotDispatched(Exception):
    """The journal is still recovering or the recording is no longer active."""


def response(body: object, status: int = 200) -> web.Response:
    encoded = json.dumps(body, separators=(",", ":"), allow_nan=False).encode()
    if len(encoded) > MAX_JSON:
        raise ValueError("Stock response exceeds its read buffer")
    return web.Response(body=encoded, status=status, content_type="application/json",
                        headers={"Cache-Control": "no-store"})


@web.middleware
async def errors(request: web.Request, handler: Callable[[web.Request], Awaitable[web.StreamResponse]]) -> web.StreamResponse:
    try:
        return await handler(request)
    except web.HTTPException as err:
        return response({"error": err.reason}, err.status)
    except (ValueError, KeyError, TypeError):
        return response({"error": "invalid_request"}, 400)
    except (aiohttp.ClientError, TimeoutError, OSError):
        # Never log request paths, signed URLs, provider messages or payloads.
        return response({"error": "backend_unavailable"}, 503)
    except Exception:
        # aiohttp's default exception logger can include a credential-bearing
        # request path. Keep even unexpected failures inside this boundary.
        return response({"error": "internal_error"}, 500)


async def read_limited(request: web.Request, limit: int) -> bytes:
    if request.content_length is not None and request.content_length > limit:
        raise web.HTTPRequestEntityTooLarge(max_size=limit, actual_size=request.content_length)
    result = bytearray()
    async with asyncio.timeout(30):
        async for chunk in request.content.iter_chunked(65536):
            result.extend(chunk)
            if len(result) > limit:
                raise web.HTTPRequestEntityTooLarge(max_size=limit, actual_size=len(result))
    return bytes(result)


async def json_body(request: web.Request) -> dict[str, object]:
    def unique(pairs: list[tuple[str, object]]) -> dict[str, object]:
        if len({key.lower() for key, _ in pairs}) != len(pairs):
            raise ValueError("Duplicate JSON member")
        return dict(pairs)

    data = json.loads(await read_limited(request, MAX_JSON), object_pairs_hook=unique)
    if not isinstance(data, dict):
        raise ValueError("Expected an object")
    return data


class Backend:
    def __init__(self, devices: list[Device], public_url: str, database: Path,
                 *, process_voice: VoiceProcessor | None = None,
                 clock: Callable[[], float] = time.time, vendor_url: str = VENDOR_URL) -> None:
        self.devices = {device.id: device for device in devices}
        if (not devices or len(self.devices) != len(devices)
            or len({d.device_key for d in devices}) != len(devices)
            or len({d.bridge_token for d in devices}) != len(devices)):
            raise ValueError("Device IDs, keys and bridge tokens must be unique")
        self.public_url = origin(public_url)
        self.vendor_url = origin(vendor_url)
        self.store = Store(database)
        self.clock = clock
        self.jobs: dict[str, Job] = {}
        self._archived: dict[tuple[str, str], Transfer] = {}
        self._pending_saves: set[str] = set()
        self._transfers: set[asyncio.Future[None]] = set()
        self.wakes: dict[str, int | None] = {}
        self.telemetry: dict[str, dict[str, object]] = {}
        self.lock = asyncio.Lock()
        self.tasks: dict[str, asyncio.Task[None]] = {}
        self.session: aiohttp.ClientSession | None = None
        self.process_voice = process_voice or self._ha_voice

    async def _commit_transfer(self, update: Awaitable[None]) -> None:
        """Give a disconnected request a bounded wait for its journal update."""
        task = asyncio.ensure_future(update)
        self._transfers.add(task)
        task.add_done_callback(self._transfers.discard)
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            loop = asyncio.get_running_loop()
            deadline = loop.time() + TRANSFER_TIMEOUT
            while not task.done() and (remaining := deadline - loop.time()) > 0:
                try:
                    await asyncio.wait({task}, timeout=remaining)
                except asyncio.CancelledError:
                    continue  # Repeated cancellation does not extend the deadline.
            # Completion can still be waiting for the service lock. Keep it
            # owned until it finishes or the backend shuts down.
            task.add_done_callback(lambda done: None if done.cancelled() else done.exception())
            raise

    async def _save(self, job: Job, *, deadline: float | None = None) -> None:
        # HA remembers terminal reports across restarts. Only publish one
        # once SQLite can no longer restore the previous active job.
        if job.state in TERMINAL:
            self._pending_saves.add(job.id)
        snapshot = replace(job)
        if deadline is None and job.id in self._pending_saves:
            deadline = asyncio.get_running_loop().time() + TRANSFER_TIMEOUT
        async with asyncio.timeout_at(deadline):
            await self.writer.write(partial(self.store.save, snapshot))
        if job == snapshot:
            self._pending_saves.discard(job.id)

    async def setup(self) -> None:
        self.jobs, self.wakes, self.telemetry = await asyncio.to_thread(self.store.load)
        self._archived = await asyncio.to_thread(self.store.last_transfers)
        for device in self.devices.values():
            binding = hashlib.sha256(f"{device.device_key}\0{device.user_id}\0{device.display_type}".encode()).hexdigest()
            await asyncio.to_thread(self.store.enroll, device.id, binding)
        self.writer = JournalWriter()
        try:
            await self._restore_jobs()
            self.session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=500))
        except BaseException:
            self.writer.close()
            raise

    async def _restore_jobs(self) -> None:
        async with self.lock:
            for job in self.jobs.values():
                if job.state == "processing":
                    # The HA journal decides whether a same-ID request can resume.
                    job.state = "uploaded"
                    await self._save(job)
                elif job.state in {"transferring", "ready"}:
                    # Older journals can also contain an interrupted retry as ready.
                    previous = job.state
                    job.restore_transfer_state()
                    if job.state != previous:
                        await self._save(job)
            await self._expire()

    async def close(self) -> None:
        tasks = [*self.tasks.values(), *self._transfers]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self.writer.close()
        if self.session:
            await self.session.close()

    async def _expire(self) -> None:
        now = self.clock()
        completed_voices = [j for j in self.jobs.values()
                            if j.kind == "voice" and j.content_hash and j.state != "uncertain"]
        pending, stale = [], []
        for job in self.jobs.values():
            # Reconstruct supersession after a restart if an art save failed.
            if (job.kind == "art" and job.state == "ready" and job.offered_at is None
                and any(v.device == job.device and v.created > job.created for v in completed_voices)):
                self._mark_ended(job, "cancelled")
            elif job.expires <= now and job.state not in TERMINAL:
                self._mark_ended(job, "expired")
            if job.state in TERMINAL and job.expires + 86400 <= now:
                stale.append(job.id)
            elif job.id in self._pending_saves:
                pending.append(job)

        # Stop serving every expired ticket before storage can stall. One
        # deadline covers the sweep, including retries and tombstone removal.
        if not pending and not stale:
            return
        try:
            async with asyncio.timeout(TRANSFER_TIMEOUT):
                for job in pending:
                    await self._save_outcome(job)
                for ident in stale:
                    job = self.jobs[ident]
                    key = job.device, job.kind
                    previous = self._archived.get(key)
                    transfer = None
                    if job.served_at is not None and (previous is None or job.served_at > previous.served_at):
                        transfer = Transfer(job.served_at, job.id if job.kind == "art" else None,
                                            job.content_hash if job.kind == "art" else None)
                    await self.writer.write(partial(self.store.delete, job, transfer))
                    if transfer is not None:
                        self._archived[key] = transfer
                    del self.jobs[ident]
                    self._pending_saves.discard(ident)
        except (OSError, sqlite3.Error) as error:
            _LOGGER.warning("Job cleanup interrupted (%s); retrying on the next tick",
                            type(error).__name__)

    async def _save_outcome(self, job: Job, *, deadline: float | None = None) -> None:
        """Retry the latest state, including rollbacks that still own a panel."""
        self._pending_saves.add(job.id)
        try:
            await self._save(job, deadline=deadline)
        except Exception as error:
            _LOGGER.error("Job outcome could not be saved (%s); retrying on the next tick",
                          type(error).__name__)

    def _mark_ended(self, job: Job, state: str) -> None:
        job.state, job.audio, job.asset = state, b"", b""
        self._pending_saves.add(job.id)

    async def _end_job(self, job: Job, state: str) -> None:
        """Stop serving the job immediately, retrying failed writes on cleanup."""
        self._mark_ended(job, state)
        await self._save_outcome(job)

    def _capacity(self, reserved: int, *, recording_for: str | None = None,
                  current: Job | None = None) -> None:
        """Admit one active job, replacing its existing reservation on finalize."""
        active = retained = 0
        for job in self.jobs.values():
            if job is current or job.state in TERMINAL:
                continue
            reserved += len(job.audio) + len(job.asset)
            if job.awaiting_recovery:
                # Limit new recordings on this frame without evicting a WAV
                # or charging an idle upload against another frame's slots.
                if job.device == recording_for:
                    retained += 1
                continue
            active += 1
            # Account for bytes promised to other frames before they arrive.
            if job.state == "uploading":
                reserved += MAX_AUDIO
            if job.state in {"uploading", "uploaded", "processing"}:
                device = self.devices.get(job.device)
                reserved += device.panel_size if device else MAX_PANEL
        if max(active, retained, len(self.tasks)) >= MAX_JOBS or reserved > MAX_STORAGE:
            raise web.HTTPServiceUnavailable(reason="capacity_exceeded")

    def _device(self, key: object, user: object = _NO_USER) -> Device:
        if isinstance(key, str):
            for device in self.devices.values():
                if hmac.compare_digest(key.encode(), device.device_key.encode()):
                    if user is not _NO_USER and user != device.user_id:
                        break
                    return device
        raise web.HTTPUnauthorized()

    def _bridge(self, request: web.Request) -> Device:
        token = request.headers.get("Authorization", "")
        for device in self.devices.values():
            if hmac.compare_digest(token.encode(), f"Bearer {device.bridge_token}".encode()):
                return device
        raise web.HTTPUnauthorized()

    def _ticket(self, ticket: str, purpose: str) -> Job:
        for job in self.jobs.values():
            expected = job.upload_ticket if purpose == "upload" else job.asset_ticket
            if expected and hmac.compare_digest(ticket, expected):
                if job.device not in self.devices or job.expires <= self.clock() or job.state in TERMINAL:
                    raise web.HTTPGone()
                return job
        raise web.HTTPNotFound()

    def _busy(self, device: Device, *, except_job: str = "") -> bool:
        return any(j.device == device.id and j.id != except_job and j.busy(self.clock())
                   for j in self.jobs.values())

    def _asset_url(self, job: Job) -> str:
        return f"{self.public_url}/panel/{job.asset_ticket}"

    async def poll(self, request: web.Request) -> web.Response:
        device = self._device(request.match_info["key"])
        if request.query.get("display_type", device.display_type) != device.display_type:
            raise web.HTTPConflict(reason="panel_model_mismatch")
        # All other query fields are telemetry, never identity or settings authority.
        async with self.lock:
            await self._expire()
            telemetry: dict[str, object] = {"last_seen": self.clock()}
            for key in ("current_version", "orientation", "is_periodic_poll"):
                if value := request.query.get(key):
                    telemetry[key] = value[:64]
            for key in ("battery_pct", "battery_percentage", "battery_percent"):
                try:
                    percent = int(request.query[key])
                except (KeyError, ValueError):
                    continue
                if 0 <= percent <= 100:
                    telemetry["battery_percent"] = percent
            self.telemetry[device.id] = telemetry
            await self.writer.write(partial(self.store.telemetry, device.id, telemetry))
            body: dict[str, object] = {
                "has_new_upload": False, "presigned_url": None, "firmware": None,
                "next_image_utc": self._next_wake(device),
            }
            if device.settings is not None:
                body["device_settings"] = device.settings
            if device.email_verified is not None:
                body["account"] = {"email_verified": device.email_verified}
            if not self._busy(device):
                for job in reversed(list(self.jobs.values())):
                    if (job.device == device.id and job.kind == "art" and job.state == "ready"
                        and job.attempts < MAX_PANEL_ATTEMPTS):
                        job.offered_at = self.clock()
                        # Polling can otherwise preempt recording before presign.
                        job.busy_until = self.clock() + 180
                        await self._save(job)
                        body.update(has_new_upload=True, presigned_url=self._asset_url(job))
                        break
            return response(body)

    def _next_wake(self, device: Device) -> int | None:
        wake = self.wakes.get(device.id)
        return wake if wake is not None and wake > self.clock() + 30 else None

    async def albums(self, request: web.Request) -> web.Response:
        device = self._device(request.match_info["key"])
        # HA owns the queue. This is its read-only projection for the stock UI.
        async with self.lock:
            await self._expire()
            images = [{"upload_id": j.id} for j in self.jobs.values()
                      if j.device == device.id and j.kind == "art" and j.state not in TERMINAL]
            return response({"albums": [{"id": f"ha-{device.id}", "name": "Home Assistant",
                             "active": True, "images": images[-1:], "image_count": int(bool(images)),
                             "next_image_utc": self._next_wake(device)}]})

    async def presign(self, request: web.Request) -> web.Response:
        body = await json_body(request)
        device = self._device(body["device_key"], body["user_id"])
        async with self.lock:
            await self._expire()
            if self._busy(device):
                raise web.HTTPConflict(reason="frame_busy")
            self._capacity(MAX_AUDIO + device.panel_size, recording_for=device.id)
            now = self.clock()
            job = Job(secrets.token_hex(16), device.id, "voice", "uploading", now,
                      now + JOB_TTL, secrets.token_urlsafe(32), secrets.token_urlsafe(32))
            await self._save(job)
            self.jobs[job.id] = job
            return response({"url": f"{self.public_url}/audio/{job.upload_ticket}",
                             "key": job.id, "fields": {}})

    async def upload(self, request: web.Request) -> web.Response:
        # Buffer the bounded envelope before parsing so extra fields cannot evade limits.
        async with self.lock:
            job = self._ticket(request.match_info["ticket"], "upload")
        raw = await read_limited(request, MAX_AUDIO + 16384)
        stream = aiohttp.StreamReader(request._protocol, limit=len(raw) + 1)
        stream.feed_data(raw)
        stream.feed_eof()
        reader = aiohttp.MultipartReader(request.headers, stream)
        audio: bytes | None = None
        async for part in reader:
            if not isinstance(part, aiohttp.BodyPartReader) or part.name != "file" or audio is not None:
                raise ValueError("Expected exactly one file field")
            audio = bytes(await part.read(decode=False))
        if audio is None:
            raise ValueError("Missing audio")
        await asyncio.to_thread(validate_wav, audio)
        digest = hashlib.sha256(audio).hexdigest()
        async with self.lock:
            job = self._ticket(request.match_info["ticket"], "upload")
            if job.audio_hash is not None:
                if job.audio_hash != digest:
                    raise web.HTTPConflict(reason="audio_changed")
            elif job.state != "uploading":
                raise web.HTTPConflict(reason="invalid_job_state")
            else:
                job.audio, job.audio_hash, job.state = audio, digest, "uploaded"
                await self._save(job)
        # A positive response length makes the stock multipart worker fail.
        return web.Response(body=b"", headers={"Cache-Control": "no-store"})

    async def finalize(self, request: web.Request) -> web.Response:
        body = await json_body(request)
        device = self._device(body["device_key"], body["user_id"])
        orientation = body.get("orientation")
        if orientation not in ("portrait", "landscape"):
            raise ValueError("Invalid orientation")
        async with self.lock:
            await self._expire()
            job = self.jobs.get(str(body["key"]))
            if job is None or job.device != device.id or job.kind != "voice":
                raise web.HTTPNotFound()
            if job.state in TERMINAL:
                raise web.HTTPGone(reason=job.state)
            if job.state == "uploading":
                raise web.HTTPConflict(reason="audio_not_uploaded")
            if job.orientation is not None and job.orientation != orientation:
                raise web.HTTPConflict(reason="orientation_changed")
            if job.state == "uploaded" and job.id not in self.tasks:
                if self._busy(device, except_job=job.id):
                    raise web.HTTPConflict(reason="frame_busy")
                self._capacity(len(job.audio) + device.panel_size, current=job)
                job.orientation = orientation
                # A failed or interrupted save must not leave a job processing
                # without a worker. On restart SQLite resumes either state.
                await self._save(replace(job, state="processing"))
                job.state = "processing"
                processing = asyncio.create_task(self._process(device, job))
                self.tasks[job.id] = processing
                processing.add_done_callback(lambda _: self.tasks.pop(job.id, None))
            task = self.tasks.get(job.id)
        if task is not None:
            # A disconnected waiter does not cancel a generation owner.
            await asyncio.shield(task)
        async with self.lock:
            if job.state not in {"ready", "transferring", "served"}:
                raise web.HTTPServiceUnavailable(reason=job.state)
            return response({"status": "completed", "presigned_url": self._asset_url(job)})

    async def _process(self, device: Device, job: Job) -> None:
        try:
            async with asyncio.timeout(max(0, min(480, job.expires - self.clock()))):
                asset = await self.process_voice(device, job)
                await asyncio.to_thread(validate_panel, asset, device)
            async with self.lock:
                if job.state != "processing" or job.expires <= self.clock():
                    return
                job.asset = asset
                job.content_hash = hashlib.sha256(asset).hexdigest()
                job.state, job.expires = "ready", self.clock() + ASSET_TTL
                job.busy_until = self.clock() + 180
                job.audio = b""
                await self._save(job)
                # A successful voice result replaces art still waiting for its
                # first offer. Failed voice work leaves that artwork available.
                for art in self.jobs.values():
                    if (art.device == device.id and art.kind == "art" and art.state == "ready"
                        and art.offered_at is None and art.created < job.created):
                        await self._end_job(art, "cancelled")
        except asyncio.CancelledError:
            # Retain the same identity for reconciliation after listener restart.
            raise
        except _VoiceNotDispatched:
            async with self.lock:
                if job.state != "processing":
                    return
                if job.expires <= self.clock():
                    await self._end_job(job, "expired")
                else:
                    # The original recording can still reconcile under the same
                    # ID and deadline. No provider was authorized by this reply.
                    job.state = "uploaded"
                    await self._save_outcome(job)
        except Exception:
            async with self.lock:
                if job.state not in TERMINAL:
                    await self._end_job(job, "uncertain")

    def _check_voice_active(self, job: Job) -> None:
        if job.state != "processing" or job.expires <= self.clock():
            raise _VoiceNotDispatched

    def _newer_art_headers(self, job: Job) -> dict[str, str]:
        """Protect newer handoffs when a retained recording first reaches HA."""
        unconfirmed: list[str] = []
        for other in self.jobs.values():
            if other.device != job.device or other.id == job.id or other.created < job.created:
                continue
            if other.kind == "art" or other.content_hash:
                return {"X-Fraimic-Newer-Art": "1"}
            # HA may have saved a preview just before we lost its reply. Only
            # HA can tell which of these finalize attempts became its preview.
            if other.orientation is not None:
                if len(unconfirmed) == MAX_VOICE_HINTS:
                    return {"X-Fraimic-Newer-Art": "1"}  # Preserve on overflow.
                unconfirmed.append(other.id)
        return {"X-Fraimic-Newer-Voice": ",".join(unconfirmed)} if unconfirmed else {}

    async def _ha_voice(self, device: Device, job: Job) -> bytes:
        assert self.session is not None
        headers = {"Authorization": f"Bearer {device.bridge_token}",
                   "X-Fraimic-Job": job.id, "X-Fraimic-Orientation": job.orientation or "portrait",
                   "Content-Type": "audio/wav", **self._newer_art_headers(job)}

        delays = iter(VOICE_RECOVERY_DELAYS)
        while True:
            self._check_voice_active(job)
            async with self.session.post(f"{origin(device.ha_url)}/api/fraimic/backend/voice",
                                         data=job.audio, headers=headers, allow_redirects=False) as reply:
                if reply.status == 200:
                    return await self._read_panel(reply, device)
                if reply.status == 202 and reply.headers.get("X-Fraimic-Forward") == "fraimic":
                    break
                # Never retry an ordinary error, timeout or ambiguous provider outcome.
                if reply.status != 409 or reply.headers.get("X-Fraimic-Voice") != "recovering":
                    raise ValueError("HA voice failed")
            delay = next(delays, None)
            if delay is None or self.clock() + delay >= job.expires:
                raise _VoiceNotDispatched
            await asyncio.sleep(delay)
        self._check_voice_active(job)
        return await self._vendor_voice(device, job)

    @staticmethod
    async def _read_panel(reply: aiohttp.ClientResponse, device: Device) -> bytes:
        data = await reply.content.readexactly(device.panel_size)
        if await reply.content.read(1):
            raise ValueError("Oversized panel")
        return data

    async def _vendor_voice(self, device: Device, job: Job) -> bytes:
        """Fraimic's voice art: the stock frame's three voice calls, nothing more.

        Only presign, the signed audio upload and finalize go out, plus the
        download of the finished panel. The frame still polls this listener,
        so it never sees a firmware offer, and no vendor reply reaches it:
        it gets the validated panel bytes through its own local ticket.
        """
        assert self.session is not None
        identity = {"device_key": device.device_key, "user_id": device.user_id}
        scheme = urlsplit(self.vendor_url).scheme

        def signed(value: object) -> str:
            parsed = urlsplit(value) if isinstance(value, str) else None
            if parsed is None or parsed.scheme != scheme or not parsed.hostname or parsed.username:
                raise ValueError("Unexpected vendor URL")
            return str(value)

        async with self.session.post(f"{self.vendor_url}/api/v1/upload/audio/presign",
                                     json=identity, allow_redirects=False) as reply:
            if reply.status != 200:
                raise ValueError("Vendor presign failed")
            grant = await reply.json(content_type=None)
        self._check_voice_active(job)
        fields = grant.get("fields") or {}
        if not isinstance(fields, dict) or not all(isinstance(v, str) for v in fields.values()):
            raise ValueError("Unexpected vendor upload fields")
        form = aiohttp.FormData()
        for name, value in fields.items():
            form.add_field(name, value)
        form.add_field("file", job.audio, filename="recording.wav", content_type="audio/wav")
        async with self.session.post(signed(grant["url"]), data=form, allow_redirects=False) as reply:
            if reply.status not in (200, 201, 204):
                raise ValueError("Vendor upload failed")
        self._check_voice_active(job)
        async with self.session.post(f"{self.vendor_url}/api/v1/upload/audio/finalize", json={
            **identity, "key": str(grant["key"]), "orientation": job.orientation or "portrait",
        }, allow_redirects=False) as reply:
            if reply.status != 200:
                raise ValueError("Vendor art failed")
            result = await reply.json(content_type=None)
        self._check_voice_active(job)
        async with self.session.get(signed(result["presigned_url"]), allow_redirects=False) as reply:
            if reply.status != 200:
                raise ValueError("Vendor panel failed")
            return await self._read_panel(reply, device)

    async def panel(self, request: web.Request) -> web.StreamResponse:
        async with self.lock:
            job = self._ticket(request.match_info["ticket"], "asset")
            if job.state not in {"ready", "served"} or not job.asset:
                raise web.HTTPConflict(reason="asset_not_ready")
            if job.attempts >= MAX_PANEL_ATTEMPTS:
                raise web.HTTPGone(reason="retry_limit")
            device = self.devices[job.device]
            if self._busy(device, except_job=job.id):
                raise web.HTTPConflict(reason="frame_busy")
            previous = job.state, job.attempts, job.busy_until
            job.state, job.attempts = "transferring", job.attempts + 1
            job.busy_until = self.clock() + 180
            # The initial write and any rollback share one wait budget. Even
            # at the deadline the writer accepts the rollback before awaiting.
            deadline = asyncio.get_running_loop().time() + TRANSFER_TIMEOUT
            try:
                await self._commit_transfer(self._save(job, deadline=deadline))
            except (asyncio.CancelledError, Exception):
                # Streaming never began. Keep the attempt and the old render guard.
                job.state, job.attempts, job.busy_until = previous
                await self._commit_transfer(self._save_outcome(job, deadline=deadline))
                raise
            data = job.asset
        reply = web.StreamResponse(headers={"Content-Type": "application/octet-stream",
                                   "Content-Length": str(len(data)), "Cache-Control": "no-store"})
        complete = False
        try:
            async with asyncio.timeout(90):
                await reply.prepare(request)
                for start in range(0, len(data), 65536):
                    await reply.write(data[start:start + 65536])
                await reply.write_eof()
                complete = True
            return reply
        finally:
            await self._commit_transfer(self._finish_transfer(job, complete))

    async def _finish_transfer(self, job: Job, complete: bool) -> None:
        async with self.lock:
            if job.state != "transferring":
                return
            now = self.clock()
            if complete:
                job.state = "served"
                job.served_at = now
                job.expires = min(job.expires, now + 180)
            else:
                job.restore_transfer_state()
            job.busy_until = now + self.devices[job.device].settle
            await self._save_outcome(job)

    def _superseded_hash(self, device: Device, ident: str) -> str | None:
        """Prove a later voice transfer even if HA was offline through cleanup."""
        art = self.jobs.get(ident)
        if art is not None:
            if art.device != device.id or art.kind != "art" or art.state == "transferring":
                return None
            served, digest = art.served_at, art.content_hash
        else:
            archived = self._archived.get((device.id, "art"))
            if archived is None or archived.art_id != ident:
                return None
            served, digest = archived.served_at, archived.art_hash
        if served is None:
            return None
        voice = self._archived.get((device.id, "voice"))
        if (voice is not None and voice.served_at > served) or any(
            j.device == device.id and j.kind == "voice" and j.served_at is not None
            and j.served_at > served for j in self.jobs.values()
        ):
            return digest
        return None

    async def state(self, request: web.Request) -> web.Response:
        device = self._bridge(request)
        async with self.lock:
            await self._expire()
            jobs = [j for j in self.jobs.values() if j.device == device.id
                    and not (j.state in TERMINAL and j.id in self._pending_saves)]
            recent = jobs[-8:]
            # A resumed recording can finish long after both jobs left the
            # snapshot. Include the requested handoff and latest voice transfer.
            preview = request.headers.get("X-Fraimic-Job")
            if len(jobs) > 8 and preview:
                voice = max((j for j in jobs if j.kind == "voice" and j.served_at is not None),
                            key=lambda j: j.served_at or 0, default=None)
                recent = [j for j in jobs[:-8] if j.id == preview or j is voice] + recent
            telemetry = self.telemetry.get(device.id, {})
            body = {"busy": self._busy(device), "next_image_utc": self._next_wake(device),
                    "device": telemetry, "jobs": [j.status() for j in recent]}
            if preview and (digest := self._superseded_hash(device, preview)):
                body["superseded_art"] = {"job_id": preview, "content_hash": digest}
            elif preview and preview not in self.jobs:
                archived = self._archived.get((device.id, "art"))
                if archived is not None and archived.art_id == preview:
                    body["archived_art"] = {"job_id": preview, "content_hash": archived.art_hash}
            try:
                return response(body)
            except ValueError:
                # JSON escaping can expand the optional poll strings beyond
                # the wire limit. Keep contact, battery and transfer evidence.
                body["device"] = {k: v for k, v in telemetry.items() if k in {"last_seen", "battery_percent"}}
                return response(body)

    async def schedule(self, request: web.Request) -> web.Response:
        device = self._bridge(request)
        body = await json_body(request)
        wake = body.get("next_image_utc")
        if wake is not None and (type(wake) is not int or not self.clock() + 30 < wake < self.clock() + 366 * 86400):
            raise ValueError("Wake must be a future whole-second UTC epoch")
        async with self.lock:
            await self.writer.write(partial(self.store.wake, device.id, wake))
            self.wakes[device.id] = wake
        return response({"next_image_utc": wake})

    async def delivery(self, request: web.Request) -> web.Response:
        device = self._bridge(request)
        expiry = int(request.headers.get("X-Fraimic-Expires", int(self.clock() + ART_TTL)))
        if not self.clock() + device.settle < expiry <= self.clock() + ART_TTL:
            raise ValueError("Image must remain valid through delivery and render")
        ident = request.headers.get("X-Fraimic-Job", "")
        if len(ident) != 32 or any(c not in "0123456789abcdef" for c in ident):
            raise ValueError("Invalid delivery identity")
        data = await read_limited(request, MAX_PANEL)
        await asyncio.to_thread(validate_panel, data, device)
        digest = hashlib.sha256(data).hexdigest()
        async with self.lock:
            await self._expire()
            # An overlay can race the HA poll that observes a late voice
            # transfer. Check again at acceptance, before replacing any art.
            if base_id := request.headers.get("X-Fraimic-Overlay-Job"):
                base = self.jobs.get(base_id)
                base_hash = request.headers.get("X-Fraimic-Overlay-Hash")
                if base is not None and (base.device != device.id or base.kind != "art"
                    or base.state == "transferring" or base.content_hash != base_hash):
                    raise web.HTTPConflict(reason="overlay_base_changed")
                archived = self._archived.get((device.id, "art"))
                if (base is None and archived is not None and archived.art_id == base_id
                    and archived.art_hash != base_hash):
                    raise web.HTTPConflict(reason="overlay_base_changed")
                if base_hash and self._superseded_hash(device, base_id) == base_hash:
                    raise web.HTTPPreconditionFailed(reason="overlay_superseded")
            existing = self.jobs.get(ident)
            if existing is not None:
                if existing.device != device.id or existing.kind != "art" or existing.content_hash != digest:
                    raise web.HTTPConflict(reason="delivery_changed")
                if existing.state in TERMINAL:
                    raise web.HTTPGone()
                return response(existing.status())
            if self._busy(device):
                raise web.HTTPConflict(reason="frame_busy")
            for job in self.jobs.values():
                if job.device == device.id and job.kind == "art" and job.state == "ready":
                    job.state, job.asset = "cancelled", b""
                    await self._save(job)
            self._capacity(len(data))
            now = self.clock()
            job = Job(ident, device.id, "art", "ready", now, expiry,
                      asset_ticket=secrets.token_urlsafe(32), content_hash=digest, asset=data)
            await self._save(job)
            self.jobs[ident] = job
            return response(job.status())

    async def cancel(self, request: web.Request) -> web.Response:
        device = self._bridge(request)
        body = await json_body(request)
        async with self.lock:
            job = self.jobs.get(str(body.get("job_id")))
            if job is None or job.device != device.id:
                raise web.HTTPNotFound()
            if job.state == "transferring":
                raise web.HTTPConflict(reason="transfer_in_progress")
            job.state, job.audio, job.asset = "cancelled", b"", b""
            await self._save(job)
        return response(job.status())


def bridge_routes(backend: Backend) -> list[web.RouteDef]:
    return [
        web.get("/bridge/state", backend.state, allow_head=False),
        web.put("/bridge/schedule", backend.schedule),
        web.post("/bridge/delivery", backend.delivery),
        web.post("/bridge/cancel", backend.cancel),
    ]


def create_bridge_app(backend: Backend) -> web.Application:
    """Private HA listener sharing the device listener's managed backend."""
    app = web.Application(middlewares=[errors], client_max_size=MAX_PANEL)
    app.add_routes(bridge_routes(backend))
    return app


def create_app(backend: Backend, *, include_bridge: bool = False) -> web.Application:
    app = web.Application(middlewares=[errors], client_max_size=MAX_PANEL)

    async def lifecycle(app: web.Application) -> AsyncIterator[None]:
        await backend.setup()

        async def expire() -> None:
            while True:
                await asyncio.sleep(30)
                try:
                    async with backend.lock:
                        await backend._expire()
                except Exception:
                    # Retry transient storage errors without logging private paths.
                    _LOGGER.error("Job cleanup failed; retrying on the next tick")

        cleanup = asyncio.create_task(expire())
        yield
        cleanup.cancel()
        await asyncio.gather(cleanup, return_exceptions=True)
        await backend.close()

    app.cleanup_ctx.append(lifecycle)
    app.add_routes([
        web.get("/api/v1/upload/check/{key}", backend.poll, allow_head=False),
        web.get("/api/v1/albums/{key}", backend.albums, allow_head=False),
        web.post("/api/v1/upload/audio/presign", backend.presign),
        web.post("/api/v1/upload/audio/finalize", backend.finalize),
        web.post("/audio/{ticket}", backend.upload),
        web.get("/panel/{ticket}", backend.panel, allow_head=False),
    ])
    if include_bridge:
        app.add_routes(bridge_routes(backend))
    return app
