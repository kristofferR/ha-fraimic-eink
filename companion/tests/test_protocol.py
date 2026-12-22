"""Exercise the actual HTTP boundary with synthetic audio and exact panel bytes."""

import asyncio
import io
import threading
import wave
from dataclasses import replace
from pathlib import Path
from unittest.mock import AsyncMock, patch

import aiohttp
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer, make_mocked_request

from fraimic_backend.model import Device, Job, MAX_AUDIO, MAX_PANEL_ATTEMPTS, validate_wav
from fraimic_backend.server import Backend, create_app, create_bridge_app

DEVICE = Device("large", "fixture-device-key", "fixture-user", "bridge-secret-" * 4,
                "http://127.0.0.1:8123", "315")
IDENTITY = {"device_key": DEVICE.device_key, "user_id": DEVICE.user_id}
AUTH = {"Authorization": f"Bearer {DEVICE.bridge_token}"}
PANEL = b"\x12" * 2_304_000


def wav():
    output = io.BytesIO()
    with wave.open(output, "wb") as audio:
        audio.setnchannels(1)
        audio.setsampwidth(2)
        audio.setframerate(16000)
        audio.writeframes(b"\0\0" * 16000)
    return output.getvalue()


@pytest.fixture
async def service(tmp_path):
    now = [1_800_000_000.0]
    calls = []

    async def voice(device, job):
        calls.append(job.id)
        return PANEL

    backend = Backend([DEVICE], "https://frame.example", tmp_path / "state.sqlite3",
                      process_voice=voice, clock=lambda: now[0])
    async with TestClient(TestServer(create_app(backend, include_bridge=True))) as client:
        yield backend, client, now, calls


async def presign(client):
    reply = await client.post("/api/v1/upload/audio/presign", json=IDENTITY)
    assert reply.status == 200, await reply.text()
    assert "Transfer-Encoding" not in reply.headers
    body = await reply.json()
    assert body["fields"] == {}
    assert len(body["key"]) <= 255
    return body


async def upload(client, signed, content=None):
    form = aiohttp.FormData()
    form.add_field("file", wav() if content is None else content,
                   filename="recording.wav", content_type="audio/wav")
    path = "/audio/" + signed["url"].rsplit("/", 1)[-1]
    return await client.post(path, data=form)


async def finalize(client, signed, **overrides):
    return await client.post("/api/v1/upload/audio/finalize", json={
        **IDENTITY, "key": signed["key"], "orientation": "landscape", **overrides,
    })


async def test_stock_voice_round_trip_headers_exact_bytes_and_retry(service):
    backend, client, now, calls = service
    signed = await presign(client)
    reply = await upload(client, signed)
    assert reply.status == 200
    assert reply.headers["Content-Length"] == "0"
    assert await reply.read() == b""
    assert (await upload(client, signed)).status == 200
    first, second = await asyncio.gather(finalize(client, signed), finalize(client, signed))
    assert first.status == second.status == 200
    first_body = await first.read()
    assert int(first.headers["Content-Length"]) == len(first_body) < 4096
    assert "Transfer-Encoding" not in first.headers
    assert first_body == await second.read()
    assert calls == [signed["key"]]
    assert backend.jobs[signed["key"]].audio == b""
    asset_path = "/panel/" + (await first.json())["presigned_url"].rsplit("/", 1)[-1]
    for _ in range(2):
        asset = await client.get(asset_path)
        assert asset.status == 200
        assert asset.headers["Content-Length"] == "2304000"
        assert asset.headers["Content-Type"] == "application/octet-stream"
        assert "Transfer-Encoding" not in asset.headers
        assert await asset.read() == PANEL
    state = await (await client.get("/bridge/state", headers=AUTH)).json()
    assert state["jobs"][0]["state"] == "served"
    assert state["jobs"][0]["confirmed_on_panel"] is False
    assert state["busy"] is True
    now[0] += 91
    assert (await (await client.get("/bridge/state", headers=AUTH)).json())["busy"] is False


async def test_state_includes_late_voice_and_preview_outside_recent_jobs(service):
    backend, client, now, _ = service
    voice = await presign(client)
    assert (await upload(client, voice)).status == 200
    recording = backend.jobs[voice["key"]]
    recording.orientation = "landscape"  # Retained for a matching finalize.
    now[0] += 1
    art = "a" * 32
    headers = {**AUTH, "X-Fraimic-Job": art}
    assert (await client.post("/bridge/delivery", headers=headers, data=PANEL)).status == 200
    assert await (await client.get(f"/panel/{backend.jobs[art].asset_ticket}")).read() == PANEL
    now[0] += DEVICE.settle + 1
    recent = []
    for _ in range(8):
        key = (await presign(client))["key"]
        assert (await client.post("/bridge/cancel", headers=AUTH, json={"job_id": key})).status == 200
        recent.append(key)

    assert (await finalize(client, voice)).status == 200
    before = await (await client.get("/bridge/state", headers=headers)).json()
    assert [j["job_id"] for j in before["jobs"]] == [art, *recent]
    assert await (await client.get(f"/panel/{recording.asset_ticket}")).read() == PANEL
    backend.telemetry[DEVICE.id] = {
        "last_seen": now[0], "battery_percent": 80,
        **{key: "\U0001f30d" * 64 for key in ("current_version", "orientation", "is_periodic_poll")},
    }
    reply = await client.get("/bridge/state", headers=headers)
    assert reply.status == 200 and len(await reply.read()) <= 4095
    state = await reply.json()
    assert state["device"] == {"last_seen": now[0], "battery_percent": 80}
    reports = {j["job_id"]: j for j in state["jobs"]}
    assert set(reports) == {recording.id, art, *recent}
    assert reports[recording.id]["served_at"] > reports[art]["served_at"]
    assert reports[art]["content_hash"] == backend.jobs[art].content_hash


