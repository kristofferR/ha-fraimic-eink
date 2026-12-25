"""Queued delivery of rendered images to a sleeping frame.

The frame is battery-powered and unreachable in deep sleep, so a send that
misses it would otherwise just fail. Instead, the rendered ``.bin`` (plus its
preview) is persisted to disk and flushed on the next observed wake. Probes
use a power-mode-aware backoff; minimum mode is passive unless the frame has
advertised its own next scheduled wake.

Delivery semantics (hardware-informed, see #28/#33):

- **Latest wins** — a newer queued send replaces the old one. A token guards
  the flush so a stale in-flight attempt can never overwrite a newer image.
- **At-most-once** — a flush makes exactly one upload attempt. On a timeout
  the firmware may have accepted the image and be mid-redraw with the HTTP
  response blocked, so the queue is cleared (retrying could double-redraw the
  panel). Only a hard connection error (frame fell asleep again before the
  upload started) keeps the payload queued.
- Progress is broadcast over a dispatcher signal and mirrored by the
  always-available ``send_status`` sensor: the standout hint being
  *"tap the frame to wake it up"*.
"""

from __future__ import annotations

import hashlib
import logging
import os
import time
from typing import TYPE_CHECKING, Any

from homeassistant.const import EVENT_STATE_CHANGED, STATE_HOME
from homeassistant.core import Event, HomeAssistant, State, callback
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .api import (
    FraimicApiError,
    FraimicConnectionError,
    FraimicError,
    FraimicTimeoutError,
)
from .const import (
    CONF_DELIVERY_MODE,
    CONF_HEIGHT,
    CONF_WIDTH,
    DEFAULT_HEIGHT,
    DEFAULT_WIDTH,
    DELIVERY_HYBRID,
    DOMAIN,
    LOCAL_REDRAW_SECONDS,
    MAX_BIN_SIZE,
    frame_bin_size,
)
from .power import (
    DEFER_REASONS,
    SKIP_DUPLICATE,
    TRIGGER_MANUAL,
    power_mode,
    queue_probe_delay,
    tracker_matches_frame,
)

if TYPE_CHECKING:
    from .coordinator import FraimicConfigEntry

_LOGGER = logging.getLogger(__name__)

STORAGE_VERSION = 1

# A queued image is dropped if the frame hasn't woken within this window —
# day-old automation content (weather, dashboards) shouldn't suddenly render.
QUEUE_TTL = 24 * 3600

def signal_send_status(entry_id: str) -> str:
    """Dispatcher signal carrying send-status updates for one frame."""
    return f"{DOMAIN}_send_status_{entry_id}"


