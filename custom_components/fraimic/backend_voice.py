"""Recorded requests with a durable, at-most-once provider boundary.

Only the companion retains WAVs. HA keeps job identity, provenance and frozen
panel results; no request handler owns a provider task's lifetime.
"""

from __future__ import annotations

import asyncio
import hashlib
import io
import logging
import time
import wave
from collections.abc import AsyncIterator
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import Any

from homeassistant.core import Context, CoreState, HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .ai_art import VoiceSettings
from .ai_manager import AiArtManager, get_ai_manager
from .const import DOMAIN, viewed_size
from .coordinator import FraimicConfigEntry
from .library import get_library
from .library_model import Creation
from .render.card import result_card

_LOGGER = logging.getLogger(__name__)
MAX_VOICE_JOBS = 512
VOICE_RESULT_TTL = 86400
TERMINAL_TRANSFERS = {"failed", "cancelled", "expired", "uncertain"}
DATA_PENDING_TRANSFERS = "pending_voice_transfers"
DATA_VOICE_DRAINS = "voice_drains"
DATA_DEFERRED_REPORTS = "deferred_voice_reports"
SHUTDOWN_TIMEOUT = 15


def pcm_from_wav(raw: bytes) -> bytes:
    if (not 44 <= len(raw) <= 2_128_192 or raw[:4] != b"RIFF"
        or int.from_bytes(raw[4:8], "little") + 8 != len(raw)):
        raise ValueError("Invalid WAV length")
    offset, data_chunks = 12, 0
    while offset < len(raw):
        if offset + 8 > len(raw):
            raise ValueError("Truncated WAV chunk")
        size = int.from_bytes(raw[offset + 4:offset + 8], "little")
        if raw[offset:offset + 4] == b"data":
            data_chunks += 1
            if size % 2:
                raise ValueError("Unaligned PCM data")
        offset += 8 + size + size % 2
        if offset > len(raw):
            raise ValueError("Truncated WAV chunk")
    if data_chunks != 1:
        raise ValueError("Expected one PCM data chunk")
    try:
        with wave.open(io.BytesIO(raw)) as wav:
            if (wav.getnchannels(), wav.getsampwidth(), wav.getframerate(), wav.getcomptype()) != (1, 2, 16000, "NONE"):
                raise ValueError("Expected mono 16-bit 16 kHz PCM")
            count = wav.getnframes()
            pcm = wav.readframes(count)
            if not 0 < count <= 66 * 16000 or len(pcm) != count * 2:
                raise ValueError("Invalid PCM sample count")
            return pcm
    except (wave.Error, EOFError) as err:
        raise ValueError("Invalid WAV") from err


class ForwardToFraimic(Exception):
    """The voice mode asks the companion to send this recording to Fraimic."""


class VoiceRecoveryPending(HomeAssistantError):
    """The companion must wait for journal ownership before admission or recovery."""


@dataclass(slots=True)
class _VoiceDrain:
    """Expose request identities during reload without granting journal access."""

    task: asyncio.Task[None]
    jobs: dict[str, dict[str, Any] | None]