@pytest.mark.parametrize("art_served,voice_served", [(True, True), (True, False), (False, True)])
async def test_overlay_refresh_checks_transfer_order_before_accepting_art(service, art_served, voice_served):
    backend, client, now, _ = service
    voice = await presign(client)
    assert (await upload(client, voice)).status == 200
    recording = backend.jobs[voice["key"]]
    recording.orientation = "landscape"
    if art_served:
        now[0] += 1
    art = "a" * 32
    headers = {**AUTH, "X-Fraimic-Job": art}
    assert (await client.post("/bridge/delivery", headers=headers, data=PANEL)).status == 200
    base = backend.jobs[art]
    if art_served:
        assert await (await client.get(f"/panel/{base.asset_ticket}")).read() == PANEL
    now[0] += DEVICE.settle + 1
    assert (await finalize(client, voice)).status == 200
    if not art_served:
        # Equal timestamps give no evidence that the recording supersedes this art.
        assert base.created == recording.created and base.state == "ready"
    if voice_served:
        assert await (await client.get(f"/panel/{recording.asset_ticket}")).read() == PANEL
    now[0] += 181

    # No status poll between the download and a refresh of the old picture.
    update = {**AUTH, "X-Fraimic-Job": "b" * 32}
    overlay = {**update, "X-Fraimic-Overlay-Job": art, "X-Fraimic-Overlay-Hash": base.content_hash}
    reply = await client.post("/bridge/delivery", headers=overlay, data=PANEL)
    if art_served and voice_served:
        assert reply.status == 412 and (await reply.json())["error"] == "overlay_superseded"
        assert "b" * 32 not in backend.jobs
        assert (await client.post("/bridge/delivery", headers=update, data=PANEL)).status == 200
    else:
        assert reply.status == 200


@pytest.mark.parametrize("voice_later", [True, False])
async def test_overlay_transfer_order_survives_cleanup_and_restart(tmp_path, voice_later):
    path = tmp_path / "state.sqlite3"
    now = 1_800_000_000
    backend = Backend([DEVICE], "https://frame.example", path, clock=lambda: now)
    art, digest = "a" * 32, "c" * 64
    # HA was offline for two days. Old jobs can be pruned in any order.
    at = now - 2 * 86400
    await asyncio.to_thread(backend.store.load)
    for job in (
        Job(art, DEVICE.id, "art", "served", at - 300, at + 180, served_at=at, content_hash=digest),
        Job("v", DEVICE.id, "voice", "served", at - 500, at + 300,
            served_at=at + (100 if voice_later else -100)),
        Job("older", DEVICE.id, "art", "served", at - 800, at - 200, served_at=at - 400),
        Job("other", "second", "voice", "served", at, at + 400, served_at=at + 200),
    ):
        await asyncio.to_thread(backend.store.save, job)
    async with TestClient(TestServer(create_app(backend))) as _:
        assert not backend.jobs
    restarted = Backend([DEVICE], "https://frame.example", path, clock=lambda: now)
    async with TestClient(TestServer(create_app(restarted, include_bridge=True))) as client:
        headers = {**AUTH, "X-Fraimic-Job": art}
        state = await (await client.get("/bridge/state", headers=headers)).json()
        assert state["jobs"] == []
        expected = {"job_id": art, "content_hash": digest} if voice_later else None
        assert state.get("superseded_art") == expected
        assert state.get("archived_art") == (None if voice_later else {"job_id": art, "content_hash": digest})
        other = await (await client.get("/bridge/state", headers={**AUTH, "X-Fraimic-Job": "d" * 32})).json()
        assert "archived_art" not in other and "superseded_art" not in other
        update = {**AUTH, "X-Fraimic-Job": "b" * 32,
                  "X-Fraimic-Overlay-Job": art, "X-Fraimic-Overlay-Hash": digest}
        mismatch = {**update, "X-Fraimic-Overlay-Hash": "e" * 64}
        assert (await client.post("/bridge/delivery", headers=mismatch, data=PANEL)).status == 409
        reply = await client.post("/bridge/delivery", headers=update, data=PANEL)
        assert reply.status == (412 if voice_later else 200)


@pytest.mark.parametrize("field,value", [("device_key", "wrong"), ("user_id", "wrong"), ("user_id", None)])
async def test_identity_is_bound_to_enrolled_user(service, field, value):
    _, client, _, _ = service
    reply = await client.post("/api/v1/upload/audio/presign", json={**IDENTITY, field: value})
    assert reply.status == 401


async def test_tickets_purposes_upload_order_and_conflicting_replays(service):
    _, client, _, calls = service
    signed = await presign(client)
    assert (await finalize(client, signed)).status == 409
    ticket = signed["url"].rsplit("/", 1)[-1]
    assert (await client.get(f"/panel/{ticket}")).status == 404
    assert (await client.get("/panel/no-ticket")).status == 404
    assert (await upload(client, signed, b"invalid")).status == 400
    assert (await upload(client, signed, wav()[:-2])).status == 400
    assert (await upload(client, signed)).status == 200
    changed = bytearray(wav())
    changed[-1] = 1
    assert (await upload(client, signed, bytes(changed))).status == 409
    assert (await finalize(client, signed, orientation="bad")).status == 400
    assert (await finalize(client, signed)).status == 200
    assert (await finalize(client, signed, orientation="portrait")).status == 409
    assert len(calls) == 1


async def test_expiry_cancellation_cleanup_and_busy_release(service):
    backend, client, now, calls = service
    signed = await presign(client)
    assert (await upload(client, signed)).status == 200
    assert (await client.post("/api/v1/upload/audio/presign", json=IDENTITY)).status == 409
    now[0] += 601
    assert (await finalize(client, signed)).status == 410
    job = backend.jobs[signed["key"]]
    assert not job.audio and not job.asset
    signed = await presign(client)
    cancelled = await client.post("/bridge/cancel", headers=AUTH, json={"job_id": signed["key"]})
    assert cancelled.status == 200
    assert (await upload(client, signed)).status == 410
    assert not calls
    await presign(client)


