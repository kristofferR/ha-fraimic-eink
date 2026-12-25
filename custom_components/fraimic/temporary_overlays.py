"""Recompose overlays from the retained panel image without advancing playback."""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import time
from contextlib import nullcontext
from datetime import timedelta
from typing import Any

from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .const import CONF_HEIGHT, CONF_ROTATION, CONF_WIDTH, DOMAIN, frame_bin_size
from .overlays import (
    _visible,
    async_apply_frame_overlays,
    get_overlay_manager,
    low_battery_warning,
    normalize_overlay,
)
from .power import TRIGGER_OVERLAY

_LOGGER = logging.getLogger(__name__)
MAX_DURATION = 24 * 3600
DEFAULT_REFRESH_INTERVAL = 60


def validate_refresh_interval(value):
    if (
        isinstance(value, bool)
        or not isinstance(value, int)
        or (value != 0 and not 60 <= value <= 3600)
    ):
        raise ValueError("Refresh interval must be 0 or between 60 and 3600 seconds")
    return value


class TemporaryOverlays:
    """One expiring overlay set per frame, independent of its playback queue.

    Only accepted sends replace the retained base. The packed base is persisted
    with its mount geometry so a restart never needs to refetch random artwork.
    All composition/acceptance operations run under the frame's upload lock.
    """

    def __init__(self, hass, entry):
        self.hass, self.entry = hass, entry
        self._store: Store[dict[str, Any]] = Store(
            hass, 1, f"{DOMAIN}_current_artwork_{entry.entry_id}", atomic_writes=True
        )
        self.base = None
        self.art = None
        # Slide source of the base artwork, kept for its gallery reference.
        self.source = None
        self.title = "Artwork"
        self.inherit = True
        self.permanent = []
        self.candidate_permanent = None
        self.temporary = []
        self.expires_at = 0.0
        self.refresh_interval = DEFAULT_REFRESH_INTERVAL
        self.composed_valid_until = None
        self.candidate_valid_until = None
        self.candidate_briefing_valid_until = None
        self._saved_composed_valid_until = None
        self._next_refresh_at = 0.0
        self.last_signature = ""
        self.submitted_hash = None
        self.submitted_job = None
        self.legacy_jobs: tuple[str, ...] | None = None
        self.migrated_token = None
        self.submitted_via_cloud = False
        self.dirty = False
        self._refreshing = False
        self._retry_at = 0.0
        self._last_refresh_started_at = 0.0
        self._unsub = None

    def _geometry(self):
        return [
            self.entry.data[CONF_WIDTH],
            self.entry.data[CONF_HEIGHT],
            self.entry.options.get(CONF_ROTATION, 0),
        ]

    async def async_setup(self):
        saved = await self._store.async_load() or {}
        # A completed migration stays completed even if the picture was retired.
        self.migrated_token = saved.get("migrated_token")
        if saved.get("geometry") != self._geometry():
            return
        try:
            packed = base64.b64decode(saved.get("base", ""), validate=True)
            if len(packed) != frame_bin_size(*self._geometry()[:2]):
                return
            from .image_convert import bin_to_png

            width, height, rotation = self._geometry()
            png = await self.hass.async_add_executor_job(
                bin_to_png, packed, width, height, (-rotation) % 360
            )
            self.base = (packed, png, saved.get("mode", "none"))
            self.temporary = [
                normalize_overlay(item) for item in saved.get("temporary", [])
            ]
            self.expires_at = float(saved.get("expires_at", 0))
            self.refresh_interval = validate_refresh_interval(
                saved.get("refresh_interval", DEFAULT_REFRESH_INTERVAL)
            )
            deadline = saved.get("composed_valid_until")
            self.composed_valid_until = (
                float(deadline) if deadline is not None else None
            )
            self._saved_composed_valid_until = self.composed_valid_until
            self._next_refresh_at = float(saved.get("next_refresh_at", 0))
        except (ValueError, TypeError, KeyError):
            _LOGGER.warning(
                "Ignoring invalid retained artwork for %s", self.entry.entry_id
            )
            self.base = None
            return
        self.art = saved.get("art")
        self.source = saved.get("source")
        self.title = saved.get("title") or "Artwork"
        self.inherit = saved.get("inherit", True)
        self.permanent = saved.get("permanent", self._configured_permanent())
        self.last_signature = saved.get("signature", "")
        self.submitted_hash = saved.get("submitted_hash")
        self.submitted_job = saved.get("submitted_job")
        self.submitted_via_cloud = saved.get("submitted_via_cloud", False)
        # Older versions saved the delivery ID separately. A pending ID is
        # written before POST. Only its receipt or a matching preview proves
        # acceptance locally. Ask the companion about ambiguous candidates.
        if "submitted_job" not in saved and self.submitted_hash and not self.submitted_via_cloud:
            backend = getattr(self.entry.runtime_data, "backend", None)
            if backend is not None:
                pending = backend.pending or {}
                preview = (backend.preview or {}).get("job")
                candidate = pending.get("id") if pending.get("hash") == self.submitted_hash else None
                if candidate and (candidate == preview or isinstance(pending.get("expires_at"), (int, float))):
                    self.submitted_job = candidate
                else:
                    self.legacy_jobs = tuple(job for job in (candidate, preview) if job)
        self.dirty = saved.get("dirty", False)

    async def async_restore_job(self, ident: str) -> None:
        """Keep the verified legacy identity with its composition from now on."""
        self.submitted_job = ident
        self.legacy_jobs = None
        await self._async_save()

    def start(self):
        self._unsub = async_track_time_interval(
            self.hass, self._async_tick, timedelta(seconds=30)
        )

    def shutdown(self):
        if self._unsub:
            self._unsub()
            self._unsub = None

    @property
    def active(self):
        return bool(self.temporary) and time.time() < self.expires_at

    @property
    def holds_playback(self):
        return self.base is not None and self.legacy_jobs is None and (
            self.active
            or self.dirty
            or self.signature(None, True) != self.last_signature
        )

    def _configured_permanent(self):
        manager = get_overlay_manager(self.hass)
        return manager.for_frame(self.entry.entry_id) if manager else []

    def visible(self, inherit=None, refresh=False):
        permanent = (
            (self.permanent if refresh else self._configured_permanent())
            if (self.inherit if inherit is None else inherit)
            else []
        )
        # Earlier entries render on top of later entries in the compositor.
        overlays = [*(self.temporary if self.active else []), *permanent]
        now = dt_util.now()
        return [item for item in overlays if _visible(self.hass, item, now)]

    def signature(self, inherit=None, refresh=False):
        signature = json.dumps(self.visible(inherit, refresh), sort_keys=True)
        return signature + ("|low_battery" if low_battery_warning(self.entry) else "")

    async def async_compose(self, base, art=None, inherit=True, refresh=False):
        self.candidate_valid_until = None
        self.candidate_briefing_valid_until = None
        self.candidate_permanent = (
            self.permanent if refresh else self._configured_permanent()
        )
        overlays = self.visible(inherit, refresh)
        signature = self.signature(inherit, refresh)
        if not overlays and not low_battery_warning(self.entry):
            return base, signature, 0
        from .render.display import _NEUTRAL_OVERRIDES
        from .services import async_convert_for_entry

        from .image_convert import bin_to_png

        # Library previews can be thumbnails. Decode the exact panel pixels so
        # changing overlays cannot resize or soften the already-dithered art.
        width, height, rotation = self._geometry()
        png = await self.hass.async_add_executor_job(
            bin_to_png, base[0], width, height, (-rotation) % 360
        )
        # Every temporary composition expires, even without a briefing widget.
        # Delivery uses this boundary to reserve wake/redraw time on all paths.
        deadlines: list[float] = []
        composed, count = await async_apply_frame_overlays(
            self.hass, self.entry, png, art, overlays=overlays,
            snapshot_deadlines=deadlines,
        )
        self.candidate_briefing_valid_until = min(deadlines) if deadlines else None
        if self.active:
            deadlines.append(self.expires_at)
        self.candidate_valid_until = min(deadlines) if deadlines else None
        rendered = await async_convert_for_entry(
            self.hass, self.entry, composed, _NEUTRAL_OVERRIDES, preprocess=False
        )
        return rendered, signature, count

    async def async_accept(
        self, base, art, title, inherit, signature, content_hash, *,
        via_cloud=False, source=None, submitted_job=None,
    ):
        title = title or "Artwork"
        active = self.active
        permanent_changed = (
            self.candidate_permanent is not None
            and self.permanent != self.candidate_permanent
        )
        if self.candidate_permanent is not None:
            self.permanent = self.candidate_permanent
        dirty = self.signature(inherit, True) != signature
        temporary = self.temporary if active else []
        expires_at = self.expires_at if active else 0
        unchanged = (
            self.base == base
            and not permanent_changed
            and self.art == art
            and self.source == source
            and self.title == title
            and self.inherit == inherit
            and self.last_signature == signature
            and self.submitted_hash == content_hash
            and self.submitted_job == submitted_job
            and self.legacy_jobs is None
            and self.submitted_via_cloud == via_cloud
            and self.dirty == dirty
            and self.temporary == temporary
            and self.expires_at == expires_at
            and self.candidate_valid_until == self._saved_composed_valid_until
        )
        self.base, self.art, self.title, self.inherit = (
            base,
            art,
            title,
            inherit,
        )
        self.source = source
        self.last_signature = signature
        self.submitted_hash = content_hash
        self.submitted_job = submitted_job
        self.legacy_jobs = None
        self.submitted_via_cloud = via_cloud
        self.dirty = dirty
        self.temporary = temporary
        self.expires_at = expires_at
        self.composed_valid_until = self.candidate_valid_until
        if not unchanged:
            await self._async_save()

    async def async_mark_dirty(self, *, clean_job=None, queue_token=None):
        """Persist that the retained artwork needs fresh composition."""
        if self.base is None:
            return
        self.dirty = True
        self._next_refresh_at = 0
        if clean_job is None:
            await self._async_save()
            return

        from .backend_errors import BackendUnavailable

        # Store logs write errors and can defer a save in memory at shutdown.
        # Verify the atomic handoff before the LAN queue gives up its copy.
        digest = hashlib.sha256(self.base[0]).hexdigest()
        snapshot = await self._async_snapshot()
        snapshot.update(submitted_job=clean_job, submitted_hash=digest,
                        submitted_via_cloud=False, migrated_token=queue_token)
        try:
            await self._store.async_save(snapshot)
            saved = await self._store.async_load()
        except (HomeAssistantError, OSError) as err:
            raise BackendUnavailable("Could not save the queued artwork refresh") from err
        if self.hass.is_stopping or saved != snapshot:
            raise BackendUnavailable("Could not verify the queued artwork refresh")
        self.submitted_job, self.submitted_hash = clean_job, digest
        self.submitted_via_cloud = False
        self.legacy_jobs = None
        self.migrated_token = queue_token

    async def async_cloud_withdrawn(self):
        """A cloud-queued composite was withdrawn before reaching the glass."""
        if not self.submitted_via_cloud:
            return
        self.submitted_hash = None
        self.submitted_via_cloud = False
        await self.async_mark_dirty()

    async def _async_snapshot(self) -> dict[str, Any]:
        encoded = (
            await self.hass.async_add_executor_job(
                lambda: base64.b64encode(self.base[0]).decode()
            )
            if self.base
            else ""
        )
        snapshot = {
            "geometry": self._geometry(),
            "base": encoded,
            "mode": self.base[2] if self.base else "none",
            "art": self.art,
            "source": self.source,
            "title": self.title,
            "inherit": self.inherit,
            "permanent": self.permanent,
            "temporary": self.temporary,
            "expires_at": self.expires_at,
            "refresh_interval": self.refresh_interval,
            "composed_valid_until": self.composed_valid_until,
            "next_refresh_at": self._next_refresh_at,
            "signature": self.last_signature,
            "submitted_hash": self.submitted_hash,
            "migrated_token": self.migrated_token,
            "submitted_via_cloud": self.submitted_via_cloud,
            "dirty": self.dirty,
        }
        if self.legacy_jobs is None:
            snapshot["submitted_job"] = self.submitted_job
        return snapshot

    async def _async_save(self):
        await self._store.async_save(await self._async_snapshot())
        self._saved_composed_valid_until = self.composed_valid_until

    async def async_show(
        self,
        overlays,
        duration,
        *,
        preview_only=False,
        refresh_interval=DEFAULT_REFRESH_INTERVAL,
    ):
        if not overlays or len(overlays) > 12:
            raise HomeAssistantError("Choose between one and twelve overlays")
        if isinstance(duration, bool) or not 1 <= duration <= MAX_DURATION:
            raise HomeAssistantError("Duration must be between 1 and 86400 seconds")
        normalized = [normalize_overlay(item) for item in overlays]
        refresh_interval = validate_refresh_interval(refresh_interval)
        async with self.entry.runtime_data.upload_lock:
            if self.base is None:
                raise HomeAssistantError(
                    "The clean artwork is unavailable. Show a picture through Fraimic first."
                )
            previous = (
                self.temporary,
                self.expires_at,
                self.composed_valid_until,
                self.candidate_valid_until,
                self.candidate_permanent,
            )
            self.temporary, self.expires_at = normalized, time.time() + duration
            if preview_only:
                try:
                    rendered, _, count = await self.async_compose(
                        self.base, self.art, self.inherit, True
                    )
                    from .render.display import _set_screen_preview

                    _set_screen_preview(
                        self.entry.runtime_data, rendered[1], rendered[2]
                    )
                    return {
                        "uploaded": False,
                        "preview_only": True,
                        "overlay_count": count,
                    }
                finally:
                    (
                        self.temporary,
                        self.expires_at,
                        self.composed_valid_until,
                        self.candidate_valid_until,
                        self.candidate_permanent,
                    ) = previous
            self.dirty = True
            self.refresh_interval = refresh_interval
            self._next_refresh_at = 0
            await self._async_save()
        return await self.async_refresh()

    async def async_update(self, overlays=None):
        """Replace supplied content or reread live widgets without renewing expiry.

        Literal text is a snapshot, so HA can replace it through this action.
        Entity-backed widgets and templates are reread automatically.
        """
        if overlays is not None and (not overlays or len(overlays) > 12):
            raise HomeAssistantError("Choose between one and twelve overlays")
        normalized = (
            [normalize_overlay(item) for item in overlays]
            if overlays is not None
            else None
        )
        async with self.entry.runtime_data.upload_lock:
            if not self.active:
                return {"uploaded": False, "active": False}
            if normalized is not None:
                self.temporary = normalized
            self.dirty = True
            await self._async_save()
        if time.time() < max(self._retry_at, self._next_refresh_at):
            return {"uploaded": False, "deferred": True, "active": True}
        return await self.async_refresh()

    async def async_clear(self):
        async with self.entry.runtime_data.upload_lock:
            self.temporary = []
            self.expires_at = 0
            self.dirty = (
                self.base is not None and self.signature(None, True) != self.last_signature
            )
            await self._async_save()
        return await self.async_refresh() if self.dirty else {"uploaded": False}

    async def async_refresh(self, *, apply_settings=False):
        runtime = self.entry.runtime_data
        if apply_settings:
            async with runtime.upload_lock:
                if self.base is not None:
                    self.permanent = self._configured_permanent()
                    self.dirty = True
                    await self._async_save()
        if self.base is None:
            raise HomeAssistantError(
                "The clean artwork is unavailable. Show a picture through Fraimic first."
            )
        scheduler = runtime.scheduler
        if self._refreshing or (
            scheduler and (scheduler.busy or scheduler.external_upload_active)
        ):
            await self.async_mark_dirty()
            return {"uploaded": False, "deferred": True}
        from .services import async_render_and_upload

        self._refreshing = True
        self._last_refresh_started_at = time.time()
        self._next_refresh_at = self._last_refresh_started_at + max(60, self.refresh_interval)
        if scheduler:
            scheduler.begin_external_upload()
        failed = False
        try:
            # Read the retained base under the upload lock, after any preceding
            # manual artwork change. Never queue a time-sensitive rendered image.
            result = await async_render_and_upload(
                self.hass,
                self.entry,
                b"",
                hold_playlist=False,
                trigger=TRIGGER_OVERLAY,
                overlay_refresh=True,
            )
            if (
                self.base is not None
                and not result.get("displayed")
                and not result.get("cloud_queued")
                and not result.get("backend_queued")
                and not result.get("unchanged")
            ):
                self.dirty = True
            return {key: value for key, value in result.items() if key != "preview_png"}
        except HomeAssistantError:
            # A status poll can retire the picture while we wait for the lock.
            if self.base is not None:
                self.dirty = True
                failed = True
            raise
        finally:
            self._retry_at = time.time() + 60
            if failed:
                self._next_refresh_at = self._retry_at
            self._refreshing = False
            if scheduler:
                scheduler.finish_external_upload(uploaded=False, hold=False)

    async def _async_tick(self, _now=None):
        now = time.time()
        expired = bool(self.temporary) and now >= self.expires_at
        valid_until = self.composed_valid_until
        briefing_due = valid_until is not None and now >= valid_until
        newly_expired = (
            expired and self.expires_at > self._last_refresh_started_at
        ) or (
            valid_until is not None
            and briefing_due
            and valid_until > self._last_refresh_started_at
        )
        if (
            self.base is None
            or self.legacy_jobs is not None
            or self._refreshing
            or (now < self._retry_at and not newly_expired)
        ):
            return
        changed = self.signature(None, True) != self.last_signature
        refresh_due = (
            self.active
            and (
                briefing_due
                or (self.refresh_interval and now >= self._next_refresh_at)
            )
        )
        # Content updates coalesce until the next refresh. Expiry/visibility
        # changes still remove the overlay even with periodic refresh disabled.
        if (
            self.active
            and now < self._next_refresh_at
            and not briefing_due
            and not changed
        ):
            return
        if not self.dirty and not changed and not refresh_due:
            return
        try:
            await self.async_refresh()
        except HomeAssistantError as err:
            _LOGGER.debug(
                "Overlay refresh deferred for %s: %s", self.entry.entry_id, err
            )

    async def async_recompose_pending(self, pending):
        """Refresh a queued composite at delivery time, including after expiry."""
        if self.base is None or pending.get("content_hash") != self.submitted_hash:
            return None
        rendered, signature, count = await self.async_compose(
            self.base, self.art, self.inherit, True
        )
        return rendered, signature, count

    async def async_invalidate(self, *, upload_lock_held=False):
        """An untracked device refresh replaced the retained artwork."""
        async with (
            nullcontext()
            if upload_lock_held
            else self.entry.runtime_data.upload_lock
        ):
            self.base = None
            self.submitted_hash = None
            self.submitted_job = None
            self.legacy_jobs = None
            self.submitted_via_cloud = False
            self.dirty = False
            self.temporary = []
            self.expires_at = 0
            await self._async_save()