class FraimicSendQueue:
    """Persisted single-slot send queue for one frame."""

    def __init__(self, hass: HomeAssistant, entry: FraimicConfigEntry) -> None:
        self._hass = hass
        self._entry = entry
        self._store: Store[dict[str, Any]] = Store(
            hass, STORAGE_VERSION, f"{DOMAIN}_send_queue_{entry.entry_id}"
        )
        self._bin_path = hass.config.path(
            "fraimic_library", "queue", f"{entry.entry_id}.bin"
        )
        self._png_path = f"{self._bin_path}.png"
        # {"title", "mode", "token", "queued_at" (epoch), "has_preview"}
        self._pending: dict[str, Any] | None = None
        self._flushing = False
        self._unsub_listener: Any = None
        self._unsub_probe: Any = None
        self._unsub_expiry: Any = None
        self._unsub_tracker: Any = None
        self._probe_attempt = 0
        # Last human-readable status, mirrored by the send_status sensor.
        self.status: str = "Idle"

    # ---------------------------------------------------------------- setup

    async def async_setup(self) -> None:
        """Load persisted state and resume power-aware wake detection."""
        data = await self._store.async_load()
        if data and data.get("pending"):
            self._pending = data["pending"]
            backend = getattr(self._entry.runtime_data, "backend", None)
            cloud = getattr(self._entry.runtime_data, "cloud", None)
            controller = getattr(self._entry.runtime_data, "temporary_overlays", None)
            token = self._pending.get("token", self._pending.get("queued_at"))
            if token is not None and token == getattr(controller, "migrated_token", None):
                # The clean handoff was saved, but HA stopped before dequeue.
                await self._async_clear("Queued for local backend delivery", delivered=True)
                return
            hybrid = getattr(self._entry, "options", {}).get(CONF_DELIVERY_MODE) == DELIVERY_HYBRID
            if cloud is not None and not hybrid:
                await self.async_discard()
                return
            queued_size = await self._hass.async_add_executor_job(
                self._queued_payload_size
            )
            if queued_size != self._expected_payload_size():
                await self._async_clear(
                    "Discarded queued artwork after the frame format changed; "
                    "send it again"
                )
                return
            if time.time() - self._pending.get("queued_at", 0) > QUEUE_TTL:
                await self._async_clear(
                    f"Gave up: frame never woke up for '{self._pending.get('title')}'"
                )
            elif backend is not None:
                def read_pending() -> bytes:
                    with open(self._bin_path, "rb") as file:
                        return file.read(MAX_BIN_SIZE + 1)

                recompose = (controller is not None and controller.base is not None
                             and self._pending.get("content_hash") == controller.submitted_hash)
                # An overlay may have expired. Bind refreshes to the clean
                # picture the companion actually receives.
                packed = controller.base[0] if recompose else await self._hass.async_add_executor_job(read_pending)
                accepted = None
                try:
                    accepted = await backend.async_deliver(packed)
                finally:
                    if recompose:
                        await controller.async_mark_dirty(clean_job=accepted, queue_token=token)
                # Keep the local payload through both acceptance and the refresh save.
                await self._async_clear("Queued for local backend delivery", delivered=True)
            elif cloud is not None:
                if controller is not None and controller.base is not None and self._pending.get("content_hash") == controller.submitted_hash:
                    # Let the overlay lifecycle recompose and validate expiry
                    # after setup, rather than migrating stale rendered bytes.
                    await controller.async_mark_dirty()
                    await self.async_discard(delivered=True)
                    return
                # Preserve a Local-mode one-shot when switching to Hybrid.
                # Setup precedes the scheduler, so its startup sees this slot.
                def _read() -> tuple[bytes, bytes | None]:
                    with open(self._bin_path, "rb") as file:
                        bin_data = file.read(MAX_BIN_SIZE + 1)
                    preview = None
                    if self._pending.get("has_preview"):
                        try:
                            with open(self._png_path, "rb") as file:
                                preview = file.read()
                        except FileNotFoundError:
                            pass
                    return bin_data, preview

                bin_data, preview_png = await self._hass.async_add_executor_job(_read)
                if len(bin_data) != self._expected_payload_size():
                    raise FraimicApiError("Queued artwork changed during migration")
                await cloud.async_deliver(
                    bin_data, title=self._pending.get("title") or "image",
                    preview_png=preview_png,
                )
                await self._entry.runtime_data.power.async_invalidate_display()
                await self._async_clear("Queued for cloud delivery")
            else:
                self._start_waiting()

    def shutdown(self) -> None:
        """Detach from the coordinator (entry unload)."""
        self._stop_waiting()

    @property
    def pending(self) -> dict[str, Any] | None:
        """Metadata of the queued send, or None."""
        return self._pending

    # ---------------------------------------------------------------- sends

    async def async_upload_or_queue(
        self,
        bin_data: bytes,
        preview_png: bytes | None,
        mode: str,
        title: str,
        content_hash: str,
        trigger: str = TRIGGER_MANUAL,
    ) -> bool:
        """Upload now if possible, else queue for the frame's next wake.

        Returns True when the image was uploaded (or accepted-with-timeout)
        now, False when it was queued. Callers already hold the runtime
        upload lock.
        """
        runtime = self._entry.runtime_data
        self._dispatch(f"Sending {title}...")
        try:
            await runtime.client.upload_image(bin_data)
        except FraimicTimeoutError:
            # Possibly accepted with the response blocked by the redraw; do
            # not retry (double-redraw hazard) and do not queue. Latest wins:
            # drop any older queued payload so it can't overwrite this later.
            await self._async_drop_pending()
            self._dispatch(f"Sent {title} (unconfirmed — the frame's reply timed out)")
            return True
        except FraimicConnectionError:
            runtime.coordinator.async_set_frame_online(False)
            await self._async_queue(
                bin_data, preview_png, mode, title, content_hash, trigger
            )
            return False
        # FraimicApiError/FraimicError propagate: a real rejection (bad size
        # etc.) won't fix itself by waiting for a wake.
        runtime.coordinator.async_set_frame_online(True)
        await self._async_drop_pending()
        self._dispatch(f"Sent {self._now_str()}")
        return True

    async def async_queue_deferred(
        self,
        bin_data: bytes,
        preview_png: bytes | None,
        mode: str,
        title: str,
        content_hash: str,
        trigger: str,
    ) -> None:
        """Persist power-deferred automatic content in the latest-wins slot."""
        await self._async_queue(
            bin_data, preview_png, mode, title, content_hash, trigger
        )

    async def _async_queue(
        self,
        bin_data: bytes,
        preview_png: bytes | None,
        mode: str,
        title: str,
        content_hash: str,
        trigger: str,
    ) -> None:
        expected_size = self._expected_payload_size()
        if len(bin_data) > MAX_BIN_SIZE or len(bin_data) != expected_size:
            raise FraimicApiError(
                f"Invalid E-ink payload size: got {len(bin_data)} bytes, "
                f"expected {expected_size}"
            )

        def _write() -> None:
            import os

            os.makedirs(os.path.dirname(self._bin_path), exist_ok=True)
            with open(self._bin_path, "wb") as file:
                file.write(bin_data)
            if preview_png:
                with open(self._png_path, "wb") as file:
                    file.write(preview_png)

        await self._hass.async_add_executor_job(_write)
        self._pending = {
            "title": title,
            "mode": mode,
            "token": time.monotonic_ns(),
            "queued_at": time.time(),
            "has_preview": bool(preview_png),
            "content_hash": content_hash,
            "trigger": trigger,
        }
        await self._store.async_save({"pending": self._pending})
        scheduler = getattr(self._entry.runtime_data, "scheduler", None)
        if scheduler is not None:
            await scheduler.async_discard_pending_retry()
        self._start_waiting()
        self._dispatch(f"Waiting to send {title} — tap the frame to wake it up")
        _LOGGER.info(
            "Frame %s is unreachable; queued '%s' for its next wake",
            self._entry.title,
            title,
        )

    async def async_try_send(self) -> None:
        """User-requested liveness check and immediate queued delivery attempt."""
        if self._pending is None:
            self._dispatch("Idle — nothing is queued")
            return
        runtime = self._entry.runtime_data
        if runtime.coordinator.frame_busy:
            # Probing behind an upload would time out and misreport sleep.
            self._dispatch("An upload to the frame is in progress; try again when it finishes")
            return
        if runtime.client.wrong_device is not None:
            # A successful identity poll flushes the queue by itself.
            await runtime.coordinator.async_request_refresh()
            if runtime.client.wrong_device is not None:
                self._dispatch(
                    "A different frame answers at this frame's address; "
                    "Home Assistant is looking for it"
                )
            return
        try:
            battery = await self._entry.runtime_data.client.get_battery()
        except FraimicError:
            self._entry.runtime_data.coordinator.async_set_frame_online(False)
            self._dispatch("Frame is still asleep — tap it, then try again")
            return
        self._apply_battery(battery)
        await self._async_flush()

    async def async_discard(
        self, *, delivered: bool = False, upload_lock_held: bool = False
    ) -> None:
        """Discard a queued send that has been superseded by newer content."""
        await self._async_clear(
            "Idle", delivered=delivered, upload_lock_held=upload_lock_held
        )

    async def _async_probe(self, _now: Any = None) -> None:
        self._unsub_probe = None
        if self._pending is None:
            return
        runtime = self._entry.runtime_data
        if runtime.coordinator.frame_busy:
            # An upload holds the frame; probing now would only time out.
            self._schedule_probe()
            return
        self._probe_attempt += 1
        if runtime.client.wrong_device is not None:
            # Only the identity poll can tell whether the right frame is back;
            # a successful one flushes the queue.
            await runtime.coordinator.async_request_refresh()
            self._schedule_probe()
            return
        try:
            battery = await self._entry.runtime_data.client.get_battery()
        except FraimicError:
            self._entry.runtime_data.coordinator.async_set_frame_online(False)
            self._schedule_probe()
            return
        self._apply_battery(battery)
        await self._async_flush()

    async def _async_expire(self, _now: Any = None) -> None:
        """Drop an expired item locally without making a frame request."""
        self._unsub_expiry = None
        if self._pending is None:
            return
        age = time.time() - self._pending.get("queued_at", 0)
        if age < QUEUE_TTL:
            self._schedule_expiry()
            return
        await self._async_clear(
            f"Gave up: frame never woke up for '{self._pending.get('title')}'"
        )

    def _apply_battery(self, payload: dict[str, Any]) -> None:
        """Merge a cheap liveness response into the policy's current snapshot."""
        runtime = self._entry.runtime_data
        current = dict(runtime.coordinator.data or {})
        existing = current.get("battery")
        existing = dict(existing) if isinstance(existing, dict) else {}
        update = payload.get("battery") if isinstance(payload.get("battery"), dict) else payload
        for key in ("percent", "voltage_mv", "charging", "cable_connected", "source"):
            if key in update:
                existing[key] = update[key]
        current["battery"] = existing
        runtime.coordinator.data = current
        runtime.coordinator.async_set_frame_online(True)

    # ---------------------------------------------------------------- flush

    @callback
    def _on_coordinator_update(self) -> None:
        coordinator = self._entry.runtime_data.coordinator
        if self._pending is None or not coordinator.frame_online:
            return
        if self._flushing:
            return
        self._entry.async_create_background_task(
            self._hass, self._async_flush(), name=f"fraimic-flush-{self._entry.entry_id}"
        )

    async def _async_flush(self) -> None:
        """One delivery attempt for the queued payload (frame just woke)."""
        if self._flushing or self._pending is None:
            return
        self._flushing = True
        try:
            pending = self._pending
            token = pending["token"]
            title = pending.get("title") or "image"
            if time.time() - pending.get("queued_at", 0) > QUEUE_TTL:
                await self._async_clear(f"Gave up: frame never woke up for '{title}'")
                return

            runtime = self._entry.runtime_data

            def _read() -> tuple[bytes | None, bytes | None]:
                try:
                    with open(self._bin_path, "rb") as file:
                        bin_data = file.read(MAX_BIN_SIZE + 1)
                except OSError:
                    return None, None
                preview = None
                if pending.get("has_preview"):
                    try:
                        with open(self._png_path, "rb") as file:
                            preview = file.read()
                    except OSError:
                        preview = None
                return bin_data, preview

            bin_data, preview_png = await self._hass.async_add_executor_job(_read)
            if bin_data is None:
                await self._async_clear("Idle")
                return
            if len(bin_data) != self._expected_payload_size():
                await self._async_clear(
                    "Discarded queued artwork after the frame format changed; "
                    "send it again"
                )
                return

            send_seq = runtime.send_seq
            async with runtime.upload_lock:
                # Wait out a previous render before checking and composing, so
                # a temporary overlay can't expire during the client's wait.
                await runtime.client.wait_for_render()
                if runtime.send_seq != send_seq:
                    # Let the newer user send replace this payload first.
                    self._schedule_probe()
                    return
                # A newer send may have replaced (or cleared) the queue while
                # we waited.
                if self._pending is None or self._pending["token"] != token:
                    return
                content_hash = pending.get("content_hash") or ""
                controller = getattr(runtime, "temporary_overlays", None)
                recomposed = await controller.async_recompose_pending(pending) if controller is not None else None
                if recomposed is not None:
                    (bin_data, preview_png, mode), signature, overlay_count = recomposed
                    deadline = getattr(
                        controller,
                        "candidate_valid_until",
                        getattr(controller, "composed_valid_until", None),
                    )
                    if controller.signature(None, True) != signature or (
                        deadline is not None
                        and time.time() + LOCAL_REDRAW_SECONDS >= deadline
                    ):
                        self._schedule_probe(retry_at=(
                            deadline if controller.signature(None, True) == signature and deadline is not None
                            else time.time()
                        ))
                        return
                    content_hash = hashlib.sha256(bin_data).hexdigest()
                    pending = {**pending, "mode": mode}

                async def accept_overlay():
                    if recomposed is not None:
                        await controller.async_accept(
                            controller.base, controller.art, controller.title,
                            controller.inherit, signature, content_hash,
                            source=controller.source,
                        )
                        runtime.last_overlay_count = overlay_count

                trigger = pending.get("trigger") or TRIGGER_MANUAL
                power_token = runtime.power.begin(trigger)
                reason = runtime.power.skip_reason(
                    content_hash,
                    trigger,
                    power_token,
                    runtime.coordinator.data,
                )
                runtime.power.finish(power_token)
                if reason == SKIP_DUPLICATE:
                    if preview_png:
                        runtime.set_displayed_preview(
                            preview_png, pending.get("mode") or ""
                        )
                    runtime.last_art = None
                    runtime.media_title = title
                    await accept_overlay()
                    await runtime.scheduler.async_notify_external_upload()
                    runtime.coordinator.async_update_listeners()
                    await self._async_clear(
                        f"Already displaying {title}",
                        delivered=True,
                        upload_lock_held=True,
                    )
                    return
                if reason in DEFER_REASONS:
                    self._dispatch(f"Deferred {title} to save battery ({reason})")
                    self._schedule_probe()
                    return
                self._dispatch(f"Sending {title}...")
                try:
                    await runtime.client.upload_image(bin_data)
                except FraimicTimeoutError:
                    if preview_png:
                        runtime.set_displayed_preview(
                            preview_png, pending.get("mode") or ""
                        )
                    runtime.last_art = None
                    runtime.media_title = title
                    await accept_overlay()
                    await runtime.power.async_record_upload(content_hash, trigger)
                    await runtime.scheduler.async_notify_external_upload()
                    runtime.coordinator.async_update_listeners()
                    await self._async_clear(
                        f"Sent {title} (unconfirmed — the frame's reply timed out)",
                        delivered=True,
                        upload_lock_held=True,
                    )
                    runtime.power.schedule_sleep()
                    return
                except FraimicConnectionError:
                    # Fell asleep again before the upload; keep it queued.
                    runtime.coordinator.async_set_frame_online(False)
                    self._dispatch(
                        f"Waiting to send {title} — tap the frame to wake it up"
                    )
                    self._schedule_probe()
                    return
                except (FraimicApiError, FraimicError) as err:
                    await self._async_clear(
                        f"Failed to send {title}: {err}", upload_lock_held=True
                    )
                    return

                runtime.coordinator.async_set_frame_online(True)
                await runtime.power.async_record_upload(content_hash, trigger)
                if preview_png:
                    runtime.set_displayed_preview(
                        preview_png, pending.get("mode") or ""
                    )
                runtime.last_art = None
                runtime.media_title = title
                await accept_overlay()
                await runtime.scheduler.async_notify_external_upload()
                runtime.coordinator.async_update_listeners()
                await self._async_clear(
                    f"Sent {self._now_str()}",
                    delivered=True,
                    upload_lock_held=True,
                )
                _LOGGER.info(
                    "Delivered queued image '%s' to %s", title, self._entry.title
                )
                runtime.power.schedule_sleep()
        finally:
            self._flushing = False

    # ------------------------------------------------------------- plumbing

    def _expected_payload_size(self) -> int:
        width = self._entry.data.get(CONF_WIDTH, DEFAULT_WIDTH)
        height = self._entry.data.get(CONF_HEIGHT, DEFAULT_HEIGHT)
        return frame_bin_size(width, height)

    def _queued_payload_size(self) -> int | None:
        try:
            return os.path.getsize(self._bin_path)
        except OSError:
            return None

    async def _async_clear(
        self,
        status: str,
        *,
        delivered: bool = False,
        upload_lock_held: bool = False,
    ) -> None:
        pending_hash = (
            self._pending.get("content_hash") if self._pending is not None else None
        )
        runtime = getattr(self._entry, "runtime_data", None)
        controller = getattr(runtime, "temporary_overlays", None)
        if (
            not delivered
            and pending_hash
            and controller is not None
            and controller.submitted_hash == pending_hash
        ):
            await controller.async_invalidate(upload_lock_held=upload_lock_held)
        await self._async_drop_pending()
        self._dispatch(status)

    async def _async_drop_pending(self) -> None:
        """Forget any queued payload (no status change)."""
        if self._pending is None:
            return
        self._pending = None
        await self._store.async_save({"pending": None})
        self._stop_waiting()

    def _start_waiting(self) -> None:
        coordinator = self._entry.runtime_data.coordinator
        if self._unsub_listener is None:
            self._unsub_listener = coordinator.async_add_listener(
                self._on_coordinator_update
            )
        self._start_tracker_watch()
        self._probe_attempt = 0
        if self._unsub_expiry is not None:
            self._unsub_expiry()
            self._unsub_expiry = None
        self._schedule_expiry()
        self._schedule_probe()

    def _schedule_expiry(self) -> None:
        if self._pending is None or self._unsub_expiry is not None:
            return
        remaining = QUEUE_TTL - (time.time() - self._pending.get("queued_at", 0))
        self._unsub_expiry = async_call_later(
            self._hass, max(0, remaining), self._async_expire
        )

    def _schedule_probe(self, *, retry_at: float | None = None) -> None:
        if self._pending is None:
            return
        if self._unsub_probe is not None:
            if retry_at is None:
                return
            self._unsub_probe()
            self._unsub_probe = None
        coordinator = self._entry.runtime_data.coordinator
        display = (coordinator.data or {}).get("display") or {}
        delay = max(1, retry_at - time.time()) if retry_at is not None else queue_probe_delay(
            power_mode(dict(self._entry.options)),
            self._probe_attempt,
            next_refresh=display.get("next_refresh_at"),
        )
        if delay is None:
            return
        remaining = QUEUE_TTL - (time.time() - self._pending.get("queued_at", 0))
        if remaining <= 0 or delay >= remaining:
            return
        self._unsub_probe = async_call_later(
            self._hass, min(delay, remaining), self._async_probe
        )

    def _stop_waiting(self) -> None:
        if self._unsub_probe is not None:
            self._unsub_probe()
            self._unsub_probe = None
        if self._unsub_expiry is not None:
            self._unsub_expiry()
            self._unsub_expiry = None
        if self._unsub_listener is not None:
            self._unsub_listener()
            self._unsub_listener = None
        if self._unsub_tracker is not None:
            self._unsub_tracker()
            self._unsub_tracker = None

    def _start_tracker_watch(self) -> None:
        """Flush when a matching network tracker reports the frame home."""
        if self._unsub_tracker is not None:
            return
        self._unsub_tracker = self._hass.bus.async_listen(
            EVENT_STATE_CHANGED, self._on_tracker_state_changed
        )
        for state in self._hass.states.async_all("device_tracker"):
            if state.state == STATE_HOME and self._matches_tracker(state):
                self._schedule_tracker_flush(state.entity_id)
                break

    def _matches_tracker(self, state: State) -> bool:
        runtime = self._entry.runtime_data
        return tracker_matches_frame(
            runtime.client.host,
            runtime.coordinator.data,
            state.entity_id,
            dict(state.attributes),
        )

    @callback
    def _on_tracker_state_changed(self, event: Event) -> None:
        """React to a matching device_tracker entering the home state."""
        if self._pending is None:
            return
        new_state = event.data.get("new_state")
        old_state = event.data.get("old_state")
        if not isinstance(new_state, State) or not new_state.entity_id.startswith(
            "device_tracker."
        ):
            return
        if new_state.state != STATE_HOME or (
            isinstance(old_state, State) and old_state.state == STATE_HOME
        ):
            return
        if self._matches_tracker(new_state):
            self._schedule_tracker_flush(new_state.entity_id)

    def _schedule_tracker_flush(self, entity_id: str) -> None:
        if self._pending is None or self._flushing:
            return
        _LOGGER.debug(
            "Frame %s appeared via %s; flushing queued image",
            self._entry.title,
            entity_id,
        )
        self._entry.async_create_background_task(
            self._hass,
            self._async_flush(),
            name=f"fraimic-tracker-flush-{self._entry.entry_id}",
        )

    def _dispatch(self, status: str) -> None:
        self.status = status
        async_dispatcher_send(
            self._hass, signal_send_status(self._entry.entry_id), status
        )

    @staticmethod
    def _now_str() -> str:
        return dt_util.now().strftime("%Y-%m-%d %H:%M")