async def test_expiry_keeps_ticket_gone_when_journal_stalls(service, monkeypatch):
    backend, frame, now, calls = service
    art = "e" * 32
    headers = {**AUTH, "X-Fraimic-Job": art, "X-Fraimic-Expires": str(int(now[0] + 600))}
    assert (await frame.post("/bridge/delivery", headers=headers, data=PANEL)).status == 200
    signed = await presign(frame)
    assert (await upload(frame, signed)).status == 200
    ident = signed["key"]
    now[0] = backend.jobs[ident].expires
    save = backend.store.save
    release = threading.Event()
    cleared = threading.Event()

    def stall(record):
        # Both payloads must be released before the first write starts.
        if all(not job.audio and not job.asset for job in backend.jobs.values()):
            cleared.set()
        assert release.wait(5)
        save(record)

    with monkeypatch.context() as patch:
        patch.setattr("fraimic_backend.server.TRANSFER_TIMEOUT", 0.05)
        patch.setattr(backend.store, "save", stall)
        try:
            reply = await asyncio.wait_for(finalize(frame, signed), 1)
            assert reply.status == 410 and (await reply.json())["error"] == "expired"
            assert cleared.is_set() and not calls and backend._pending_saves == {art, ident}
            assert all(job.state == "expired" for job in backend.jobs.values())
        finally:
            release.set()
    await backend._expire()
    assert not backend._pending_saves
    persisted = (await asyncio.to_thread(backend.store.load))[0]
    assert persisted.keys() == {art, ident}
    assert all(job.state == "expired" and not job.audio and not job.asset for job in persisted.values())


async def test_wake_and_settings_preserved_on_idle_and_ready_polls(service):
    backend, client, now, _ = service
    backend.devices[DEVICE.id] = replace(DEVICE, settings={
        "voiceRecordingEnabled": True, "keepAwakeEnabled": False,
        "autoUpdateEnabled": True, "chargingLedEnabled": False,
    }, email_verified=True)
    wake = int(now[0] + 3600)
    assert (await client.put("/bridge/schedule", headers=AUTH, json={"next_image_utc": wake})).status == 200
    path = f"/api/v1/upload/check/{DEVICE.device_key}?display_type=315&orientation=portrait&is_periodic_poll=false&current_version=0.2.29&battery_pct=80&wifi_ssid=private&include_account=true"
    idle = await (await client.get(path)).json()
    assert idle["next_image_utc"] == wake
    assert idle["firmware"] is None and not idle["has_new_upload"]
    assert idle["device_settings"]["autoUpdateEnabled"] is True
    assert idle["account"] == {"email_verified": True}
    assert (await client.post("/bridge/delivery", headers={**AUTH, "X-Fraimic-Job": "a" * 32}, data=PANEL)).status == 200
    ready = await (await client.get(path)).json()
    assert ready["has_new_upload"] and ready["next_image_utc"] == wake
    assert ready["firmware"] is None
    # No second offer while the first may already be downloading or recording.
    assert not (await (await client.get(path)).json())["has_new_upload"]
    assert (await client.get(path.replace("315", "133"))).status == 409


async def test_voice_holds_scheduler_and_scheduled_offer_holds_voice(service):
    backend, client, now, _ = service
    signed = await presign(client)
    assert (await client.post("/bridge/delivery", headers={**AUTH, "X-Fraimic-Job": "a" * 32}, data=PANEL)).status == 409
    await client.post("/bridge/cancel", headers=AUTH, json={"job_id": signed["key"]})
    assert (await client.post("/bridge/delivery", headers={**AUTH, "X-Fraimic-Job": "a" * 32}, data=PANEL)).status == 200
    await client.get(f"/api/v1/upload/check/{DEVICE.device_key}")
    assert (await client.post("/api/v1/upload/audio/presign", json=IDENTITY)).status == 409
    now[0] += 181
    await presign(client)
    assert not (await (await client.get(f"/api/v1/upload/check/{DEVICE.device_key}")).json())["has_new_upload"]


@pytest.mark.parametrize(("succeeds", "offered"), [(True, False), (False, False), (True, True)])
async def test_voice_supersedes_unoffered_art_only_after_success(service, succeeds, offered):
    backend, client, now, _ = service
    ident = "a" * 32
    assert (await client.post(
        "/bridge/delivery", headers={**AUTH, "X-Fraimic-Job": ident}, data=PANEL,
    )).status == 200
    poll_path = f"/api/v1/upload/check/{DEVICE.device_key}"
    if offered:
        assert (await (await client.get(poll_path)).json())["has_new_upload"]
    now[0] += 181
    if not succeeds:
        async def fail(device, job):
            raise TimeoutError("possibly billed")

        backend.process_voice = fail
    signed = await presign(client)
    await upload(client, signed)
    assert backend.jobs[ident].state == "ready"
    final = await finalize(client, signed)
    if succeeds:
        assert final.status == 200
        path = "/panel/" + (await final.json())["presigned_url"].rsplit("/", 1)[-1]
        assert await (await client.get(path)).read() == PANEL
        now[0] += DEVICE.settle + 1
    else:
        assert final.status == 503
    superseded = succeeds and not offered
    persisted, _, _ = await asyncio.to_thread(backend.store.load)
    assert persisted[ident].state == ("cancelled" if superseded else "ready")
    assert persisted[ident].asset == (b"" if superseded else PANEL)
    assert (await (await client.get(poll_path)).json())["has_new_upload"] is not superseded