class VoiceJobs:
    def __init__(self, hass: HomeAssistant, entry: FraimicConfigEntry) -> None:
        self.hass, self.entry = hass, entry
        self.store: Store[dict[str, Any]] = Store(
            hass, 1, f"{DOMAIN}.voice.{entry.entry_id}", private=True, atomic_writes=True
        )
        self.directory = Path(hass.config.path(".storage", f"fraimic_voice_{entry.entry_id}"))
        self.jobs: dict[str, dict[str, Any]] = {}
        self._dirty = False
        self.closed = False
        self.ready = False
        self._recovering_jobs: dict[str, dict[str, Any] | None] = {}
        self._opening: asyncio.Task[None] | None = None
        self.tasks: dict[str, asyncio.Task[bytes]] = {}
        self.lock = asyncio.Lock()
        self._write_lock = asyncio.Lock()
        self._history_write: asyncio.Task[None] | None = None
        self._history_pending = False

    async def async_setup(self) -> None:
        drain = self.hass.data[DOMAIN].get(DATA_VOICE_DRAINS, {}).get(self.entry.entry_id)
        if drain is not None and not drain.task.done():
            self._recovering_jobs = drain.jobs
            self._start_recovery()
            return
        await self._open()

    def _start_recovery(self) -> None:
        if self._opening is None or self._opening.done():
            self._opening = self.hass.async_create_background_task(
                self._recover(), "fraimic-voice-recovery"
            )

    async def _recover(self) -> None:
        drain = self.hass.data[DOMAIN].get(DATA_VOICE_DRAINS, {}).get(self.entry.entry_id)
        if drain is not None:
            await asyncio.shield(drain.task)
        async with self.lock:
            if self.closed:
                return
            try:
                await self._open()
            except (HomeAssistantError, OSError):
                _LOGGER.warning("Could not reopen the voice journal. A later poll will retry")

    async def _open(self) -> None:
        self.jobs = await self.store.async_load() or {}
        await self.hass.async_add_executor_job(lambda: self.directory.mkdir(parents=True, exist_ok=True, mode=0o700))
        # Processing records stay uncertain. Only an already-saved library
        # creation/frozen result can complete them without invoking providers.
        await self._cleanup()
        pending = self.hass.data[DOMAIN].get(DATA_PENDING_TRANSFERS, {})
        if self.entry.entry_id in pending:
            # Keep the handoff available if setup is cancelled during replay.
            reports, states = pending[self.entry.entry_id]
            for ident, (state, outcome, image_id) in states.items():
                job = self.jobs.get(ident)
                if job and job["state"] != "expired":
                    self._record_state(job, state, outcome)
                    if image_id and job.get("library_image") != image_id:
                        job["library_image"] = image_id
                        self._dirty = True
            self._record_transfers(reports)
            await self._flush_changes()
            del pending[self.entry.entry_id]
        self.ready = True
        self._recovering_jobs = {}
        deferred = self.hass.data[DOMAIN].get(DATA_DEFERRED_REPORTS, {}).pop(self.entry.entry_id, {})
        if deferred:
            self._record_transfers(list(deferred.values()))
            await self._flush_changes()

    def _manager(self) -> AiArtManager:
        manager = get_ai_manager(self.hass)
        if manager is None:
            raise HomeAssistantError("AI art settings are not loaded")
        return manager

    def _voice(self) -> VoiceSettings:
        return self._manager().voice(self.entry.entry_id)

    async def async_shutdown(self) -> None:
        """Bound unload while keeping the journal reserved until all writes settle."""
        if self.closed:
            return
        self.closed = True
        drains = self.hass.data[DOMAIN].setdefault(DATA_VOICE_DRAINS, {})
        entry_id = self.entry.entry_id
        if entry_id in drains and not drains[entry_id].task.done():
            # This entry never owned the journal. Leave its predecessor in charge.
            if self._opening is not None:
                self._opening.cancel()
            for task in self.tasks.values():
                task.cancel()
            return
        drain = self.hass.async_create_background_task(self._drain(), "fraimic-voice-drain")
        reservation = drains[entry_id] = _VoiceDrain(drain, self._recovering_jobs)
        drain.add_done_callback(lambda _: drains.pop(entry_id, None) if drains.get(entry_id) is reservation else None)
        _, pending = await asyncio.wait({drain}, timeout=SHUTDOWN_TIMEOUT)
        if pending:
            # A partially opened journal may still contain superseded outcomes.
            # Only a frozen file can be served before the journal reopens.
            if self.ready:
                for ident, job in self.jobs.items():
                    # Distinguish ended jobs from uploads HA has never seen.
                    if job["state"] != "ready" and (job["state"] in {"expired", "failed"} or "transfer" in job):
                        reservation.jobs[ident] = None
                    else:
                        reservation.jobs[ident] = {
                            key: job[key] for key in ("state", "created", "hash", "orientation")
                        }
            _LOGGER.warning("Voice journal is still saving. Playback can resume while voice waits")
        else:
            drain.result()

    async def _drain(self) -> None:
        async with self.lock:
            async with self._write_lock:
                workers = list(self.tasks.values())
                for task in workers:
                    task.cancel()
        # A worker may still undo a verified marker before it exits. Let it
        # finish outside both locks before deciding which state to preserve.
        await asyncio.gather(*workers, return_exceptions=True)
        if self._history_write is not None:
            await self._history_write
        await self._flush_changes()
        if self._dirty:
            # Never block unload or hand off recordings and transcripts.
            pending = self.hass.data[DOMAIN].setdefault(DATA_PENDING_TRANSFERS, {})
            reports = [
                {"job_id": ident, **job["transfer"]}
                for ident, job in self.jobs.items() if "transfer" in job
            ]
            # A cancelled or refused dispatch may need to undo a marker
            # that reached disk before HA authorized the call.
            states = {
                ident: (job["state"], job.get("outcome"), job.get("library_image"))
                for ident, job in self.jobs.items()
                if job["state"] in {"ready", "failed", "accepted"}
            }
            # A cancelled setup may not yet have replayed its predecessor.
            pending.setdefault(self.entry.entry_id, (reports, states))

    def _record_state(self, job: dict[str, Any], state: str, outcome: str | None = None) -> None:
        """Record an outcome before shutdown can cancel a worker waiting for the lock."""
        if job["state"] == state and job.get("outcome") == outcome:
            return
        if state == "accepted" and job["state"] == "forwarded":
            job.pop("mode", None)  # No forwarding authorization left HA.
        job["state"] = state
        if outcome is None:
            job.pop("outcome", None)
        else:
            job["outcome"] = outcome
        self._dirty = True

    async def _save(self, ident: str | None = None, **changes: object) -> None:
        previous = self.jobs[ident]["state"] if ident is not None else None
        # HA cancels entry tasks on unload. Keep the lock with the actual
        # writer, since cancelling its caller cannot stop an executor write.
        cancelled = asyncio.Event()
        write = self.hass.async_create_background_task(
            self._write(ident, changes, cancelled), "fraimic-voice-write"
        )
        try:
            await asyncio.shield(write)
        except asyncio.CancelledError:
            cancelled.set()
            write.add_done_callback(lambda task: None if task.cancelled() else task.exception())
            if previous is not None and ident is not None and write.done():
                self._record_state(self.jobs[ident], previous)
            raise
        if ident is not None and not self._can_dispatch(ident):
            # Shutdown or a terminal report arrived during the write.
            assert previous is not None
            self._record_state(self.jobs[ident], previous)
            await self._flush_changes()
            raise HomeAssistantError("Voice processing stopped")

    def _can_dispatch(self, ident: str) -> bool:
        return (
            not self.closed and self.hass.state in (CoreState.starting, CoreState.running)
            and "transfer" not in self.jobs[ident]
        )

    async def _write(
        self, ident: str | None, changes: dict[str, object], cancelled: asyncio.Event,
    ) -> None:
        # Store logs write errors and returns normally. Verify each journal
        # boundary before relying on it to suppress a repeated provider call.
        async with self._write_lock:
            # During shutdown Store.async_load can return a deferred write
            # from memory. It cannot authorize a provider or forwarding call.
            snapshot = {key: dict(job) for key, job in self.jobs.items()}
            if ident is not None:
                if cancelled.is_set():
                    return
                if not self._can_dispatch(ident):
                    raise HomeAssistantError("Voice processing stopped")
                snapshot[ident].update(changes)
                # A marker may reach disk even if read-back fails. Until verified,
                # the in-memory state must be restored on the next successful write.
                if changes:
                    self._dirty = True
            deferred = self.hass.state is CoreState.stopping
            await self.store.async_save(snapshot)
            if deferred:
                self._dirty = True
                return
            if await self.store.async_load() != snapshot:
                raise HomeAssistantError("Could not persist the voice journal")
            if ident is not None and not cancelled.is_set() and self._can_dispatch(ident):
                # Publish the dispatch only after verification. A poll may
                # have added a transfer report while the write was in flight.
                self.jobs[ident].update(changes)
            # A cancellation or a worker finishing during I/O needs a new snapshot.
            self._dirty = self.jobs != snapshot

    async def _flush_changes(self) -> None:
        """Retry maintenance writes without blocking setup or saved results."""
        if self._dirty:
            try:
                await self._save()
            except (HomeAssistantError, OSError):
                _LOGGER.warning("Voice history changes are only in memory until storage recovers")

    def remember_transfers(self, reports: list[dict[str, Any]]) -> None:
        """Capture a poll immediately without making playback wait for storage."""
        if self.closed:
            return
        if not self.ready:
            # A second reload or a busy companion can evict a report before
            # the previous writer releases the journal. Keep only outcomes.
            deferred = self.hass.data[DOMAIN].setdefault(DATA_DEFERRED_REPORTS, {}).setdefault(
                self.entry.entry_id, {}
            )
            for report in reports:
                ident = report.get("job_id")
                if not ident or report.get("kind") == "art":
                    continue
                served, state = report.get("served_at"), report.get("state")
                if served is None and state not in TERMINAL_TRANSFERS:
                    continue
                if deferred.get(ident, {}).get("served_at") is None:
                    deferred[ident] = {"job_id": ident, "state": state, "served_at": served}
                if len(deferred) > MAX_VOICE_JOBS:
                    deferred.pop(next(iter(deferred)))
            self._start_recovery()
            return
        self._record_transfers(reports)
        if not self._dirty:
            return
        self._history_pending = True
        if self._history_write is None or self._history_write.done():
            self._history_write = self.hass.async_create_background_task(
                self._save_history(), "fraimic-voice-history"
            )

    async def _save_history(self) -> None:
        # Coalesce polls during I/O. A failed write alone must not spin.
        while self._history_pending:
            self._history_pending = False
            await self._flush_changes()

    def _record_transfers(self, reports: list[dict[str, Any]]) -> None:
        """Merge on the event loop before the next eight-job snapshot can evict a report."""
        for report in reports:
            job = self.jobs.get(report.get("job_id", ""))
            # The companion can finish while HA's journal is still at an
            # earlier step. Never attach history to a replay tombstone.
            if not job or job["state"] == "expired":
                continue
            served = report.get("served_at")
            if served is None and report.get("state") not in TERMINAL_TRANSFERS:
                continue
            previous = job.get("transfer", {})
            if previous.get("served_at") is not None:
                continue
            transfer = {"state": report.get("state"), "served_at": served}
            if transfer != previous:
                job["transfer"] = transfer
                self._dirty = True

    async def _cleanup(self) -> None:
        now = time.time()
        for ident, job in list(self.jobs.items()):
            if ident in self.tasks:
                continue
            if job["created"] < now - VOICE_RESULT_TTL and job["state"] != "expired":
                # Keep a small replay tombstone longer than companion tickets.
                job = self.jobs[ident] = {
                    "created": job["created"], "state": "expired", "delete_pending": True,
                    "hash": job["hash"], "orientation": job["orientation"],
                }
                self._dirty = True
            if job.get("delete_pending"):
                try:
                    await self.hass.async_add_executor_job((self.directory / f"{ident}.bin").unlink, True)
                except OSError:
                    _LOGGER.warning("Could not delete expired voice result, retrying at next cleanup")
                    continue
                del job["delete_pending"]
                self._dirty = True
            if job["created"] < now - 8 * 86400:
                del self.jobs[ident]
                self._dirty = True
        await self._flush_changes()

    async def async_process(
        self, ident: str, audio: bytes, orientation: str, *, newer_art: bool = False,
    ) -> bytes:
        backend = self.entry.runtime_data.backend
        before = backend.preview if backend is not None else None
        pcm = await self.hass.async_add_executor_job(pcm_from_wav, audio)
        digest = hashlib.sha256(audio).hexdigest()
        # Reopening may itself be waiting on storage under self.lock. Never
        # start a provider from the old writer's snapshot, even if it says accepted.
        if not self.ready:
            if self.closed:
                raise HomeAssistantError("Voice processing stopped")
            if ident not in self._recovering_jobs:
                # The companion durably accepts audio before its first POST to HA.
                self._start_recovery()
                raise VoiceRecoveryPending("Voice journal is still recovering")
            pending = self._recovering_jobs[ident]
            if (pending is None or pending["created"] < time.time() - VOICE_RESULT_TTL
                or pending["hash"] != digest or pending["orientation"] != orientation):
                raise HomeAssistantError("Voice journal is still recovering")
            if pending["state"] != "ready" or self.lock.locked():
                self._start_recovery()
                raise VoiceRecoveryPending
        async with self.lock:
            if self.closed:
                raise HomeAssistantError("Voice processing stopped")
            if self.ready:
                await self._cleanup()
                if self.closed:
                    raise HomeAssistantError("Voice processing stopped")
                job = self.jobs.get(ident)
            else:
                job = pending
            if job is not None and (job["hash"] != digest or job["orientation"] != orientation):
                raise HomeAssistantError("Job content changed")
            if ident in self.tasks:
                task = self.tasks[ident]
            else:
                if self.tasks or (job is None and len(self.jobs) >= MAX_VOICE_JOBS):
                    raise HomeAssistantError("Voice capacity reached")
                if job is None:
                    # A poll can report the job ended even during admission.
                    # Only this handler can dispatch until it releases the lock.
                    job = self.jobs[ident] = {
                        "created": time.time(), "state": "accepted",
                        "hash": digest, "orientation": orientation,
                        "previous_job": None if newer_art else (before or {}).get("job"),
                        "preserve_art": newer_art,
                    }
                    try:
                        await self._save(ident)
                    except BaseException:
                        if "transfer" not in job:
                            del self.jobs[ident]
                        raise
                if job["state"] == "expired":
                    raise HomeAssistantError("Voice job expired")
                if self.ready and newer_art and not job.get("preserve_art"):
                    job["preserve_art"] = True
                    self._dirty = True
                if job.get("outcome") == "failed" and not job.get("library_image"):
                    raise HomeAssistantError("Voice request already failed")
                if job["state"] == "accepted" and "transfer" in job:
                    # The companion ended the job after the last durable HA write.
                    raise HomeAssistantError("Voice job is no longer active")
                if job["state"] == "accepted" and self._voice().mode == "fraimic":
                    # A refused write must leave the current picture's overlays intact.
                    try:
                        await self._save(ident, state="forwarded", mode="fraimic")
                    except (HomeAssistantError, OSError):
                        await self._flush_changes()
                        raise
                    try:
                        await self._handoff(ident, job, before)
                        if not self._can_dispatch(ident):
                            raise HomeAssistantError("Voice processing stopped")
                    except (Exception, asyncio.CancelledError):
                        # No forwarding response has left HA yet.
                        self._record_state(job, "accepted")
                        await self._flush_changes()
                        raise
                    raise ForwardToFraimic
                task = self.entry.async_create_background_task(
                    self.hass, self._run(ident, pcm, job, before), f"fraimic-voice-{ident}"
                )
                if not task.done():  # An eager task may have returned a frozen result already.
                    self.tasks[ident] = task
                    task.add_done_callback(lambda _: self.tasks.pop(ident, None))
        return await asyncio.shield(task)

    async def _handoff(
        self, ident: str, job: dict[str, Any], before: dict[str, Any] | None,
        *, image_id: str | None = None, preview: bytes | None = None,
    ) -> None:
        """Only replace artwork that predates this request, even on a retry."""
        runtime = self.entry.runtime_data
        async with runtime.upload_lock:
            backend = runtime.backend
            # The ID spans restarts. The object check also protects a fresh
            # handoff of the same image while this request was running.
            if self.closed or backend is None or backend.preview is not before or job.get("preserve_art"):
                return
            if (before or {}).get("job") not in (ident, job.get("previous_job")):
                # Before previous_job, HA timestamped both records on its own clock.
                at = (before or {}).get("at")
                if ("previous_job" in job or not isinstance(at, (int, float))
                    or isinstance(at, bool) or not 0 < at < job["created"]):
                    return
            if image_id is not None:
                backend.set_preview(ident, preview, title="Voice request", source={"library_image": image_id})
            controller = runtime.temporary_overlays
            if controller is not None:
                await controller.async_invalidate(upload_lock_held=True)

    async def _run(
        self, ident: str, pcm: bytes, job: dict[str, Any], before: dict[str, Any] | None,
    ) -> bytes:
        panel = self.directory / f"{ident}.bin"
        runtime = self.entry.runtime_data
        scheduler = runtime.scheduler
        if scheduler is not None:
            scheduler.begin_external_upload()
        try:
            async with asyncio.timeout(450):
                if job["state"] == "ready":
                    packed = await self.hass.async_add_executor_job(panel.read_bytes)
                    controller = runtime.temporary_overlays
                    if (controller is not None and controller.base is not None
                        and (before or {}).get("job") == ident):
                        await self._handoff(ident, job, before)
                    return packed
                library = get_library(self.hass)
                if library is None:
                    raise HomeAssistantError("Library unavailable")
                existing = next((image for image in library.images.values()
                                 if image.creation is not None
                                 and image.creation.key == (f"local:{self.entry.entry_id}", ident)), None)
                if existing is not None:
                    image_id = existing.image_id
                elif job.get("library_image"):
                    image_id = str(job["library_image"])
                elif job["state"] != "accepted":
                    # A crash while STT, generation or an intent was running
                    # cannot prove whether the provider/action completed.
                    job["outcome"] = "uncertain"
                    image_id = await self._save_card(
                        ident, "This request may already have finished. It will not run "
                        "again by itself. Check Home Assistant before asking again.",
                        label="NOT REPEATED",
                    )
                elif self._voice().mode == "fixed":
                    job["mode"] = "fixed"
                    image_id = self._voice().image
                    library.get(image_id)
                else:
                    await self._save(ident, state="transcribing")
                    text = await self._transcribe(pcm)
                    job["transcript"] = text
                    mode = job["mode"] = self._voice().mode
                    if mode == "art":
                        await self._save(ident, state="generating")
                        original, metadata = await self._generate(ident, text, job["orientation"])
                        image_id = await self._add_original(ident, original, metadata)
                    elif mode == "assist":
                        await self._save(ident, state="command")
                        result = await self._command(text)
                        image_id = await self._save_card(ident, result)
                    else:
                        raise HomeAssistantError("Voice mode is not configured")
                job["library_image"] = image_id
                job["state"] = "rendering"
                # No provider call remains. A journal outage must not strand
                # a saved library creation before the panel can be rendered.
                self._dirty = True
                async with self.lock:
                    await self._flush_changes()
                packed, preview, _ = await library.async_render_for_entry(image_id, self.entry)
                await self.hass.async_add_executor_job(self._write_panel, panel, packed)
                # The library image and panel are already saved. Retrying the
                # final status write must not withhold those bytes from the companion.
                self._record_state(job, "ready", "uncertain" if job.get("outcome") == "uncertain" else None)
                async with self.lock:
                    await self._flush_changes()
                if runtime.backend is not None:
                    image = library.get(image_id)
                    if image.creation and (image.creation.metadata or {}).get("kind") == "result_card":
                        # Player artwork is shared with non-admin HA users.
                        width, height = self._size(job["orientation"])
                        preview = await self.hass.async_add_executor_job(partial(
                            result_card, "Open this voice result in the private library.",
                            width=width, height=height, label="VOICE REQUEST",
                        ))
                    await self._handoff(ident, job, before, image_id=image_id, preview=preview)
                return packed
        except asyncio.CancelledError:
            raise
        except Exception as err:
            if self.jobs.get(ident) is not job:
                # A read from the old writer's snapshot cannot update the journal.
                raise HomeAssistantError("Frozen voice result unavailable") from err
            if job["state"] == "accepted":
                # No call started. Undo any unverified marker so the companion
                # can resubmit the same recording if it still owns it.
                self._dirty = True
            else:
                # Failure to save the recovery card cannot settle an earlier timeout.
                uncertain = job.get("outcome") == "uncertain" or job["state"] in {
                    "generating", "command", "forwarded",
                }
                self._record_state(job, "failed", "uncertain" if uncertain else "failed")
            async with self.lock:
                await self._flush_changes()
            raise HomeAssistantError("Voice request failed; no automatic retry") from err
        finally:
            if scheduler is not None:
                scheduler.finish_external_upload(uploaded=False, hold=False)

    @staticmethod
    def _write_panel(path: Path, data: bytes) -> None:
        temporary = path.with_suffix(".tmp")
        with temporary.open("wb") as file:
            file.write(data)
            file.flush()
            import os
            os.fsync(file.fileno())
        temporary.replace(path)

    async def _transcribe(self, pcm: bytes) -> str:
        from homeassistant.components import stt

        voice = self._voice()
        entity = stt.async_get_speech_to_text_entity(self.hass, voice.stt)
        metadata = stt.SpeechMetadata(
            language=voice.language or self.hass.config.language,
            format=stt.AudioFormats.WAV, codec=stt.AudioCodecs.PCM,
            bit_rate=stt.AudioBitRates.BITRATE_16, sample_rate=stt.AudioSampleRates.SAMPLERATE_16000,
            channel=stt.AudioChannels.CHANNEL_MONO,
        )
        if entity is None or not entity.available or not entity.check_metadata(metadata):
            raise HomeAssistantError("Select a compatible STT entity and language")

        async def chunks() -> AsyncIterator[bytes]:
            for offset in range(0, len(pcm), 4096):
                yield pcm[offset:offset + 4096]

        result = await entity.internal_async_process_audio_stream(metadata, chunks())
        if result.result != stt.SpeechResultState.SUCCESS or not result.text or not result.text.strip():
            raise HomeAssistantError("No transcript returned")
        if len(result.text) > 8000:
            raise HomeAssistantError("Transcript too long")
        return result.text.strip()

    def _size(self, orientation: str) -> tuple[int, int]:
        """The frame's wall size, turned to the request's orientation."""
        width, height = viewed_size(self.entry)
        if (orientation == "portrait") != (height > width):
            width, height = height, width
        return width, height

    async def _generate(self, ident: str, text: str, orientation: str) -> tuple[bytes, dict[str, Any]]:
        width, height = self._size(orientation)
        image, metadata = await self._manager().async_generate(
            text, width=width, height=height, task_name=f"fraimic_{ident}",
            ai_task_entity=self._voice().ai_task_entity,
        )
        return image.data, metadata

    async def _command(self, text: str) -> str:
        from homeassistant.components import conversation

        result = await conversation.async_converse(
            self.hass, text, None, Context(),
            language=self._voice().language or self.hass.config.language,
            agent_id=self._voice().agent or "homeassistant",
        )
        speech = result.response.as_dict().get("speech", {}).get("plain", {}).get("speech")
        return str(speech or "The request completed without a text response. Check Home Assistant for the result.")

    async def _save_card(self, ident: str, text: str, *, label: str = "YOU ASKED") -> str:
        job = self.jobs[ident]
        width, height = self._size(job["orientation"])
        now = dt_util.now()
        original = await self.hass.async_add_executor_job(partial(
            result_card, text, width=width, height=height, question=job.get("transcript"),
            label=label, when=f"{now:%a} {now.day} {now:%b, %H:%M}",
        ))
        return await self._add_original(ident, original, {"kind": "result_card"})

    async def _add_original(self, ident: str, original: bytes, metadata: dict[str, Any]) -> str:
        library = get_library(self.hass)
        assert library is not None
        job = self.jobs[ident]
        creation = Creation(
            account_id=f"local:{self.entry.entry_id}", upload_id=ident,
            created_at=job["created"], transcript=job.get("transcript"),
            orientation=job["orientation"], metadata={**metadata, "frame": self.entry.entry_id},
        )
        extension = {"image/jpeg": "jpg", "image/webp": "webp"}.get(str(metadata.get("mime_type")), "png")
        image = await library.async_add_image(original, f"voice-{ident}.{extension}", creation=creation)
        return image.image_id
