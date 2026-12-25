"""Real HA wiring around the companion, with fake inference providers."""

from __future__ import annotations

import asyncio
import hashlib
import io
import wave
from functools import partial
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import CoreState, HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util
from homeassistant.util.file import WriteError
from PIL import Image
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker

from custom_components.fraimic.ai_art import VoiceSettings
from custom_components.fraimic.backend_voice import (
    DATA_VOICE_DRAINS, ForwardToFraimic, VoiceJobs, pcm_from_wav,
)
from custom_components.fraimic.backend_errors import BackendUnavailable
from custom_components.fraimic.const import CONF_DELIVERY_MODE, DELIVERY_BACKEND
from custom_components.fraimic.diagnostics import async_get_config_entry_diagnostics
from custom_components.fraimic.http_api import _frame_payload, _player_payload
from custom_components.fraimic.library import get_library
from custom_components.fraimic.local_backend import (
    CONF_BACKEND_TOKEN, CONF_BACKEND_URL, CONF_VOICE_MODE, LocalBackend, async_bridge_request,
)
from custom_components.fraimic.services import async_render_and_upload
from custom_components.fraimic.temporary_overlays import TemporaryOverlays

from .conftest import setup_entry


def audio_fixture() -> bytes:
    output = io.BytesIO()
    with wave.open(output, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(16000)
        wav.writeframes(b"\0\0" * 16000)
    return output.getvalue()


def image_fixture() -> bytes:
    output = io.BytesIO()
    Image.new("RGB", (160, 120), "white").save(output, "PNG")
    return output.getvalue()


@pytest.fixture
async def backend_entry(hass: HomeAssistant, frame_client: dict[str, AsyncMock],
                        config_entry: MockConfigEntry, tmp_path: Path):
    hass.config.config_dir = str(tmp_path)
    entry = MockConfigEntry(domain=config_entry.domain, version=config_entry.version,
                            unique_id=config_entry.unique_id, data=dict(config_entry.data),
                            options={**config_entry.options, CONF_DELIVERY_MODE: DELIVERY_BACKEND,
                                     CONF_BACKEND_URL: "http://companion.example:8443",
                                     CONF_BACKEND_TOKEN: "private-fixture-bridge-token" * 2,
                                     CONF_VOICE_MODE: "art", "mode": "none"})
    with patch.object(LocalBackend, "request", new_callable=AsyncMock) as request:
        request.return_value = {"busy": False, "jobs": []}
        await setup_entry(hass, entry)
        yield entry, request


async def test_voice_creates_one_original_and_freezes_result_across_restart(
    hass: HomeAssistant, backend_entry: Any,
) -> None:
    entry, _ = backend_entry
    jobs = entry.runtime_data.backend.voice
    overlays = entry.runtime_data.temporary_overlays
    old_base = (b"\x11" * 960_000, None, "none")
    overlays.base, overlays.dirty = old_base, True
    ident, audio = "a" * 32, audio_fixture()
    original = image_fixture()
    with (
        patch.object(VoiceJobs, "_transcribe", new_callable=AsyncMock, return_value="A quiet forest") as stt,
        patch.object(VoiceJobs, "_generate", new_callable=AsyncMock, return_value=(original, {"provider": "fake", "model": "fixture", "prompt": "A quiet forest"})) as generate,
        patch.object(entry.runtime_data.client, "upload_image", new_callable=AsyncMock) as push,
    ):
        a, b = await asyncio.gather(jobs.async_process(ident, audio, "portrait"),
                                    jobs.async_process(ident, audio, "portrait"))
        assert a == b and len(a) == 960_000
        assert overlays.base is None
        await overlays._async_tick()
        stt.assert_awaited_once()
        generate.assert_awaited_once()
        push.assert_not_awaited()
        library = get_library(hass)
        assert library is not None
        created = [image for image in library.images.values() if image.creation]
        assert len(created) == 1
        assert created[0].creation is not None
        assert created[0].creation.transcript == "A quiet forest"
        assert created[0].creation.metadata is not None
        assert created[0].creation.metadata["model"] == "fixture"
        assert await hass.async_add_executor_job(library.original_path(created[0]).read_bytes) == original
        restarted = VoiceJobs(hass, entry)
        await restarted.async_setup()
        overlays.base, overlays.dirty = old_base, True
        with patch("custom_components.fraimic.backend_voice.MAX_VOICE_JOBS", 1):
            assert await restarted.async_process(ident, audio, "portrait") == a
            with pytest.raises(HomeAssistantError, match="capacity"):
                await restarted.async_process("f" * 32, audio, "portrait")
        assert overlays.base is None
        await overlays._async_tick()
        generate.assert_awaited_once()
        assert entry.runtime_data.displayed_preview is None
        assert not entry.runtime_data.scheduler.external_upload_active


async def test_frozen_voice_retry_preserves_newer_artwork_and_overlays(
    hass: HomeAssistant, backend_entry: Any,
) -> None:
    entry, request = backend_entry
    backend = entry.runtime_data.backend
    voice = backend.voice
    ident, audio = "b" * 32, audio_fixture()
    voice.jobs[ident] = {
        "state": "ready", "created": dt_util.utcnow().timestamp(),
        "hash": hashlib.sha256(audio).hexdigest(), "orientation": "portrait",
    }
    await hass.async_add_executor_job((voice.directory / f"{ident}.bin").write_bytes, b"frozen")
    await voice._save()
    backend.set_preview(ident, None, title="Voice request")

    # A restarted companion can accept other artwork before the matching finalize.
    assert (await async_render_and_upload(hass, entry, image_fixture()))["backend_queued"]
    overlays = entry.runtime_data.temporary_overlays
    await overlays.async_show([{"id": "note", "type": "text", "options": {"literal": "Lunch"}}], 1800)
    base, preview = overlays.base, backend.preview
    assert base is not None and overlays.active and preview["job"] != ident
    saved = await overlays._store.async_load()
    assert await voice.async_process(ident, audio, "portrait") == b"frozen"
    assert overlays.base is base and overlays.active
    assert await overlays._store.async_load() == saved
    assert backend.preview == preview

    art = {"job_id": preview["job"], "kind": "art", "state": "served",
           "content_hash": overlays.submitted_hash, "served_at": 20}
    report = {"job_id": ident, "kind": "voice", "state": "served", "served_at": 30}
    for picture, result in (
        (art, {**report, "state": "ready", "served_at": None}),
        (art, {**report, "served_at": 10}),
        ({**art, "state": "ready", "served_at": None}, report),
        ({**art, "job_id": "c" * 32}, report),
        ({**art, "content_hash": "other"}, report),
    ):
        request.return_value = {"jobs": [result, picture]}
        await backend.async_status()
        assert overlays.base is base and overlays.active

    # Only a later completed transfer can retire this picture's overlay base.
    request.return_value = {"jobs": [report, art]}
    await backend.async_status()
    request.assert_awaited_with("GET", "/bridge/state", job_id=preview["job"])
    assert overlays.base is None and not overlays.active
    assert not (await overlays._store.async_load())["base"]


@pytest.mark.parametrize("mode", ["art", "fraimic"])
async def test_first_voice_admission_preserves_intervening_art(
    hass: HomeAssistant, backend_entry: Any, hass_client_no_auth: Any, mode: str,
) -> None:
    entry, _ = backend_entry
    backend = entry.runtime_data.backend
    assert (await async_render_and_upload(hass, entry, image_fixture()))["backend_queued"]
    overlays = entry.runtime_data.temporary_overlays
    await overlays.async_show([{"id": "note", "type": "text", "options": {"literal": "Lunch"}}], 1800)
    preview, base = backend.preview, overlays.base
    ident = "b" * 32
    headers = {"Authorization": f"Bearer {entry.options[CONF_BACKEND_TOKEN]}",
               "X-Fraimic-Job": ident, "X-Fraimic-Orientation": "portrait", "X-Fraimic-Newer-Art": "1"}
    bridge = await hass_client_no_auth()
    with (
        patch.object(VoiceJobs, "_voice", return_value=VoiceSettings(mode=mode)),
        patch.object(VoiceJobs, "_transcribe", return_value="A quiet forest"),
        patch.object(VoiceJobs, "_generate", return_value=(image_fixture(), {})),
    ):
        reply = await bridge.post("/api/fraimic/backend/voice", headers=headers, data=audio_fixture())
        assert reply.status == (202 if mode == "fraimic" else 200)
        await reply.read()
    assert (await backend.voice.store.async_load())[ident]["preserve_art"]
    assert backend.preview is preview
    assert base is not None and overlays.base is base and overlays.active


@pytest.mark.parametrize("matches", [True, False])
async def test_voice_retry_only_preserves_a_matching_unconfirmed_preview(
    hass: HomeAssistant, backend_entry: Any, hass_client_no_auth: Any, matches: bool,
) -> None:
    entry, _ = backend_entry
    backend = entry.runtime_data.backend
    old, newer = "a" * 32, "b" * 32
    backend.set_preview(newer, image_fixture(), title="Voice request")
    candidates = ["c" * 32, newer if matches else "d" * 32]
    headers = {"Authorization": f"Bearer {entry.options[CONF_BACKEND_TOKEN]}",
               "X-Fraimic-Job": old, "X-Fraimic-Orientation": "portrait",
               "X-Fraimic-Newer-Voice": ",".join(candidates)}
    bridge = await hass_client_no_auth()
    with (
        patch.object(VoiceJobs, "_transcribe", return_value="A quiet forest"),
        patch.object(VoiceJobs, "_generate", return_value=(image_fixture(), {})),
    ):
        reply = await bridge.post("/api/fraimic/backend/voice", headers=headers, data=audio_fixture())
        assert reply.status == 200
        assert len(await reply.read()) == 960_000
    assert (await backend.voice.store.async_load())[old]["preserve_art"] is matches
    assert backend.preview["job"] == (newer if matches else old)


@pytest.mark.parametrize("error", ["overlay_superseded", "other"])
async def test_overlay_refresh_needs_explicit_transfer_evidence_without_a_poll(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, backend_entry: Any, error: str,
) -> None:
    entry, request = backend_entry
    backend = entry.runtime_data.backend
    assert (await async_render_and_upload(hass, entry, image_fixture()))["backend_queued"]
    overlays = entry.runtime_data.temporary_overlays
    preview, digest = backend.preview, overlays.submitted_hash
    backend.next_wake = int(dt_util.utcnow().timestamp() + 360)
    request.side_effect = partial(async_bridge_request, hass, backend.url, backend.token)
    aioclient_mock.post(f"{backend.url}/bridge/delivery", status=412, json={"error": error})
    note = [{"id": "note", "type": "text", "options": {"literal": "Lunch"}}]
    if error == "other":
        with pytest.raises(BackendUnavailable):
            await overlays.async_show(note, 1800)
        assert overlays.base is not None and overlays.active and overlays.dirty
        return
    result = await overlays.async_show(note, 1800)
    headers = aioclient_mock.mock_calls[-1][3]
    assert headers["X-Fraimic-Overlay-Job"] == preview["job"]
    assert headers["X-Fraimic-Overlay-Hash"] == digest
    assert not result["backend_queued"] and result["skip_reason"] == "overlay_superseded"
    assert backend.preview is preview and overlays.base is None
    assert not overlays.holds_playback and not (await overlays._store.async_load())["base"]


async def test_invalidation_while_refresh_waits_releases_playback(
    hass: HomeAssistant, backend_entry: Any,
) -> None:
    entry, _ = backend_entry
    assert (await async_render_and_upload(hass, entry, image_fixture()))["backend_queued"]
    overlays = entry.runtime_data.temporary_overlays
    async with entry.runtime_data.upload_lock:
        refresh = asyncio.create_task(overlays.async_refresh())
        await asyncio.sleep(0)
        assert overlays._refreshing and not refresh.done()
        await overlays.async_invalidate(upload_lock_held=True)
    with pytest.raises(HomeAssistantError, match="clean artwork"):
        await refresh
    assert not overlays.dirty and not overlays.holds_playback


@pytest.mark.parametrize("history", [
    "missed_preview", "legacy_pending", "legacy_rejected", "legacy_same_pixels",
])
async def test_overlay_identity_survives_interrupted_delivery(
    hass: HomeAssistant, backend_entry: Any, history: str,
) -> None:
    entry, request = backend_entry
    runtime = entry.runtime_data
    backend = runtime.backend
    backend.set_preview("a" * 32, None, title="Previous artwork")
    # Stop before the scheduler or the delayed preview write can save the new ID.
    with patch.object(backend, "async_resume_delivery"), patch.object(backend.store, "async_delay_save"):
        assert (await async_render_and_upload(hass, entry, image_fixture()))["backend_queued"]
    current, digest = backend.pending["id"], backend.pending["hash"]
    store = runtime.temporary_overlays._store
    saved = await store.async_load()
    assert (saved["submitted_job"], saved["submitted_hash"]) == (current, digest)
    rejected = history in ("legacy_rejected", "legacy_same_pixels")
    if rejected:
        await backend.async_resume_delivery()
        backend.pending["expires_at"] = 0
        data = runtime.temporary_overlays.base[0] if history == "legacy_same_pixels" else b"\x22" * 960_000
        with patch.object(backend, "request", side_effect=BackendUnavailable), pytest.raises(BackendUnavailable):
            await backend.async_deliver(data)
        assert backend.pending["id"] != current
        assert (backend.pending["hash"] == digest) == (history == "legacy_same_pixels")
    if history.startswith("legacy"):
        del saved["submitted_job"]
        await store.async_save(saved)

    runtime.backend = restored = LocalBackend(hass, entry)
    await restored.async_setup()
    assert restored.preview is not None
    assert restored.preview["job"] == (current if rejected else "a" * 32)
    runtime.temporary_overlays = overlays = TemporaryOverlays(hass, entry)
    await overlays.async_setup()
    request.return_value = {"jobs": [{"job_id": current, "kind": "art", "content_hash": digest}]}
    await restored.async_status()
    request.assert_awaited_with("GET", "/bridge/state", job_id=current)
    assert (await store.async_load())["submitted_job"] == current
    if history.startswith("legacy"):
        request.return_value = {"jobs": [], "superseded_art": {"job_id": current, "content_hash": digest}}
        await restored.async_status()
        assert overlays.base is None and not overlays.holds_playback
    else:
        assert (await overlays.async_refresh())["backend_queued"]
        delivery = next(call for call in reversed(request.await_args_list) if call.args[0] == "POST")
        assert delivery.kwargs["overlay_base"] == (current, digest)


@pytest.mark.parametrize("recovery", ["archive", "new_picture"])
async def test_missing_legacy_transfer_preserves_the_overlay_window(
    hass: HomeAssistant, backend_entry: Any, recovery: str,
) -> None:
    entry, request = backend_entry
    runtime = entry.runtime_data
    backend, overlays = runtime.backend, runtime.temporary_overlays
    assert (await async_render_and_upload(hass, entry, image_fixture()))["backend_queued"]
    backend.next_wake = int(dt_util.utcnow().timestamp() + 360)
    note = [{"id": "note", "type": "text", "options": {"literal": "Lunch"}}]
    assert (await overlays.async_show(note, 1800, refresh_interval=120))["backend_queued"]
    saved = await overlays._store.async_load()
    previous = saved.pop("submitted_job")
    await overlays._store.async_save(saved)
    # A rejected later submission replaced the pending ID. The old companion
    # had already pruned the original job before it started keeping an archive.
    backend.pending = {"id": "c" * 32, "hash": "different"}
    runtime.temporary_overlays = restored = TemporaryOverlays(hass, entry)
    await restored.async_setup()
    request.reset_mock()
    request.return_value = {"jobs": []}
    await backend.async_status()
    assert restored.base is not None and restored.active and not restored.holds_playback
    request.reset_mock()
    restored._next_refresh_at = 0
    await restored._async_tick()
    request.assert_not_awaited()
    backend.next_wake = int(dt_util.utcnow().timestamp() + 360)
    with pytest.raises(HomeAssistantError, match="verify the previous artwork"):
        await restored.async_refresh()
    request.assert_awaited_once_with("GET", "/bridge/state", job_id=previous)
    assert await restored._store.async_load() == saved

    runtime.temporary_overlays = reloaded = TemporaryOverlays(hass, entry)
    await reloaded.async_setup()
    if recovery == "archive":
        request.return_value = {"jobs": [], "archived_art": {
            "job_id": previous, "content_hash": saved["submitted_hash"],
        }}
        await backend.async_status()
        assert reloaded.submitted_job == previous
    else:
        assert (await async_render_and_upload(hass, entry, image_fixture()))["backend_queued"]
        assert reloaded.submitted_job == backend.pending["id"] != previous
    assert reloaded.holds_playback
    assert reloaded.temporary == saved["temporary"]
    assert reloaded.expires_at == saved["expires_at"] and reloaded.refresh_interval == 120


@pytest.mark.parametrize("matching", [True, False])
async def test_legacy_preview_needs_content_evidence_before_refresh(
    hass: HomeAssistant, backend_entry: Any, matching: bool,
) -> None:
    entry, request = backend_entry
    runtime = entry.runtime_data
    backend = runtime.backend
    assert (await async_render_and_upload(hass, entry, image_fixture()))["backend_queued"]
    store = runtime.temporary_overlays._store
    saved = await store.async_load()
    previous = saved.pop("submitted_job")
    await store.async_save(saved)
    # A later accepted preview can survive without its overlay record, and
    # another failed request can overwrite the delivery journal's pending ID.
    preview = previous if matching else "b" * 32
    backend.set_preview(preview, None, title="Last handoff")
    backend.pending = {"id": "c" * 32, "hash": "different"}
    runtime.temporary_overlays = overlays = TemporaryOverlays(hass, entry)
    await overlays.async_setup()
    with patch.object(backend, "request", side_effect=BackendUnavailable), pytest.raises(BackendUnavailable):
        await overlays.async_refresh(apply_settings=True)
    assert overlays.base is not None and "submitted_job" not in await store.async_load()
    request.reset_mock()
    digest = saved["submitted_hash"]
    request.return_value = {"jobs": [], "archived_art": {
        "job_id": preview, "content_hash": digest if matching else "other pixels",
    }}
    if matching:
        assert (await overlays.async_refresh())["backend_queued"]
        post = next(call for call in request.await_args_list if call.args[0] == "POST")
        assert post.kwargs["overlay_base"] == (previous, digest)
    else:
        with pytest.raises(HomeAssistantError, match="verify the previous artwork"):
            await overlays.async_refresh()
        request.assert_awaited_once_with("GET", "/bridge/state", job_id=preview)
        assert overlays.base is None and not overlays.holds_playback


@pytest.mark.parametrize("handoff", [
    "before_retry", "during_render", "unchanged", "legacy_older", "legacy_newer", "legacy_unknown",
])
async def test_rebuilding_a_saved_creation_respects_later_artwork(
    hass: HomeAssistant, backend_entry: Any, handoff: str,
) -> None:
    entry, _ = backend_entry
    backend = entry.runtime_data.backend
    overlays = entry.runtime_data.temporary_overlays
    library = get_library(hass)
    assert library is not None
    ident, audio = "f" * 32, audio_fixture()
    backend.set_preview("a" * 32, None, title="Original artwork")
    with (
        patch.object(VoiceJobs, "_transcribe", return_value="A forest") as stt,
        patch.object(VoiceJobs, "_generate", return_value=(image_fixture(), {})) as generate,
    ):
        # Interrupt after the creation is saved, before the panel is frozen.
        with patch.object(library, "async_render_for_entry", side_effect=asyncio.CancelledError):
            with pytest.raises(asyncio.CancelledError):
                await backend.voice.async_process(ident, audio, "portrait")
        if handoff.startswith("legacy_"):
            job = backend.voice.jobs[ident]
            job.pop("previous_job", None)
            await backend.voice._save()
            if handoff == "legacy_unknown":
                backend.preview.pop("at")
            else:
                backend.preview["at"] = job["created"] + (-1 if handoff == "legacy_older" else 1)
        recovered = VoiceJobs(hass, entry)
        await recovered.async_setup()
        assert recovered.jobs[ident]["state"] == "rendering"

        async def replace_art() -> None:
            assert (await async_render_and_upload(hass, entry, image_fixture()))["backend_queued"]
            await overlays.async_show([{"id": "note", "type": "text", "options": {"literal": "Lunch"}}], 1800)

        if handoff == "before_retry":
            await replace_art()
        render = library.async_render_for_entry

        async def rebuild(image_id: str, owner: Any) -> Any:
            if handoff == "during_render":
                await replace_art()
            return await render(image_id, owner)

        with patch.object(library, "async_render_for_entry", rebuild):
            packed = await asyncio.wait_for(recovered.async_process(ident, audio, "portrait"), 5)
        assert len(packed) == 960_000 and recovered.jobs[ident]["state"] == "ready"
        stt.assert_awaited_once()
        generate.assert_awaited_once()
        if handoff in {"unchanged", "legacy_older"}:
            assert backend.preview["job"] == ident
        elif handoff.startswith("legacy_"):
            assert backend.preview["job"] == "a" * 32
        else:
            assert backend.preview["job"] == backend.pending["id"]
            assert overlays.base is not None and overlays.active


async def test_uncertain_generation_is_not_repeated_after_ha_restart(
    hass: HomeAssistant, backend_entry: Any,
) -> None:
    entry, _ = backend_entry
    jobs = entry.runtime_data.backend.voice
    ident, audio = "b" * 32, audio_fixture()
    with (
        patch.object(VoiceJobs, "_transcribe", new_callable=AsyncMock, return_value="A forest"),
        patch.object(VoiceJobs, "_generate", new_callable=AsyncMock, side_effect=TimeoutError) as generate,
    ):
        with pytest.raises(HomeAssistantError):
            await jobs.async_process(ident, audio, "portrait")
        assert jobs.jobs[ident]["outcome"] == "uncertain"
        assert not entry.runtime_data.scheduler.external_upload_active
        restarted = VoiceJobs(hass, entry)
        await restarted.async_setup()
        # A same-ID reconciliation gives a result card, never a second charge.
        with patch.object(restarted, "_save_card", side_effect=OSError("disk full")), pytest.raises(HomeAssistantError):
            await restarted.async_process(ident, audio, "portrait")
        assert restarted.jobs[ident]["outcome"] == "uncertain"
        packed = await restarted.async_process(ident, audio, "portrait")
        assert len(packed) == 960_000
        generate.assert_awaited_once()


@pytest.mark.parametrize("mode,stage", [
    ("art", "transcribing"), ("art", "generating"), ("assist", "command"), ("fraimic", "forwarded"),
])
async def test_failed_voice_write_before_dispatch(
    backend_entry: Any, mode: str, stage: str,
) -> None:
    entry, _ = backend_entry
    jobs = entry.runtime_data.backend.voice
    ident, audio = "b" * 32, audio_fixture()
    overlays = entry.runtime_data.temporary_overlays
    base = (b"\x11" * 960_000, None, "none")
    overlays.base, overlays.dirty = base, True
    write = jobs.store._async_write_data

    async def fail_dispatch(data: dict) -> None:
        if data["data"][ident]["state"] in {stage, "failed"}:
            raise WriteError("disk full")
        await write(data)

    with (
        patch.object(jobs, "_voice", return_value=VoiceSettings(mode=mode)),
        patch.object(jobs, "_transcribe", return_value="A forest") as stt,
        patch.object(jobs, "_generate") as generate,
        patch.object(jobs, "_command") as command,
    ):
        with patch.object(jobs.store, "_async_write_data", fail_dispatch), pytest.raises(HomeAssistantError):
            await jobs.async_process(ident, audio, "portrait")
        await entry.runtime_data.backend.async_status()  # Storage recovered.
        if jobs._history_write is not None:
            await jobs._history_write
        saved = (await jobs.store.async_load())[ident]
        assert jobs.jobs[ident] == saved
        if mode == "fraimic":
            assert saved["state"] == "accepted"
            assert overlays.base is base and overlays.dirty
            with pytest.raises(ForwardToFraimic):
                await jobs.async_process(ident, audio, "portrait")
            assert overlays.base is None
            assert (await jobs.store.async_load())[ident]["state"] == "forwarded"
        elif stage == "transcribing":
            assert saved["state"] == "accepted"
            stt.assert_not_awaited()
            generate.return_value = (image_fixture(), {"provider": "fake"})
            result = await jobs.async_process(ident, audio, "portrait")
            assert len(result) == 960_000
            assert await jobs.async_process(ident, audio, "portrait") == result
            stt.assert_awaited_once()
            generate.assert_awaited_once()
            command.assert_not_awaited()
            return
        else:
            assert saved["state"] == saved["outcome"] == "failed"
            with pytest.raises(HomeAssistantError, match="already failed"):
                await jobs.async_process(ident, audio, "portrait")
        assert stt.await_count == (1 if stage in {"generating", "command"} else 0)
        generate.assert_not_awaited()
        command.assert_not_awaited()


@pytest.mark.parametrize("stop_at", ["transcript", "journal"])
async def test_ha_stopping_prevents_assist_dispatch(
    hass: HomeAssistant, backend_entry: Any, stop_at: str,
) -> None:
    entry, _ = backend_entry
    jobs = entry.runtime_data.backend.voice
    ident, previous = "a" * 32, hass.state
    write = jobs.store._async_write_data

    async def transcribe(pcm: bytes) -> str:
        if stop_at == "transcript":
            hass.set_state(CoreState.stopping)
        return "Turn on the light"

    async def save(data: dict) -> None:
        await write(data)
        if stop_at == "journal" and data["data"][ident]["state"] == "command":
            hass.set_state(CoreState.stopping)

    try:
        with (
            patch.object(jobs.store, "_async_write_data", save),
            patch.object(jobs, "_voice", return_value=VoiceSettings(mode="assist")),
            patch.object(jobs, "_transcribe", side_effect=transcribe),
            patch.object(jobs, "_command", return_value="Done") as command,
            pytest.raises(HomeAssistantError),
        ):
            await jobs.async_process(ident, audio_fixture(), "portrait")
        command.assert_not_awaited()
        assert jobs.jobs[ident]["outcome"] == "failed"
    finally:
        hass.set_state(previous)


@pytest.mark.parametrize("stage", ["accepted", "command", "forwarded"])
async def test_terminal_report_during_journal_write_blocks_dispatch(
    backend_entry: Any, stage: str,
) -> None:
    entry, request = backend_entry
    backend = entry.runtime_data.backend
    jobs = backend.voice
    ident = "a" * 32
    write = jobs.store._async_write_data

    async def report_during_save(data: dict) -> None:
        await write(data)
        record = data["data"][ident]
        if record["state"] == stage and "transfer" not in record:
            request.return_value = {"jobs": [{"job_id": ident, "state": "uncertain"}]}
            await backend.async_status()
            request.return_value = {"jobs": []}
            await backend.async_status()

    mode = "fraimic" if stage == "forwarded" else "assist"
    with (
        patch.object(jobs.store, "_async_write_data", report_during_save),
        patch.object(jobs, "_voice", return_value=VoiceSettings(mode=mode)),
        patch.object(jobs, "_transcribe", return_value="Turn on the light") as stt,
        patch.object(jobs, "_command") as command,
        pytest.raises(HomeAssistantError),
    ):
        await asyncio.wait_for(jobs.async_process(ident, audio_fixture(), "portrait"), 3)
    assert stt.await_count == (1 if stage == "command" else 0)
    command.assert_not_awaited()
    assert backend.job_status(ident)["state"] == "uncertain"


async def test_shutdown_after_transcription_write_restores_accepted(
    hass: HomeAssistant, backend_entry: Any,
) -> None:
    entry, _ = backend_entry
    jobs = entry.runtime_data.backend.voice
    ident = "c" * 32
    committed = asyncio.Event()
    write = jobs._write

    async def signal_commit(key: str | None, changes: dict, cancelled: asyncio.Event) -> None:
        if changes.get("state") == "transcribing":
            await asyncio.sleep(0)  # The worker must be waiting for this task.
        await write(key, changes, cancelled)
        if changes.get("state") == "transcribing":
            committed.set()

    with (
        patch.object(jobs, "_write", signal_commit),
        patch.object(jobs, "_transcribe") as transcribe,
    ):
        request = asyncio.create_task(jobs.async_process(ident, audio_fixture(), "portrait"))
        async with asyncio.timeout(3):
            await committed.wait()
        assert jobs.jobs[ident]["state"] == "transcribing"
        await jobs.async_shutdown()
        with pytest.raises(asyncio.CancelledError):
            await request
        transcribe.assert_not_awaited()
    restarted = VoiceJobs(hass, entry)
    await restarted.async_setup()
    assert restarted.jobs[ident]["state"] == "accepted"


async def test_failed_transcription_is_saved_when_shutdown_holds_lock(
    backend_entry: Any,
) -> None:
    entry, _ = backend_entry
    jobs = entry.runtime_data.backend.voice
    ident = "a" * 32
    started, release, failed = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def transcribe(pcm: bytes) -> str:
        started.set()
        await release.wait()
        failed.set()
        raise HomeAssistantError("No transcript")

    with patch.object(jobs, "_transcribe", side_effect=transcribe):
        request = asyncio.create_task(jobs.async_process(ident, audio_fixture(), "portrait"))
        await started.wait()
        async with jobs._write_lock:
            shutdown = asyncio.create_task(jobs.async_shutdown())
            await asyncio.sleep(0)
            assert jobs.closed and jobs.lock.locked()
            release.set()
            await failed.wait()
        await shutdown
        with pytest.raises(asyncio.CancelledError):
            await request
    saved = (await jobs.store.async_load())[ident]
    assert saved["state"] == saved["outcome"] == "failed"


@pytest.mark.parametrize("blocked,stored_state", [
    ({"rendering"}, "ready"), ({"ready"}, "rendering"),
    ({"rendering", "ready"}, "generating"), ({"failed"}, "ready"),
])
async def test_voice_completion_survives_failed_journal_write_and_reload(
    hass: HomeAssistant, backend_entry: Any, blocked: set[str], stored_state: str,
) -> None:
    entry, _ = backend_entry
    jobs = entry.runtime_data.backend.voice
    ident, audio = "f" * 32, audio_fixture()
    write = jobs.store._async_write_data

    async def block_completion(data: dict) -> None:
        if data["data"][ident]["state"] in blocked:
            raise WriteError("disk full")
        await write(data)

    with (
        patch.object(VoiceJobs, "_transcribe", return_value="A forest") as stt,
        patch.object(VoiceJobs, "_generate", return_value=(image_fixture(), {"provider": "fake"})) as generate,
    ):
        with patch.object(jobs.store, "_async_write_data", block_completion):
            if "failed" in blocked:
                # The result is on disk when the last handoff step fails.
                with (
                    patch.object(entry.runtime_data.temporary_overlays, "async_invalidate",
                                 side_effect=HomeAssistantError("Storage unavailable")),
                    pytest.raises(HomeAssistantError),
                ):
                    await jobs.async_process(ident, audio, "portrait")
            else:
                assert len(await jobs.async_process(ident, audio, "portrait")) == 960_000
            assert (await jobs.store.async_load())[ident]["state"] == stored_state
            await jobs.async_shutdown()

        restarted = VoiceJobs(hass, entry)
        await restarted.async_setup()
        journal = await restarted.store.async_load()
        assert journal is not None
        saved = journal[ident]
        assert saved["state"] == ("failed" if "failed" in blocked else "ready")
        assert saved["library_image"] == jobs.jobs[ident]["library_image"]
        if "failed" in blocked:
            assert saved["outcome"] == "failed"
        assert len(await restarted.async_process(ident, audio, "portrait")) == 960_000
        assert "outcome" not in restarted.jobs[ident]
        stt.assert_awaited_once()
        generate.assert_awaited_once()


async def test_voice_hold_prevents_queue_send_and_releases_on_failure(
    hass: HomeAssistant, backend_entry: Any,
) -> None:
    entry, _ = backend_entry
    jobs = entry.runtime_data.backend.voice
    started, release = asyncio.Event(), asyncio.Event()
    overlays = entry.runtime_data.temporary_overlays
    old_base = (b"\x11" * 960_000, None, "none")
    overlays.base = old_base

    async def stt(pcm: bytes) -> str:
        started.set()
        await release.wait()
        raise HomeAssistantError("No transcript")

    with patch.object(VoiceJobs, "_transcribe", side_effect=stt):
        task = asyncio.create_task(jobs.async_process("c" * 32, audio_fixture(), "portrait"))
        await started.wait()
        assert entry.runtime_data.scheduler.external_upload_active
        with patch("custom_components.fraimic.scheduler.async_show_screen", new_callable=AsyncMock) as show:
            await entry.runtime_data.scheduler._async_rotate(force=True)
            show.assert_not_awaited()
        release.set()
        with pytest.raises(HomeAssistantError):
            await task
    assert not entry.runtime_data.scheduler.external_upload_active
    assert overlays.base == old_base


@pytest.mark.parametrize("interrupted", ["refresh_save", "dequeue"])
async def test_migrating_composition_survives_interrupted_handoff(
    hass: HomeAssistant, backend_entry: Any, interrupted: str,
) -> None:
    entry, request = backend_entry
    runtime = entry.runtime_data
    overlays, queue = runtime.temporary_overlays, runtime.send_queue
    clean, composed = b"\x11" * 960_000, b"\x22" * 960_000
    digest = hashlib.sha256(composed).hexdigest()
    await overlays.async_accept((clean, image_fixture(), "none"), None, "LAN", True, overlays.signature(), digest)
    await queue._async_queue(composed, None, "none", "LAN", digest, "manual")
    queue.shutdown()
    request.reset_mock()
    if interrupted == "refresh_save":
        # Store logs WriteError and returns normally.
        with (
            patch.object(overlays._store, "_async_write_data", side_effect=WriteError("full")),
            pytest.raises(BackendUnavailable),
        ):
            await queue.async_setup()
    else:
        with (
            patch.object(queue, "_async_clear", side_effect=asyncio.CancelledError),
            pytest.raises(asyncio.CancelledError),
        ):
            await queue.async_setup()
    assert (await queue._store.async_load())["pending"]
    runtime.temporary_overlays = restored = TemporaryOverlays(hass, entry)
    await restored.async_setup()
    await queue.async_setup()
    posts = [call for call in request.await_args_list if call.args[0] == "POST"]
    assert len(posts) == (2 if interrupted == "refresh_save" else 1)
    assert all(call.kwargs["data"] == clean for call in posts)
    assert {call.kwargs["job_id"] for call in posts} == {restored.submitted_job}
    assert queue.pending is None and (await queue._store.async_load())["pending"] is None
    saved = await restored._store.async_load()
    assert saved is not None
    assert saved["dirty"] and saved["submitted_job"] == restored.submitted_job
    assert saved["submitted_hash"] == hashlib.sha256(clean).hexdigest()


async def test_migrated_backend_delivery_holds_overdue_playback_after_startup(
    hass: HomeAssistant, backend_entry: Any,
) -> None:
    from custom_components.fraimic.render.schema import SCREEN_SCHEMA, screen_from_dict

    entry, request = backend_entry
    scheduler = entry.runtime_data.scheduler
    screen = screen_from_dict(SCREEN_SCHEMA({
        "name": "Next picture", "kind": "picture", "library_image": "next",
    }), "next")
    await scheduler.async_add_to_queue(screen)
    await scheduler.async_set_enabled(True, rotate=False)
    queue = entry.runtime_data.send_queue
    await queue._async_queue(b"\x11" * 960_000, None, "none", "Manual picture", "manual", "manual")
    request.reset_mock()
    with (
        patch("custom_components.fraimic.async_register_panel"),
        patch("custom_components.fraimic._async_warm_catalogs"),
        patch("custom_components.fraimic.async_start_sweep", return_value=lambda: None),
        patch("custom_components.fraimic.scheduler.async_show_screen", new_callable=AsyncMock) as show,
    ):
        assert await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()
        runtime = entry.runtime_data
        assert runtime.send_queue.pending is None
        assert runtime.scheduler._hold_until > dt_util.utcnow()
        assert not runtime.backend.acceptance_pending
        await runtime.scheduler._async_tick()
        show.assert_not_awaited()
    deliveries = [call for call in request.await_args_list if call.args[:2] == ("POST", "/bridge/delivery")]
    assert len(deliveries) == 1
    assert entry.runtime_data.displayed_preview is None
    assert entry.runtime_data.power.last_hash is None


async def test_backend_acceptance_survives_restart_before_scheduler_is_ready(
    hass: HomeAssistant, backend_entry: Any,
) -> None:
    entry, request = backend_entry
    scheduler = entry.runtime_data.scheduler
    entry.runtime_data.scheduler = None
    try:
        await entry.runtime_data.backend.async_deliver(b"\x11" * 960_000)
        restarted = LocalBackend(hass, entry)
        await restarted.async_setup()
        assert restarted.acceptance_pending
        entry.runtime_data.backend = restarted
    finally:
        entry.runtime_data.scheduler = scheduler
    request.reset_mock()
    await restarted.async_status()
    assert scheduler._hold_until > dt_util.utcnow()
    assert not restarted.acceptance_pending
    assert not any(call.args[:2] == ("POST", "/bridge/delivery") for call in request.await_args_list)
    restored = LocalBackend(hass, entry)
    await restored.async_setup()
    assert not restored.acceptance_pending


async def test_pull_delivery_never_pushes_or_confirms_display(
    hass: HomeAssistant, backend_entry: Any,
) -> None:
    entry, request = backend_entry
    with patch.object(entry.runtime_data.client, "upload_image", new_callable=AsyncMock) as push:
        result = await async_render_and_upload(hass, entry, image_fixture())
        assert result["backend_queued"] is True
        assert result["uploaded"] is result["displayed"] is False
        push.assert_not_awaited()
        assert entry.runtime_data.displayed_preview is None
        assert entry.runtime_data.power.last_hash is None
    calls = request.await_args_list
    assert any(call.args[:2] == ("POST", "/bridge/delivery") for call in calls)
    assert any(call.args[:2] == ("PUT", "/bridge/schedule") for call in calls)


@pytest.mark.parametrize("first_expiry,retry_expiry", [(None, None), (7200, 7200), (7200, 10800)])
async def test_ambiguous_delivery_reuses_persisted_identity(
    hass: HomeAssistant, backend_entry: Any, first_expiry: int | None, retry_expiry: int | None,
) -> None:
    entry, request = backend_entry
    backend = entry.runtime_data.backend
    request.side_effect = [HomeAssistantError("connection lost"), {}, {}]
    now = int(dt_util.utcnow().timestamp())
    with pytest.raises(HomeAssistantError):
        await backend.async_deliver(b"\x11" * 960_000,
                                    expires_at=now + first_expiry if first_expiry is not None else None)
    ident = backend.pending["id"]
    restarted = LocalBackend(hass, entry)
    await restarted.async_setup()
    await restarted.async_deliver(b"\x11" * 960_000,
                                  expires_at=now + retry_expiry if retry_expiry is not None else None)
    assert restarted.pending is not None
    assert restarted.pending["id"] == ident
    deliveries = [call for call in request.await_args_list if call.args[:2] == ("POST", "/bridge/delivery")]
    assert deliveries[-1].kwargs["job_id"] == ident


@pytest.mark.parametrize("accepted_expiry,requested_expiry,new_identity", [
    (-60, None, True),
    (7200, None, False),
    (7200, 7200.9, False),
    (7200, 10800, True),
    (7200, 3600, True),
])
async def test_accepted_delivery_identity_tracks_expiry_after_restart(
    hass: HomeAssistant, backend_entry: Any, accepted_expiry: int,
    requested_expiry: float | None, new_identity: bool,
) -> None:
    entry, request = backend_entry
    backend = entry.runtime_data.backend
    now = int(dt_util.utcnow().timestamp())
    request.return_value = {"expires_at": now + accepted_expiry}
    await backend.async_deliver(b"\x11" * 960_000)
    ident = backend.pending["id"]
    restarted = LocalBackend(hass, entry)
    await restarted.async_setup()
    await restarted.async_deliver(b"\x11" * 960_000,
                                  expires_at=now + requested_expiry if requested_expiry is not None else None)
    assert restarted.pending is not None
    assert (restarted.pending["id"] != ident) is new_identity
    deliveries = [call for call in request.await_args_list if call.args[:2] == ("POST", "/bridge/delivery")]
    assert deliveries[-1].kwargs["job_id"] == restarted.pending["id"]


async def test_diagnostics_redact_backend_credential(hass: HomeAssistant, backend_entry: Any) -> None:
    import json
    entry, _ = backend_entry
    dumped = json.dumps(await async_get_config_entry_diagnostics(hass, entry))
    assert entry.options[CONF_BACKEND_TOKEN] not in dumped
    assert entry.options[CONF_BACKEND_URL] not in dumped


async def test_voice_rejects_changed_content_and_invalid_wav(backend_entry: Any) -> None:
    entry, _ = backend_entry
    jobs = entry.runtime_data.backend.voice
    audio = audio_fixture()
    with pytest.raises(ValueError):
        await jobs.async_process("d" * 32, audio[:-2], "portrait")
    assert not jobs.jobs
    jobs.jobs["d" * 32] = {"hash": hashlib.sha256(audio).hexdigest(), "orientation": "portrait",
                           "state": "accepted", "created": 9_999_999_999}
    with pytest.raises(HomeAssistantError):
        await jobs.async_process("d" * 32, audio, "landscape")
    assert len(pcm_from_wav(audio)) == 32000


async def test_voice_cleanup_expires_results_once_and_retires_tombstones(
    hass: HomeAssistant, backend_entry: Any,
) -> None:
    import time

    entry, _ = backend_entry
    jobs = entry.runtime_data.backend.voice
    ident = "d" * 32
    panel = jobs.directory / f"{ident}.bin"
    await hass.async_add_executor_job(panel.write_bytes, b"result")
    jobs.jobs[ident] = {
        "state": "ready", "created": time.time() - 2 * 86400,
        "hash": "digest", "orientation": "portrait", "transcript": "private",
    }
    await jobs._save()
    with patch.object(jobs, "_save", wraps=jobs._save) as save:
        with patch.object(Path, "unlink", side_effect=PermissionError("read only")):
            await jobs._cleanup()
        assert await hass.async_add_executor_job(panel.exists)
        assert jobs.jobs[ident]["state"] == "expired"
        assert "transcript" not in jobs.jobs[ident]
        await jobs._cleanup()  # Retry the failed deletion.
        assert not await hass.async_add_executor_job(panel.exists)
        await jobs._cleanup()
        assert save.await_count == 2
        assert (await jobs.store.async_load())[ident]["state"] == "expired"
        jobs.jobs[ident]["created"] -= 7 * 86400
        await jobs._cleanup()
        assert not jobs.jobs
        assert save.await_count == 3


async def test_failed_voice_cleanup_allows_frame_setup_and_frozen_result(
    hass: HomeAssistant, backend_entry: Any,
) -> None:
    entry, _ = backend_entry
    jobs = entry.runtime_data.backend.voice
    old, ready, audio = "a" * 32, "b" * 32, audio_fixture()
    now = dt_util.utcnow().timestamp()
    job = {"state": "ready", "hash": hashlib.sha256(audio).hexdigest(), "orientation": "portrait"}
    jobs.jobs = {old: {**job, "created": now - 2 * 86400}, ready: {**job, "created": now}}
    await hass.async_add_executor_job((jobs.directory / f"{ready}.bin").write_bytes, b"frozen")
    await jobs._save()
    write = Store._async_write_data

    async def fail_voice_writes(store: Store, data: dict) -> None:
        if store.key == jobs.store.key:
            raise WriteError("disk full")
        await write(store, data)

    with (
        patch.object(Store, "_async_write_data", fail_voice_writes),
        patch("custom_components.fraimic.async_register_panel"),
        patch("custom_components.fraimic._async_warm_catalogs"),
        patch("custom_components.fraimic.async_start_sweep", return_value=lambda: None),
        patch.object(VoiceJobs, "_transcribe") as stt,
    ):
        assert await hass.config_entries.async_reload(entry.entry_id)
        backend = entry.runtime_data.backend
        assert await backend.voice.async_process(ready, audio, "portrait") == b"frozen"
        with pytest.raises(HomeAssistantError, match="expired"):
            await backend.voice.async_process(old, audio, "portrait")
        with pytest.raises(HomeAssistantError, match="voice journal"):
            await backend.voice.async_process("c" * 32, audio, "portrait")
        stt.assert_not_awaited()
        assert (await backend.voice.store.async_load())[old]["state"] == "ready"
    await backend.async_status()
    await backend.voice._history_write
    assert (await backend.voice.store.async_load())[old]["state"] == "expired"


async def test_failed_schedule_survives_restart_and_retries(hass: HomeAssistant, backend_entry: Any) -> None:
    import time
    entry, request = backend_entry
    backend = entry.runtime_data.backend
    request.side_effect = BackendUnavailable("offline")
    deadline = int(time.time() + 7200)
    with pytest.raises(BackendUnavailable):
        await backend.async_schedule(deadline)
    restarted = LocalBackend(hass, entry)
    await restarted.async_setup()
    assert restarted.schedule_pending and restarted.next_wake == deadline
    request.side_effect = None
    request.return_value = {"busy": False, "jobs": []}
    await restarted.async_status()
    assert not restarted.schedule_pending
    assert request.await_args_list[-2].kwargs["payload"] == {"next_image_utc": deadline}


async def test_bridge_auth_is_narrow_and_management_remains_authenticated(
    backend_entry: Any, hass_client_no_auth: Any,
) -> None:
    entry, _ = backend_entry
    client = await hass_client_no_auth()
    headers = {"X-Fraimic-Job": "f" * 32, "X-Fraimic-Orientation": "portrait"}
    assert (await client.post("/api/fraimic/backend/voice", headers=headers, data=audio_fixture())).status == 401
    headers["Authorization"] = f"Bearer {entry.options[CONF_BACKEND_TOKEN]}"
    assert (await client.get("/api/fraimic/library", headers=headers)).status == 401
    with patch.object(VoiceJobs, "async_process", new_callable=AsyncMock, return_value=b"\x11" * 960_000) as voice:
        reply = await client.post("/api/fraimic/backend/voice", headers=headers, data=audio_fixture())
        assert reply.status == 200
        assert len(await reply.read()) == 960_000
        voice.assert_awaited_once()


async def test_bridge_rejects_non_utf8_authorization(backend_entry: Any, hass: HomeAssistant) -> None:
    from unittest.mock import Mock

    from aiohttp import web
    from homeassistant.components.http import KEY_HASS
    from custom_components.fraimic.local_backend import BackendVoiceView

    request = Mock(
        spec=web.Request,
        headers={"Authorization": "Bearer \udcff"}, app={KEY_HASS: hass},
    )
    with pytest.raises(web.HTTPUnauthorized):
        await BackendVoiceView().post(request)


async def test_backend_contact_updates_battery_without_claiming_lan_awake(backend_entry: Any) -> None:
    import time
    entry, _ = backend_entry
    coordinator = entry.runtime_data.coordinator
    coordinator.last_update_success = False
    coordinator.async_backend_contact({"last_seen": time.time(), "battery_percent": 24})
    assert coordinator.data["battery"]["percent"] == 24
    assert coordinator.device_reachable
    assert not coordinator.last_update_success


@pytest.mark.parametrize("method", ["refresh", "sleep", "restart"])
async def test_backend_owns_lan_redraw_and_power_commands(backend_entry: Any, method: str) -> None:
    from custom_components.fraimic.api import FraimicApiError
    entry, _ = backend_entry
    with pytest.raises(FraimicApiError, match="backend owns delivery"):
        await getattr(entry.runtime_data.client, method)()


async def test_handoff_shows_waiting_then_served_without_confirming(
    hass: HomeAssistant, backend_entry: Any,
) -> None:
    entry, request = backend_entry
    backend = entry.runtime_data.backend
    jobs: list[dict[str, Any]] = []

    async def bridge(method: str, path: str, **kwargs: Any) -> dict[str, Any]:
        if path == "/bridge/delivery":
            job = {"job_id": kwargs["job_id"], "state": "ready", "created_at": 1.0, "served_at": None}
            jobs[:] = [job]
            return dict(job)
        if path == "/bridge/state":
            return {"busy": False, "jobs": [dict(job) for job in jobs], "device": {}}
        return {}

    request.side_effect = bridge
    await backend.async_deliver(b"\x11" * 960_000, title="Sunflowers", preview_png=b"png")
    # The one-job delivery reply must not replace the cached state's shape.
    assert backend.status["jobs"][0]["job_id"] == backend.preview["job"]
    assert backend.summary() == "waiting"
    player = _player_payload(hass, entry)
    assert player["preview"]["title"] == "Sunflowers"
    assert player["preview"]["status"] == "waiting"
    assert player["preview"]["next_wake"] is not None
    assert entry.runtime_data.displayed_preview is None

    jobs[0].update(state="served", served_at=dt_util.utcnow().timestamp())
    await backend.async_status()
    assert backend.summary() == "served"
    assert _player_payload(hass, entry)["preview"]["status"] == "served"
    assert entry.runtime_data.displayed_preview is None

    request.side_effect = BackendUnavailable("down")
    with pytest.raises(BackendUnavailable):
        await backend.async_status()
    assert backend.summary() == "offline"


async def test_only_a_missed_wake_makes_a_sleeping_frame_unreachable(
    hass: HomeAssistant, backend_entry: Any,
) -> None:
    entry, _ = backend_entry
    backend, coordinator = entry.runtime_data.backend, entry.runtime_data.coordinator
    coordinator.frame_online = False
    now = dt_util.utcnow().timestamp()
    backend.last_due, backend.next_wake = None, int(now + 3600)
    assert _frame_payload(hass, entry)["unreachable"] is False

    backend.last_due = int(now - 3600)
    coordinator._last_seen = now - 7200
    frame = _frame_payload(hass, entry)
    assert frame["unreachable"] is True
    assert frame["missed_wake"] is not None
    assert frame["delivery"] == DELIVERY_BACKEND

    coordinator.async_backend_contact({"last_seen": now - 3500})
    assert _frame_payload(hass, entry)["unreachable"] is False


async def test_status_view_lists_voice_requests_without_tombstones(
    hass: HomeAssistant, backend_entry: Any, hass_client: Any,
) -> None:
    entry, request = backend_entry
    jobs = entry.runtime_data.backend.voice
    with (
        patch.object(VoiceJobs, "_transcribe", new_callable=AsyncMock, return_value="A quiet forest"),
        patch.object(VoiceJobs, "_generate", new_callable=AsyncMock,
                     return_value=(image_fixture(), {"provider": "fake", "style": "Woodcut", "cost": 0.04})),
    ):
        await jobs.async_process("c" * 32, audio_fixture(), "portrait")
    jobs.jobs["d" * 32] = {"created": 1.0, "state": "expired", "hash": "x", "orientation": "portrait"}
    # A voice result becomes the player's handed-off picture.
    assert entry.runtime_data.backend.preview["job"] == "c" * 32
    assert entry.runtime_data.backend.preview["title"] == "Voice request"

    client = await hass_client()
    reply = await client.get(f"/api/fraimic/backend/status/{entry.entry_id}")
    assert reply.status == 200
    body = await reply.json()
    assert body["summary"] == "idle"
    assert [(r["id"], r["status"], r["mode"], r["transcript"], r["style"], r["cost"])
            for r in body["requests"]] == [("c" * 32, "unknown", "art", "A quiet forest", "Woodcut", 0.04)]

    backend = entry.runtime_data.backend
    transfer = {"job_id": "c" * 32, "state": "ready", "served_at": None}
    for state, expected in [("uploaded", "working"), ("processing", "working"),
                            ("ready", "ready"), ("failed", "unavailable"), ("served", "served")]:
        transfer["state"] = state
        if state == "served":
            transfer["served_at"] = jobs.jobs["c" * 32]["created"]
        request.return_value = {"jobs": [dict(transfer)]}
        await backend.async_status()
        if state in {"failed", "served"}:
            # The companion returns only its latest eight jobs.
            request.return_value = {"jobs": [{"job_id": str(i)} for i in range(8)]}
            await backend.async_status()
        reply = await client.get(f"/api/fraimic/backend/status/{entry.entry_id}")
        record = (await reply.json())["requests"][0]
        assert record["status"] == expected
        assert (record["served_at"] is not None) == (state == "served")
        if state == "ready":
            # With the companion offline the last successful snapshot can age out.
            backend.status["jobs"][0]["expires_at"] = 1.0
            reply = await client.get(f"/api/fraimic/backend/status/{entry.entry_id}")
            assert (await reply.json())["requests"][0]["status"] == "unavailable"

    # History ages out even when no new request triggers voice-job cleanup.
    cutoff_time = jobs.jobs["c" * 32]["created"] + 86400
    with patch("custom_components.fraimic.local_backend.time.time", return_value=cutoff_time):
        reply = await client.get(f"/api/fraimic/backend/status/{entry.entry_id}")
        assert [r["id"] for r in (await reply.json())["requests"]] == ["c" * 32]
    with patch("custom_components.fraimic.local_backend.time.time", return_value=cutoff_time + 1):
        reply = await client.get(f"/api/fraimic/backend/status/{entry.entry_id}")
        assert (await reply.json())["requests"] == []
    assert jobs.jobs["c" * 32]["transcript"] == "A quiet forest"


async def test_overlapping_polls_save_new_outcomes_without_waiting_for_another_poll(
    backend_entry: Any,
) -> None:
    entry, request = backend_entry
    backend = entry.runtime_data.backend
    voice = backend.voice
    first, second, now = "a" * 32, "b" * 32, dt_util.utcnow().timestamp()
    for ident in (first, second):
        voice.jobs[ident] = {
            "state": "ready", "created": now, "hash": "digest", "orientation": "portrait",
        }
    write = voice.store._async_write_data
    started, release = asyncio.Event(), asyncio.Event()

    async def stall(data: dict) -> None:
        started.set()
        await release.wait()
        await write(data)

    with patch.object(voice.store, "_async_write_data", stall):
        try:
            request.return_value = {"jobs": [{"job_id": first, "state": "served", "served_at": now}]}
            await asyncio.wait_for(backend.async_status(), 2)
            await asyncio.wait_for(started.wait(), 2)
            request.return_value = {"jobs": [{"job_id": second, "state": "failed"}]}
            await asyncio.wait_for(backend.async_status(), 2)
        finally:
            release.set()
        await asyncio.wait_for(voice._history_write, 2)
    saved = await voice.store.async_load()
    assert saved[first]["transfer"]["served_at"] == now
    assert saved[second]["transfer"]["state"] == "failed"


async def test_stalled_voice_write_defers_only_voice_during_reload(
    hass: HomeAssistant, backend_entry: Any, hass_client: Any,
) -> None:
    entry, request = backend_entry
    backend = entry.runtime_data.backend
    voice = backend.voice
    client = await hass_client()
    url = f"/api/fraimic/backend/status/{entry.entry_id}"
    ident, other, now = "e" * 32, "f" * 32, dt_util.utcnow().timestamp()
    for key in (ident, other):
        voice.jobs[key] = {
            "state": "ready", "created": now, "hash": "digest", "orientation": "portrait",
        }
    frozen, audio = "c" * 32, audio_fixture()
    voice.jobs[frozen] = {
        "state": "ready", "created": now, "hash": hashlib.sha256(audio).hexdigest(),
        "orientation": "portrait",
    }
    await hass.async_add_executor_job((voice.directory / f"{frozen}.bin").write_bytes, b"frozen")
    await voice._save()
    started, release = asyncio.Event(), asyncio.Event()
    write = voice.store._async_write_data

    async def stall(data: dict) -> None:
        started.set()
        await release.wait()
        await write(data)

    with (
        patch.object(voice.store, "_async_write_data", stall),
        patch("custom_components.fraimic.backend_voice.SHUTDOWN_TIMEOUT", 0.01),
        patch("custom_components.fraimic.async_register_panel"),
        patch("custom_components.fraimic._async_warm_catalogs"),
        patch("custom_components.fraimic.async_start_sweep", return_value=lambda: None),
    ):
        request.return_value = {"jobs": [{"job_id": ident, "state": "served", "served_at": now}]}
        poll = entry.async_create_background_task(hass, backend.async_status(), "test-voice-poll")
        try:
            await asyncio.wait_for(started.wait(), 2)
            assert (await asyncio.wait_for(poll, 2))["jobs"][0]["served_at"] == now
            request.return_value = {"jobs": []}
            scheduler = entry.runtime_data.scheduler
            with patch.object(scheduler, "_async_rotate") as rotate:
                async with voice.lock:
                    await asyncio.wait_for(scheduler._async_tick(), 2)
                rotate.assert_awaited_once_with(force=False)
            assert backend.job_status(ident)["served_at"] == now
            with patch.object(VoiceJobs, "_open") as open_journal:
                assert await asyncio.wait_for(hass.config_entries.async_reload(entry.entry_id), 2)
                drain = hass.data[entry.domain][DATA_VOICE_DRAINS][entry.entry_id].task
                assert voice.closed and not drain.done()
                assert (await (await client.get(url)).json())["voice_recovering"]
                interim = entry.runtime_data.backend
                with pytest.raises(HomeAssistantError, match="recovering"):
                    await interim.voice.async_process("a" * 32, audio, "portrait")
                with pytest.raises(HomeAssistantError):
                    await interim.voice.async_process(frozen, audio, "landscape")
                with pytest.raises(HomeAssistantError):
                    await interim.voice.async_process(frozen, audio[:-1] + b"1", "portrait")
                assert await interim.voice.async_process(frozen, audio, "portrait") == b"frozen"
                request.return_value = {"jobs": [{"job_id": other, "kind": "voice", "state": "failed"}]}
                scheduler = entry.runtime_data.scheduler
                with patch.object(scheduler, "_async_rotate") as rotate:
                    await asyncio.wait_for(scheduler._async_tick(), 2)
                    rotate.assert_awaited_once_with(force=False)
                request.return_value = {"jobs": []}
                assert await asyncio.wait_for(hass.config_entries.async_reload(entry.entry_id), 2)
                assert interim.voice.closed and not drain.done()
                assert hass.data[entry.domain][DATA_VOICE_DRAINS][entry.entry_id].task is drain
                replacement = entry.runtime_data.backend.voice
                assert await replacement.async_process(frozen, audio, "portrait") == b"frozen"
                with patch("custom_components.fraimic.backend_voice.time.time", return_value=now + 86401):
                    with pytest.raises(HomeAssistantError):
                        await replacement.async_process(frozen, audio, "portrait")
                open_journal.assert_not_awaited()
        finally:
            release.set()
            await asyncio.gather(poll, return_exceptions=True)
        await asyncio.wait_for(asyncio.shield(drain), 2)
        replacement = entry.runtime_data.backend.voice
        await asyncio.wait_for(replacement._opening, 2)
        assert not (await (await client.get(url)).json())["voice_recovering"]
        saved = await replacement.store.async_load()
        assert saved[ident]["transfer"]["served_at"] == now
        assert saved[other]["transfer"]["state"] == "failed"


@pytest.mark.parametrize("already_seen", [False, True])
async def test_voice_recovery_pauses_before_or_after_admission(
    hass: HomeAssistant, backend_entry: Any, hass_client_no_auth: Any,
    already_seen: bool,
) -> None:
    entry, _ = backend_entry
    voice = entry.runtime_data.backend.voice
    client = await hass_client_no_auth()
    known, audio = "a" * 32, audio_fixture()
    voice.jobs[known] = {
        "state": "accepted", "created": dt_util.utcnow().timestamp(),
        "hash": hashlib.sha256(audio).hexdigest(), "orientation": "portrait",
    }
    voice.jobs["c" * 32] = {**voice.jobs[known], "state": "failed"}
    voice.jobs["d" * 32] = {**voice.jobs[known], "transfer": {"state": "cancelled"}}
    await voice._save()
    headers = {"Authorization": f"Bearer {entry.options[CONF_BACKEND_TOKEN]}",
               "X-Fraimic-Job": known, "X-Fraimic-Orientation": "portrait"}
    url = "/api/fraimic/backend/voice"
    with (
        patch("custom_components.fraimic.backend_voice.SHUTDOWN_TIMEOUT", 0.01),
        patch("custom_components.fraimic.async_register_panel"),
        patch("custom_components.fraimic._async_warm_catalogs"),
        patch("custom_components.fraimic.async_start_sweep", return_value=lambda: None),
        patch.object(VoiceJobs, "_voice", return_value=VoiceSettings(mode="fraimic")),
        patch.object(VoiceJobs, "_transcribe") as stt,
    ):
        async with voice._write_lock:
            assert await hass.config_entries.async_reload(entry.entry_id)
            replacement = entry.runtime_data.backend.voice
            assert not replacement.ready
            for changed, data in (
                ({"X-Fraimic-Job": "c" * 32}, audio),
                ({"X-Fraimic-Job": "d" * 32}, audio),
                ({"X-Fraimic-Orientation": "landscape"}, audio),
                ({}, audio[:-1] + b"1"),
            ):
                refused = await client.post(url, headers={**headers, **changed}, data=data)
                assert refused.status == 503
                assert "X-Fraimic-Voice" not in refused.headers
            # The companion may have restarted just before its first POST to HA.
            ident = known if already_seen else "b" * 32
            headers["X-Fraimic-Job"] = ident
            waiting = await client.post(url, headers=headers, data=audio)
            assert waiting.status == 409
            assert waiting.headers["X-Fraimic-Voice"] == "recovering"
            assert "X-Fraimic-Forward" not in waiting.headers
            assert not replacement.jobs
        await asyncio.wait_for(replacement._opening, 2)
        resumed = await client.post(url, headers=headers, data=audio)
        assert resumed.status == 202
        assert resumed.headers["X-Fraimic-Forward"] == "fraimic"
        assert (await replacement.store.async_load())[ident]["state"] == "forwarded"
        stt.assert_not_awaited()


@pytest.mark.parametrize("retry_setup", [False, True])
async def test_voice_outcome_survives_write_errors_during_reload(
    hass: HomeAssistant, backend_entry: Any, retry_setup: bool,
) -> None:
    entry, request = backend_entry
    backend = entry.runtime_data.backend
    ident, now = "e" * 32, dt_util.utcnow().timestamp()
    backend.voice.jobs[ident] = {
        "state": "ready", "created": now, "hash": "digest", "orientation": "portrait",
    }
    await backend.voice._save()
    write = Store._async_write_data

    async def fail_voice_writes(store: Store, data: dict) -> None:
        if store.key == backend.voice.store.key:
            raise WriteError("disk full")
        await write(store, data)

    with (
        patch("custom_components.fraimic.async_register_panel"),
        patch("custom_components.fraimic._async_warm_catalogs"),
        patch("custom_components.fraimic.async_start_sweep", return_value=lambda: None),
    ):
        with patch.object(Store, "_async_write_data", fail_voice_writes):
            request.return_value = {"jobs": [{"job_id": ident, "state": "served", "served_at": now}]}
            await backend.async_status()
            request.return_value = {"jobs": []}
            if retry_setup:
                # A queued delivery can fail after the replacement opens the journal.
                await entry.runtime_data.send_queue._async_queue(
                    b"\x11" * 960_000, None, "none", "Picture", "manual", "manual",
                )
                request.side_effect = BackendUnavailable("offline")
                assert not await hass.config_entries.async_reload(entry.entry_id)
                assert entry.state is ConfigEntryState.SETUP_RETRY
                assert entry.runtime_data.backend.voice.closed
                request.side_effect = None
            else:
                assert await hass.config_entries.async_reload(entry.entry_id)
                assert entry.runtime_data.backend.job_status(ident)["served_at"] == now
        assert await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()
    replacement = entry.runtime_data.backend
    assert replacement.job_status(ident)["served_at"] == now
    assert (await replacement.voice.store.async_load())[ident]["transfer"]["served_at"] == now


@pytest.mark.parametrize("state,expected", [
    ("expired", "expired"), ("cancelled", "unavailable"),
    ("failed", "unavailable"), ("uncertain", "unavailable"),
])
async def test_terminal_handoff_does_not_promise_another_delivery(
    hass: HomeAssistant, backend_entry: Any, state: str, expected: str,
) -> None:
    entry, _ = backend_entry
    backend = entry.runtime_data.backend
    backend.set_preview("job", b"png", title="Snapshot")
    backend.next_wake = int(dt_util.utcnow().timestamp() + 3600)
    backend.status = {"jobs": [{"job_id": "job", "state": state, "served_at": None}]}
    preview = _player_payload(hass, entry)["preview"]
    assert preview["status"] == expected
    assert preview["next_wake"] is None
    # An expired asset does not erase the history of a completed transfer.
    backend.status["jobs"][0]["served_at"] = dt_util.utcnow().timestamp()
    assert _player_payload(hass, entry)["preview"]["status"] == "served"


@pytest.mark.parametrize("pending", ["acceptance_pending", "schedule_pending"])
@pytest.mark.parametrize("online", [None, True])
async def test_retry_failure_updates_companion_health(
    backend_entry: Any, pending: str, online: bool | None,
) -> None:
    entry, request = backend_entry
    backend = entry.runtime_data.backend
    setattr(backend, pending, True)
    backend.online, backend.checked_at = online, 1.0
    request.side_effect = BackendUnavailable("down")
    with pytest.raises(BackendUnavailable):
        await backend.async_status()
    assert backend.online is False
    assert backend.checked_at > 1.0
    assert backend.summary() == "offline"
    assert getattr(backend, pending) is True
    request.side_effect = None
    request.return_value = {"jobs": [], "device": {}}
    await backend.async_status()
    assert backend.online is True
    assert getattr(backend, pending) is False


async def test_short_intervals_preserve_missed_wake_until_frame_contact(
    hass: HomeAssistant, backend_entry: Any,
) -> None:
    entry, _ = backend_entry
    backend, coordinator = entry.runtime_data.backend, entry.runtime_data.coordinator
    due = int(dt_util.utcnow().timestamp() - 3600)
    coordinator._last_seen = due - 3600
    backend.next_wake = due
    for minutes in (0, 5, 10, 15, 20):
        now = due + minutes * 60
        with patch("custom_components.fraimic.local_backend.time.time", return_value=now):
            await backend.async_schedule(now + 300)
            assert backend.last_due == due
            assert backend.missed_wake(coordinator.last_seen) == (due if minutes >= 15 else None)
    restarted = LocalBackend(hass, entry)
    await restarted.async_setup()
    assert restarted.last_due == due
    coordinator.async_backend_contact({"last_seen": due + 1200})
    with patch("custom_components.fraimic.local_backend.time.time", return_value=due + 1200):
        assert restarted.missed_wake(coordinator.last_seen) is None
        await restarted.async_schedule(due + 1800)
        assert restarted.last_due is None
    # Contact for the old wake must not acknowledge a later wake.
    with patch("custom_components.fraimic.local_backend.time.time", return_value=due + 2700):
        assert restarted.missed_wake(coordinator.last_seen) == due + 1800


async def test_voice_card_preview_keeps_request_private(
    hass: HomeAssistant, backend_entry: Any,
) -> None:
    from custom_components.fraimic.ai_art import VoiceSettings
    from custom_components.fraimic.render.card import result_card

    entry, _ = backend_entry
    backend = entry.runtime_data.backend
    with (
        patch.object(VoiceJobs, "_voice", return_value=VoiceSettings(mode="assist")),
        patch.object(VoiceJobs, "_transcribe", new_callable=AsyncMock, return_value="My private question"),
        patch.object(VoiceJobs, "_command", new_callable=AsyncMock, return_value="My private answer"),
        patch("custom_components.fraimic.backend_voice.result_card", wraps=result_card) as card,
    ):
        packed = await backend.voice.async_process("e" * 32, audio_fixture(), "portrait")
    private, shared = card.call_args_list
    assert private.args == ("My private answer",)
    assert private.kwargs["question"] == "My private question"
    assert shared.args == ("Open this voice result in the private library.",)
    assert shared.kwargs.get("question") is None
    assert backend.preview_png == await hass.async_add_executor_job(
        lambda: result_card(*shared.args, **shared.kwargs)
    )
    assert _player_payload(hass, entry)["preview"]["title"] == "Voice request"
    library = get_library(hass)
    assert library is not None
    image = library.get(backend.voice.jobs["e" * 32]["library_image"])
    original = await hass.async_add_executor_job(library.original_path(image).read_bytes)
    assert original != backend.preview_png
    assert (await library.async_render_for_entry(image.image_id, entry))[0] == packed


async def test_cancelled_forward_cannot_publish_a_late_authorization(
    hass: HomeAssistant, backend_entry: Any,
) -> None:
    entry, _ = backend_entry
    jobs = entry.runtime_data.backend.voice
    ident, audio = "e" * 32, audio_fixture()
    started, release = asyncio.Event(), asyncio.Event()
    write = jobs.store._async_write_data

    async def stall_forward(data: dict) -> None:
        if data["data"][ident]["state"] == "forwarded":
            started.set()
            await release.wait()
        await write(data)

    with (
        patch.object(VoiceJobs, "_voice", return_value=VoiceSettings(mode="fraimic")),
        patch.object(jobs.store, "_async_write_data", stall_forward),
    ):
        request = asyncio.create_task(jobs.async_process(ident, audio, "portrait"))
        try:
            await asyncio.wait_for(started.wait(), 2)
            request.cancel()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(request, 2)
        finally:
            release.set()
        await jobs.async_shutdown()
        restarted = VoiceJobs(hass, entry)
        await restarted.async_setup()
        assert restarted.jobs[ident]["state"] == "accepted"
        assert (await async_render_and_upload(hass, entry, image_fixture()))["backend_queued"]
        overlays = entry.runtime_data.temporary_overlays
        base = overlays.base
        with pytest.raises(ForwardToFraimic):
            await restarted.async_process(ident, audio, "portrait")
        assert base is not None and overlays.base is base


@pytest.mark.parametrize("read_only", [False, True])
async def test_unverified_forward_is_retryable_after_reload(
    hass: HomeAssistant, backend_entry: Any, read_only: bool,
) -> None:
    entry, _ = backend_entry
    jobs = entry.runtime_data.backend.voice
    ident, audio = "f" * 32, audio_fixture()
    load = jobs.store.async_load

    async def fail_verification() -> dict:
        saved = await load()
        if saved[ident]["state"] == "forwarded":
            if read_only:
                jobs.store.make_read_only()
            raise OSError("Verification unavailable")
        return saved

    with patch.object(VoiceJobs, "_voice", return_value=VoiceSettings(mode="fraimic")):
        with (
            patch.object(jobs.store, "async_load", fail_verification),
            patch.object(entry.runtime_data.temporary_overlays, "async_invalidate") as invalidate,
            pytest.raises(OSError, match="Verification unavailable"),
        ):
            await jobs.async_process(ident, audio, "portrait")
        invalidate.assert_not_awaited()
        assert (await load())[ident]["state"] == ("forwarded" if read_only else "accepted")
        await jobs.async_shutdown()
        restarted = VoiceJobs(hass, entry)
        await restarted.async_setup()
        assert restarted.jobs[ident]["state"] == "accepted"
        assert "mode" not in restarted.jobs[ident]  # The panel must not claim the recording was sent.
        with pytest.raises(ForwardToFraimic):
            await restarted.async_process(ident, audio, "portrait")


@pytest.mark.parametrize("read_only", [False, True])
async def test_fraimic_voice_mode_keeps_job_retryable_if_overlay_invalidation_fails(
    hass: HomeAssistant, backend_entry: Any, read_only: bool,
) -> None:
    entry, _ = backend_entry
    jobs = entry.runtime_data.backend.voice
    ident, audio = "f" * 32, audio_fixture()

    async def refuse(*, upload_lock_held: bool) -> None:
        assert upload_lock_held and entry.runtime_data.upload_lock.locked()
        if read_only:
            jobs.store.make_read_only()  # The rollback write fails too.
        raise HomeAssistantError("Storage unavailable")

    with patch.object(VoiceJobs, "_voice", return_value=VoiceSettings(mode="fraimic")):
        with (
            patch.object(entry.runtime_data.temporary_overlays, "async_invalidate", side_effect=refuse),
            pytest.raises(HomeAssistantError, match="Storage unavailable"),
        ):
            await jobs.async_process(ident, audio, "portrait")
        assert jobs.jobs[ident]["state"] == "accepted"
        if read_only:
            assert (await jobs.store.async_load())[ident]["state"] == "forwarded"
            await jobs.async_shutdown()
            jobs = VoiceJobs(hass, entry)
            await jobs.async_setup()
        with pytest.raises(ForwardToFraimic):
            await jobs.async_process(ident, audio, "portrait")
        assert jobs.jobs[ident]["state"] == "forwarded"


async def test_failed_forward_write_keeps_terminal_report_after_reload(
    hass: HomeAssistant, backend_entry: Any, hass_client_no_auth: Any, hass_client: Any,
) -> None:
    entry, request = backend_entry
    backend = entry.runtime_data.backend
    ident = "b" * 32
    bridge = await hass_client_no_auth()
    headers = {"Authorization": f"Bearer {entry.options[CONF_BACKEND_TOKEN]}",
               "X-Fraimic-Job": ident, "X-Fraimic-Orientation": "portrait"}
    store = backend.voice.store
    write = store._async_write_data

    async def fail_after_acceptance(data: dict) -> None:
        job = data["data"][ident]
        if job["state"] != "accepted":
            raise OSError("volume offline")
        if "transfer" in job:
            raise WriteError("disk full")
        await write(data)

    with (
        patch.object(VoiceJobs, "_voice", return_value=VoiceSettings(mode="fraimic")),
        patch.object(store, "_async_write_data", fail_after_acceptance),
        patch("custom_components.fraimic.async_register_panel"),
        patch("custom_components.fraimic._async_warm_catalogs"),
        patch("custom_components.fraimic.async_start_sweep", return_value=lambda: None),
    ):
        url = "/api/fraimic/backend/voice"
        response = await bridge.post(url, headers=headers, data=audio_fixture())
        assert response.status == 503
        assert await response.text() == "voice_job_failed"
        assert (await store.async_load())[ident]["state"] == "accepted"
        request.return_value = {"jobs": [{"job_id": ident, "state": "uncertain"}]}
        await backend.async_status()
        request.return_value = {"jobs": []}
        assert await hass.config_entries.async_reload(entry.entry_id)
        status = await (await hass_client()).get(f"/api/fraimic/backend/status/{entry.entry_id}")
        assert (await status.json())["requests"][0]["status"] == "uncertain"
        assert (await bridge.post(url, headers=headers, data=audio_fixture())).status == 503


async def test_fraimic_voice_mode_forwards_once_and_never_repeats(
    backend_entry: Any, hass_client_no_auth: Any, hass_client: Any,
) -> None:
    entry, _ = backend_entry
    overlays = entry.runtime_data.temporary_overlays
    overlays.base, overlays.dirty = (b"\x11" * 960_000, None, "none"), True
    bridge = await hass_client_no_auth()
    headers = {"Authorization": f"Bearer {entry.options[CONF_BACKEND_TOKEN]}",
               "X-Fraimic-Job": "a" * 32, "X-Fraimic-Orientation": "portrait"}
    with (
        patch.object(VoiceJobs, "_voice", return_value=VoiceSettings(mode="fraimic")),
        patch.object(VoiceJobs, "_transcribe", new_callable=AsyncMock) as transcribe,
        patch.object(entry.runtime_data.client, "upload_image", new_callable=AsyncMock) as push,
    ):
        reply = await bridge.post("/api/fraimic/backend/voice", headers=headers, data=audio_fixture())
        assert reply.status == 202
        assert reply.headers["X-Fraimic-Forward"] == "fraimic"
        assert overlays.base is None
        await overlays._async_tick()
        push.assert_not_called()
        status = await (await hass_client()).get(f"/api/fraimic/backend/status/{entry.entry_id}")
        assert [(r["status"], r["mode"]) for r in (await status.json())["requests"]] == [("forwarded", "fraimic")]
        # A repeat after a companion restart gets the "may have finished" card.
        reply = await bridge.post("/api/fraimic/backend/voice", headers=headers, data=audio_fixture())
        assert reply.status == 200
        assert len(await reply.read()) == 960_000
        transcribe.assert_not_awaited()
    assert entry.runtime_data.backend.voice.jobs["a" * 32]["outcome"] == "uncertain"