@pytest.mark.parametrize("restart", [False, True])
async def test_voice_result_survives_art_cancellation_journal_failure(service, monkeypatch, restart):
    backend, client, now, calls = service
    ident = "a" * 32
    assert (await client.post(
        "/bridge/delivery", headers={**AUTH, "X-Fraimic-Job": ident}, data=PANEL,
    )).status == 200
    now[0] += 181
    signed = await presign(client)
    assert (await upload(client, signed)).status == 200
    save = backend.store.save

    def fail_cancellation(job):
        if job.id == ident and job.state == "cancelled":
            raise OSError("journal unavailable")
        save(job)

    monkeypatch.setattr(backend.store, "save", fail_cancellation)
    first = await finalize(client, signed)
    assert first.status == 200
    persisted, _, _ = await asyncio.to_thread(backend.store.load)
    assert persisted[signed["key"]].state == "ready"
    assert persisted[signed["key"]].asset == PANEL
    assert backend.jobs[ident].state == "cancelled"
    assert persisted[ident].state == "ready"
    if restart:
        # Simulate losing in-memory cancellation state before the next retry.
        backend.jobs = persisted
        backend._pending_saves.clear()
    second = await finalize(client, signed)
    assert second.status == 200
    assert await first.read() == await second.read()
    path = "/panel/" + (await second.json())["presigned_url"].rsplit("/", 1)[-1]
    assert await (await client.get(path)).read() == PANEL
    assert calls == [signed["key"]]
    now[0] += DEVICE.settle + 1
    poll_path = f"/api/v1/upload/check/{DEVICE.device_key}"
    assert not (await (await client.get(poll_path)).json())["has_new_upload"]
    monkeypatch.setattr(backend.store, "save", save)
    assert not (await (await client.get(poll_path)).json())["has_new_upload"]
    persisted, _, _ = await asyncio.to_thread(backend.store.load)
    assert persisted[ident].state == "cancelled"
    assert persisted[ident].asset == b""


async def test_private_bridge_and_unsupported_routes_fail_closed(service):
    _, client, _, _ = service
    for token in ("", DEVICE.device_key, "owner-ha-token"):
        assert (await client.get("/bridge/state", headers={"Authorization": f"Bearer {token}"})).status == 401
    for path in ("/api/v1/account/setup", "/api/v1/upload/global/315/test", "/api/services", "/firmware"):
        assert (await client.post(path, json={})).status == 404
    assert (await client.put(f"/api/v1/albums/{DEVICE.device_key}", json={})).status == 405
    duplicate = '{"device_key":"fixture-device-key","user_id":"fixture-user","USER_ID":"other"}'
    assert (await client.post("/api/v1/upload/audio/presign", data=duplicate)).status == 400


@pytest.mark.parametrize("wake", [True, "1800003600", 0, -1, 1.5])
async def test_invalid_schedule(service, wake):
    _, client, _, _ = service
    assert (await client.put("/bridge/schedule", headers=AUTH, json={"next_image_utc": wake})).status == 400


async def test_size_and_palette_limits(service):
    _, client, _, _ = service
    headers = {**AUTH, "X-Fraimic-Job": "b" * 32}
    for data in (b"short", b"\x44" * len(PANEL)):
        assert (await client.post("/bridge/delivery", headers=headers, data=data)).status == 400
    signed = await presign(client)
    assert (await upload(client, signed, b"x" * (MAX_AUDIO + 16384))).status == 413


async def test_durable_restart_assets_wake_and_idempotent_delivery(tmp_path):
    path = tmp_path / "state.sqlite3"
    backend = Backend([DEVICE], "https://frame.example", path)
    headers = {**AUTH, "X-Fraimic-Job": "a" * 32}
    async with TestClient(TestServer(create_app(backend, include_bridge=True))) as client:
        assert (await client.post("/bridge/delivery", headers=headers, data=PANEL)).status == 200
        wake = int(backend.clock() + 3600)
        await client.put("/bridge/schedule", headers=AUTH, json={"next_image_utc": wake})
        ticket = backend.jobs["a" * 32].asset_ticket
    restarted = Backend([DEVICE], "https://frame.example", path)
    async with TestClient(TestServer(create_app(restarted, include_bridge=True))) as client:
        assert (await client.post("/bridge/delivery", headers=headers, data=PANEL)).status == 200
        assert len(restarted.jobs) == 1
        assert restarted.wakes[DEVICE.id] == wake
        reply = await client.get(f"/panel/{ticket}")
        assert await reply.read() == PANEL


async def test_provider_failure_does_not_retry_or_leave_audio(service):
    backend, client, _, _ = service
    calls = []

    async def fail(device, job):
        calls.append(job.id)
        raise TimeoutError("possibly billed")

    backend.process_voice = fail
    signed = await presign(client)
    await upload(client, signed)
    assert (await finalize(client, signed)).status == 503
    assert (await finalize(client, signed)).status == 410
    assert calls == [signed["key"]]
    assert backend.jobs[signed["key"]].audio == b""
    assert not backend._busy(DEVICE)


async def test_disconnected_finalize_waiter_does_not_cancel_work(service):
    backend, client, _, _ = service
    started, release = asyncio.Event(), asyncio.Event()

    async def slow(device, job):
        started.set()
        await release.wait()
        return PANEL

    backend.process_voice = slow
    signed = await presign(client)
    await upload(client, signed)
    waiting = asyncio.create_task(finalize(client, signed))
    await started.wait()
    waiting.cancel()
    await asyncio.gather(waiting, return_exceptions=True)
    release.set()
    reply = await finalize(client, signed)
    assert reply.status == 200


@pytest.mark.parametrize("interrupt", ["disconnect", "repeated", "storage", "rollback"])
async def test_interrupted_initial_write_preserves_last_attempt(service, monkeypatch, interrupt):
    backend, client, now, _ = service
    ident = "e" * 32
    await client.post("/bridge/delivery", headers={**AUTH, "X-Fraimic-Job": ident}, data=PANEL)
    job = backend.jobs[ident]
    job.attempts = MAX_PANEL_ATTEMPTS - 1
    previous_busy = job.busy_until = now[0] + 30
    await backend._save(job)
    save, loop = backend.store.save, asyncio.get_running_loop()
    started, release = asyncio.Event(), threading.Event()

    def delayed_save(record):
        snapshot = replace(record)
        if snapshot.state == "transferring":
            if interrupt == "storage":
                raise OSError("journal unavailable")
            if interrupt == "rollback":
                save(snapshot)
            loop.call_soon_threadsafe(started.set)
            assert release.wait(5)
            if interrupt == "rollback":
                return
        elif interrupt == "rollback":
            raise OSError("rollback unavailable")
        save(snapshot)

    request = make_mocked_request("GET", "/panel", match_info={"ticket": job.asset_ticket})
    with monkeypatch.context() as patch:
        patch.setattr(backend.store, "save", delayed_save)
        if interrupt == "storage":
            with pytest.raises(OSError):
                await backend.panel(request)
        else:
            handler = asyncio.create_task(backend.panel(request))
            try:
                await asyncio.wait_for(started.wait(), 5)
                for _ in range(3 if interrupt == "repeated" else 1):
                    handler.cancel()
                    await asyncio.sleep(0)
                assert job.state == "transferring"  # The first save still owns the journal.
            finally:
                release.set()
                await asyncio.gather(handler, return_exceptions=True)
            assert handler.cancelled()
            if interrupt == "rollback":
                await backend._expire()  # Still unavailable on the first retry.
                stale, _, _ = await asyncio.to_thread(backend.store.load)
                assert stale[ident].state == "transferring"
                assert stale[ident].attempts == MAX_PANEL_ATTEMPTS
    await backend._expire()
    persisted, _, _ = await asyncio.to_thread(backend.store.load)
    for record in (job, persisted[ident]):
        assert record.state == "ready" and record.asset == PANEL
        assert record.attempts == MAX_PANEL_ATTEMPTS - 1
        assert record.busy_until == previous_busy
    assert await (await client.get(f"/panel/{job.asset_ticket}")).read() == PANEL


async def test_stalled_write_releases_handler_without_rollback_overtaking_it(service, monkeypatch):
    backend, client, _, _ = service
    ident = "d" * 32
    await client.post("/bridge/delivery", headers={**AUTH, "X-Fraimic-Job": ident}, data=PANEL)
    job = backend.jobs[ident]
    save, loop = backend.store.save, asyncio.get_running_loop()
    started, restored, release = asyncio.Event(), asyncio.Event(), threading.Event()
    order = []

    def stall(record):
        order.append(record.state)
        if record.state == "transferring":
            loop.call_soon_threadsafe(started.set)
            assert release.wait(5)
        save(record)
        if record.state == "ready":
            loop.call_soon_threadsafe(restored.set)

    monkeypatch.setattr(backend.store, "save", stall)
    monkeypatch.setattr("fraimic_backend.server.TRANSFER_TIMEOUT", 0.05)
    request = make_mocked_request("GET", "/panel", match_info={"ticket": job.asset_ticket})
    handler = asyncio.create_task(backend.panel(request))
    try:
        await asyncio.wait_for(started.wait(), 2)
        for _ in range(3):
            handler.cancel()
            await asyncio.sleep(0)
        done, _ = await asyncio.wait({handler}, timeout=1)
        assert done and handler.cancelled()
        assert not backend.lock.locked()
        assert order == ["transferring"]
        await asyncio.wait_for(backend.close(), 1)
    finally:
        release.set()
        await asyncio.gather(handler, return_exceptions=True)
    await asyncio.wait_for(restored.wait(), 2)
    persisted, _, _ = await asyncio.to_thread(backend.store.load)
    assert order == ["transferring", "ready"]
    assert persisted[ident].state == "ready" and persisted[ident].attempts == 0
    assert persisted[ident].asset == PANEL


@pytest.mark.parametrize("failures, served", [(1, False), (4, False), (1, True)])
async def test_interrupted_transfer_is_retryable_without_display_claim(
    service, monkeypatch, failures, served,
):
    from aiohttp import web

    backend, client, now, _ = service
    headers = {**AUTH, "X-Fraimic-Job": "e" * 32}
    await client.post("/bridge/delivery", headers=headers, data=PANEL)
    job = backend.jobs["e" * 32]
    if served:
        assert await (await client.get(f"/panel/{job.asset_ticket}")).read() == PANEL
        assert job.served_at == now[0]
    write = web.StreamResponse.write
    failed = asyncio.Event()

    async def interrupted(reply, data):
        if reply.content_type == "application/octet-stream":
            failed.set()
            raise ConnectionResetError("synthetic lost connection")
        return await write(reply, data)

    with monkeypatch.context() as patch:
        patch.setattr(web.StreamResponse, "write", interrupted)
        for _ in range(failures):
            failed.clear()
            reply = await client.get(f"/panel/{job.asset_ticket}")
            await failed.wait()
            reply.close()
    assert job.status()["confirmed_on_panel"] is False
    if served:
        assert job.state == "served" and job.served_at == now[0]
        now[0] += DEVICE.settle + 1
        poll = await client.get(f"/api/v1/upload/check/{DEVICE.device_key}")
        assert not (await poll.json())["has_new_upload"]
        return
    assert job.served_at is None
    reply = await client.get(f"/panel/{job.asset_ticket}")
    if failures == 4:
        assert job.state == "failed" and not job.asset
        assert reply.status == 410
        now[0] += DEVICE.settle + 1
        body = await (await client.get(f"/api/v1/upload/check/{DEVICE.device_key}")).json()
        assert not body["has_new_upload"]
        await presign(client)
        return
    assert await reply.read() == PANEL
    assert job.state == "served"


async def test_restart_during_retry_keeps_the_completed_transfer(tmp_path):
    path = tmp_path / "state.sqlite3"
    backend = Backend([DEVICE], "https://frame.example", path)
    headers = {**AUTH, "X-Fraimic-Job": "b" * 32}
    async with TestClient(TestServer(create_app(backend, include_bridge=True))) as client:
        await client.post("/bridge/delivery", headers=headers, data=PANEL)
        job = backend.jobs["b" * 32]
        assert await (await client.get(f"/panel/{job.asset_ticket}")).read() == PANEL
        job.state, job.attempts = "transferring", 2
        await backend._save(job)
    restarted = Backend([DEVICE], "https://frame.example", path)
    async with TestClient(TestServer(create_app(restarted, include_bridge=True))) as client:
        state = await (await client.get("/bridge/state", headers=AUTH)).json()
        assert state["jobs"][0]["state"] == "served"
        assert state["jobs"][0]["confirmed_on_panel"] is False


@pytest.mark.parametrize("restart", [False, True])
async def test_only_committed_voice_failure_is_reported(tmp_path, monkeypatch, restart):
    async def refuse(device, job):
        raise aiohttp.ClientError("bridge refused request")

    path = tmp_path / "state.sqlite3"
    backend = Backend([DEVICE], "https://frame.example", path, process_voice=refuse)
    save = backend.store.save

    def fail_outcome(job):
        if job.state == "uncertain":
            raise OSError("disk full")
        save(job)

    async with TestClient(TestServer(create_app(backend, include_bridge=True))) as client:
        signed = await presign(client)
        assert (await upload(client, signed)).status == 200
        ident = signed["key"]
        monkeypatch.setattr(backend.store, "save", fail_outcome)
        assert (await finalize(client, signed)).status == 503
        assert not backend.jobs[ident].audio
        persisted, _, _ = await asyncio.to_thread(backend.store.load)
        assert persisted[ident].state == "processing" and persisted[ident].audio == wav()
        state = await (await client.get("/bridge/state", headers=AUTH)).json()
        assert not state["jobs"]  # HA must not remember an outcome SQLite can roll back.
        if not restart:
            monkeypatch.setattr(backend.store, "save", save)
            state = await (await client.get("/bridge/state", headers=AUTH)).json()
            assert state["jobs"][0]["state"] == "uncertain"
            assert (await finalize(client, signed)).status == 410
            persisted, _, _ = await asyncio.to_thread(backend.store.load)
            assert persisted[ident].state == "uncertain" and not persisted[ident].audio
            return

    # Restart before the outcome was committed. The same ID can still reconcile.
    calls = []

    async def reconcile(device, job):
        calls.append(job.id)
        return PANEL

    backend = Backend([DEVICE], "https://frame.example", path, process_voice=reconcile)
    async with TestClient(TestServer(create_app(backend, include_bridge=True))) as client:
        reply = await finalize(client, signed)
        assert reply.status == 200
        assert calls == [signed["key"]]


async def test_expired_composition_is_never_offered(service):
    backend, client, now, _ = service
    headers = {**AUTH, "X-Fraimic-Job": "f" * 32, "X-Fraimic-Expires": str(int(now[0] + 120))}
    assert (await client.post("/bridge/delivery", headers=headers, data=PANEL)).status == 200
    now[0] += 121
    body = await (await client.get(f"/api/v1/upload/check/{DEVICE.device_key}")).json()
    assert not body["has_new_upload"]
    assert backend.jobs["f" * 32].asset == b""


def test_malformed_wav_and_incomplete_settings():
    with pytest.raises(ValueError):
        validate_wav(wav() + b"tail")
    with pytest.raises(ValueError):
        replace(DEVICE, settings={"keepAwakeEnabled": False})


async def test_private_bridge_has_separate_routes_and_shared_state(tmp_path):
    backend = Backend([DEVICE], "https://frame.example", tmp_path / "state.sqlite3")
    async with TestClient(TestServer(create_app(backend))) as device:
        async with TestClient(TestServer(create_bridge_app(backend))) as bridge:
            assert (await device.get("/bridge/state", headers=AUTH)).status == 404
            assert (await bridge.get("/api/v1/upload/check/" + DEVICE.device_key)).status == 404
            assert (await bridge.get("/bridge/state")).status == 401
            delivery = await bridge.post("/bridge/delivery", headers={**AUTH, "X-Fraimic-Job": "f" * 32}, data=PANEL)
            assert delivery.status == 200
            poll = await device.get("/api/v1/upload/check/" + DEVICE.device_key)
            assert (await poll.json())["presigned_url"] is not None


async def test_companion_calls_narrow_ha_bridge_with_original_audio(tmp_path):
    seen = []

    async def voice(request):
        assert request.headers["Authorization"] == AUTH["Authorization"]
        assert request.headers["X-Fraimic-Orientation"] == "landscape"
        assert await request.read() == wav()
        seen.append(request.headers["X-Fraimic-Job"])
        return web.Response(body=PANEL, content_type="application/octet-stream")

    ha = web.Application(client_max_size=MAX_AUDIO)
    ha.router.add_post("/api/fraimic/backend/voice", voice)
    async with TestServer(ha) as ha_server:
        device = replace(DEVICE, ha_url=str(ha_server.make_url("/")))
        backend = Backend([device], "https://frame.example", tmp_path / "state.sqlite3")
        async with TestClient(TestServer(create_app(backend))) as frame:
            signed = await presign(frame)
            assert (await upload(frame, signed)).status == 200
            reply = await finalize(frame, signed)
            assert reply.status == 200
            path = "/panel/" + (await reply.json())["presigned_url"].rsplit("/", 1)[-1]
            assert await (await frame.get(path)).read() == PANEL
            assert seen == [signed["key"]]


@pytest.mark.parametrize("result", ["recovered", "paused", "refused", "unmarked"])
async def test_voice_recovery_requires_explicit_pause_and_keeps_original_expiry(tmp_path, monkeypatch, result):
    calls = []
    now = [1_800_000_000.0]
    paused = True

    async def voice(request):
        assert await request.read() == wav()
        calls.append(request.headers["X-Fraimic-Job"])
        assert request.headers.get("X-Fraimic-Newer-Art") == (None if paused else "1")
        if not paused or (result == "recovered" and len(calls) > 1):
            return web.Response(body=PANEL)
        if result == "unmarked":
            return web.Response(status=409)
        code = 503 if result == "refused" else 409
        return web.Response(status=code, headers={"X-Fraimic-Voice": "recovering"})

    monkeypatch.setattr("fraimic_backend.server.VOICE_RECOVERY_DELAYS", (0,))
    ha = web.Application(client_max_size=MAX_AUDIO)
    ha.router.add_post("/api/fraimic/backend/voice", voice)
    async with TestServer(ha) as server:
        device = replace(DEVICE, ha_url=str(server.make_url("/")))
        path = tmp_path / "voice.sqlite3"
        backend = Backend([device], "https://frame.example", path, clock=lambda: now[0])
        async with TestClient(TestServer(create_app(backend, include_bridge=True))) as frame:
            signed = await presign(frame)
            assert (await upload(frame, signed)).status == 200
            ident = signed["key"]
            expires = backend.jobs[ident].expires
            reply = await finalize(frame, signed)
            saved = (await asyncio.to_thread(backend.store.load))[0][ident]
            if result in {"refused", "unmarked"}:
                assert reply.status == 503
                assert calls == [ident]
                assert saved.state == "uncertain"
                assert not saved.audio
                return
            assert calls == [ident, ident]
            if result == "recovered":
                assert reply.status == 200
                assert saved.asset == PANEL
                assert not saved.audio
                return
            assert reply.status == 503
            assert saved.state == "uploaded"
            assert saved.expires == expires
            assert saved.audio == wav()
            assert not (await (await frame.get("/bridge/state", headers=AUTH)).json())["busy"]
            now[0] += 1
            art = {**AUTH, "X-Fraimic-Job": "c" * 32}
            assert (await frame.post("/bridge/delivery", headers=art, data=PANEL)).status == 200
            poll = await (await frame.get("/api/v1/upload/check/" + DEVICE.device_key)).json()
            assert poll["has_new_upload"]
            assert (await finalize(frame, signed)).status == 409
            assert calls == [ident, ident]
        paused = False
        restarted = Backend([device], "https://frame.example", path, clock=lambda: now[0])
        async with TestClient(TestServer(create_app(restarted, include_bridge=True))) as frame:
            assert (await finalize(frame, signed)).status == 409
            now[0] += 181
            fresh = await presign(frame)
            assert (await finalize(frame, signed)).status == 409
            assert (await frame.post("/bridge/cancel", headers=AUTH, json={"job_id": fresh["key"]})).status == 200
            assert (await finalize(frame, signed, orientation="portrait")).status == 409
            with patch.object(restarted.store, "save", side_effect=OSError("Storage unavailable")):
                assert (await finalize(frame, signed)).status == 503
                assert restarted.jobs[ident].state == "uploaded"
            assert (await finalize(frame, signed)).status == 200
            assert calls == [ident] * 3
            assert not restarted.jobs[ident].audio


@pytest.mark.parametrize("completed", [True, False])
async def test_retained_finalize_identifies_intervening_voice_results(tmp_path, monkeypatch, completed):
    now = [1_800_000_000.0]
    calls = []

    async def voice(request):
        await request.read()
        calls.append(request.headers)
        if len(calls) == 1 or (len(calls) == 2 and not completed):
            return web.Response(status=409, headers={"X-Fraimic-Voice": "recovering"})
        return web.Response(body=PANEL)

    monkeypatch.setattr("fraimic_backend.server.VOICE_RECOVERY_DELAYS", ())
    ha = web.Application()
    ha.router.add_post("/api/fraimic/backend/voice", voice)
    async with TestServer(ha) as server:
        device = replace(DEVICE, ha_url=str(server.make_url("/")))
        path = tmp_path / "voice.sqlite3"
        backend = Backend([device], "https://frame.example", path, clock=lambda: now[0])
        async with TestClient(TestServer(create_app(backend))) as frame:
            old = await presign(frame)
            assert (await upload(frame, old)).status == 200
            assert (await finalize(frame, old)).status == 503
            now[0] += 1
            newer = await presign(frame)
            assert (await upload(frame, newer)).status == 200
            assert (await finalize(frame, newer)).status == (200 if completed else 503)
        now[0] += 181
        restarted = Backend([device], "https://frame.example", path, clock=lambda: now[0])
        async with TestClient(TestServer(create_app(restarted))) as frame:
            assert (await finalize(frame, old)).status == 200
            assert [c["X-Fraimic-Job"] for c in calls] == [old["key"], newer["key"], old["key"]]
            assert "X-Fraimic-Newer-Art" not in calls[1]
            assert "X-Fraimic-Newer-Voice" not in calls[1]
            assert calls[2].get("X-Fraimic-Newer-Art") == ("1" if completed else None)
            assert calls[2].get("X-Fraimic-Newer-Voice") == (None if completed else newer["key"])


@pytest.mark.parametrize("limit", ["slots", "bytes"])
async def test_retained_recordings_release_shared_capacity(tmp_path, monkeypatch, limit):
    async def recovering(request):
        await request.read()
        return web.Response(status=409, headers={"X-Fraimic-Voice": "recovering"})

    monkeypatch.setattr("fraimic_backend.server.VOICE_RECOVERY_DELAYS", ())
    if limit == "slots":
        monkeypatch.setattr("fraimic_backend.server.MAX_JOBS", 2)
    ha = web.Application()
    ha.router.add_post("/api/fraimic/backend/voice", recovering)
    path = tmp_path / "voice.sqlite3"
    async with TestServer(ha) as server:
        first = replace(DEVICE, ha_url=str(server.make_url("/")))
        other = replace(DEVICE, id="second", device_key="other-key", bridge_token="other-secret-" * 4)
        backend = Backend([first, other], "https://frame.example", path)
        async with TestClient(TestServer(create_app(backend))) as frame:
            for _ in range(2):
                signed = await presign(frame)
                assert (await upload(frame, signed)).status == 200
                assert (await finalize(frame, signed)).status == 503

    process = AsyncMock(return_value=PANEL)
    restarted = Backend([first, other], "https://frame.example", path, process_voice=process)
    async with TestClient(TestServer(create_app(restarted, include_bridge=True))) as frame:
        url = "/api/v1/upload/audio/presign"
        identity = {**IDENTITY, "device_key": other.device_key}
        auth = {"Authorization": f"Bearer {other.bridge_token}"}
        if limit == "slots":
            assert (await frame.post(url, json=IDENTITY)).status == 503
        art = {**auth, "X-Fraimic-Job": "d" * 32}
        assert (await frame.post("/bridge/delivery", headers=art, data=PANEL)).status == 200
        if limit == "bytes":
            # Two retained WAVs, one picture and a new recording with its future panel.
            budget = 2 * len(wav()) + len(PANEL) + MAX_AUDIO + other.panel_size
            monkeypatch.setattr("fraimic_backend.server.MAX_STORAGE", budget - 1)
            assert (await frame.post(url, json=identity)).status == 503
            monkeypatch.setattr("fraimic_backend.server.MAX_STORAGE", budget)
        fresh = await frame.post(url, json=identity)
        assert fresh.status == 200
        blocked = await finalize(frame, signed)
        assert blocked.status == 503 and (await blocked.json())["error"] == "capacity_exceeded"
        process.assert_not_awaited()
        assert restarted.jobs[signed["key"]].audio == wav()
        cancel = await frame.post("/bridge/cancel", headers=auth, json={"job_id": (await fresh.json())["key"]})
        assert cancel.status == 200
        assert (await finalize(frame, signed)).status == 200
        process.assert_awaited_once()


@pytest.mark.parametrize("end", ["cancelled", "expired"])
async def test_late_forward_authorization_cannot_send_an_ended_recording(service, monkeypatch, end):
    backend, frame, now, _ = service
    vendor = AsyncMock(return_value=PANEL)
    monkeypatch.setattr(backend, "_vendor_voice", vendor)
    backend.process_voice = backend._ha_voice

    async def voice(request):
        await request.read()
        ident = request.headers["X-Fraimic-Job"]
        if end == "expired":
            now[0] = backend.jobs[ident].expires
        else:
            reply = await frame.post("/bridge/cancel", json={"job_id": ident}, headers=AUTH)
            assert reply.status == 200
        return web.Response(status=202, headers={"X-Fraimic-Forward": "fraimic"})

    ha = web.Application()
    ha.router.add_post("/api/fraimic/backend/voice", voice)
    async with TestServer(ha) as server:
        backend.devices[DEVICE.id] = replace(DEVICE, ha_url=str(server.make_url("/")))
        signed = await presign(frame)
        assert (await upload(frame, signed)).status == 200
        assert (await finalize(frame, signed)).status == 503
        job = backend.jobs[signed["key"]]
        assert job.state == end
        assert not job.audio
        vendor.assert_not_awaited()


async def test_abandoned_ready_voice_releases_window_but_late_fetch_waits(service):
    backend, client, now, calls = service
    signed = await presign(client)
    assert (await upload(client, signed)).status == 200
    final = await (await finalize(client, signed)).json()
    path = "/panel/" + final["presigned_url"].rsplit("/", 1)[-1]
    assert (await (await client.get("/bridge/state", headers=AUTH)).json())["busy"] is True
    now[0] += 181
    assert (await (await client.get("/bridge/state", headers=AUTH)).json())["busy"] is False
    assert (await client.post("/bridge/delivery", headers={**AUTH, "X-Fraimic-Job": "e" * 32}, data=PANEL)).status == 200
    assert (await (await client.get("/api/v1/upload/check/" + DEVICE.device_key)).json())["has_new_upload"] is True
    assert (await client.get(path)).status == 409


@pytest.mark.parametrize(("stop_after", "end"), [
    (None, None), (1, "cancelled"), (2, "cancelled"), (3, "cancelled"), (2, "expired"),
])
async def test_fraimic_voice_mode_forwards_only_the_recording(tmp_path, stop_after, end):
    vendor_calls = []
    now = [1_800_000_000.0]

    async def ha_voice(request):
        await request.read()
        return web.Response(status=202, headers={"X-Fraimic-Forward": "fraimic"})

    async def vendor(request):
        vendor_calls.append((request.method, request.path))
        if len(vendor_calls) == stop_after:
            ident = signed["key"]
            if end == "expired":
                now[0] = backend.jobs[ident].expires
            else:
                assert (await frame.post("/bridge/cancel", headers=AUTH, json={"job_id": ident})).status == 200
        if request.path == "/api/v1/upload/audio/presign":
            assert await request.json() == IDENTITY
            return web.json_response({"success": True, "url": str(request.url.with_path("/s3")),
                                      "fields": {"key": "audio/x.wav", "policy": "signed"}, "key": "audio/x.wav"})
        if request.path == "/s3":
            form = await request.post()
            assert form["policy"] == "signed" and form["file"].file.read() == wav()
            return web.Response(status=204)
        if request.path == "/api/v1/upload/audio/finalize":
            assert await request.json() == {**IDENTITY, "key": "audio/x.wav", "orientation": "landscape"}
            # Nothing from a vendor reply, firmware included, may reach the frame.
            return web.json_response({"success": True, "presigned_url": str(request.url.with_path("/panel.bin")),
                                      "firmware": {"version": "9.9.9", "presigned_url": "https://fw.example/x.bin"}})
        if request.path == "/panel.bin":
            return web.Response(body=PANEL)
        return web.Response(status=404)

    ha = web.Application(client_max_size=MAX_AUDIO)
    ha.router.add_post("/api/fraimic/backend/voice", ha_voice)
    fraimic = web.Application()
    fraimic.router.add_route("*", "/{tail:.*}", vendor)
    async with TestServer(ha) as ha_server, TestServer(fraimic) as vendor_server:
        device = replace(DEVICE, ha_url=str(ha_server.make_url("/")))
        backend = Backend([device], "https://frame.example", tmp_path / "state.sqlite3",
                          vendor_url=str(vendor_server.make_url("/")), clock=lambda: now[0])
        poll_path = f"/api/v1/upload/check/{DEVICE.device_key}?current_version=0.0.1"
        async with TestClient(TestServer(create_app(backend, include_bridge=True))) as frame:
            assert (await (await frame.get(poll_path)).json())["firmware"] is None
            signed = await presign(frame)
            assert (await upload(frame, signed)).status == 200
            reply = await finalize(frame, signed)
            if stop_after is not None:
                assert reply.status == 503
                job = backend.jobs[signed["key"]]
                assert job.state == end and not job.audio
                assert len(vendor_calls) == stop_after
                return
            assert reply.status == 200
            body = await reply.json()
            assert set(body) == {"status", "presigned_url"}
            assert body["presigned_url"].startswith("https://frame.example/panel/")
            assert await (await frame.get("/panel/" + body["presigned_url"].rsplit("/", 1)[-1])).read() == PANEL
            assert (await (await frame.get(poll_path)).json())["firmware"] is None
    assert vendor_calls == [
        ("POST", "/api/v1/upload/audio/presign"), ("POST", "/s3"),
        ("POST", "/api/v1/upload/audio/finalize"), ("GET", "/panel.bin"),
    ]
