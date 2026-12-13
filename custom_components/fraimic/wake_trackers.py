"""Notice a wake through the network trackers Home Assistant already has.

A sleeping frame answers HTTP for a couple of minutes per wake, Minimum power
mode never polls and Balanced polls hourly. A ``device_tracker`` for the frame
(a router integration, or Ping with its tracker entity enabled) sees it join
the network without Home Assistant sending the frame anything.

A tracker is only a hint. When one matching the frame's IP or MAC goes
``home``, the coordinator asks the frame over HTTP. Only its answer marks it
online, and the send queue, scheduler and native wakes react to that poll like
any other. A frame that stays silent changes nothing, and ``not_home`` is
ignored: trackers lag by minutes, so only a failed request says it sleeps.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import TYPE_CHECKING, Any

from homeassistant.const import EVENT_STATE_CHANGED, STATE_HOME
from homeassistant.core import (
    Event,
    EventStateChangedData,
    HomeAssistant,
    State,
    callback,
)
from homeassistant.helpers.event import async_call_later

from .power import tracker_matches_frame

if TYPE_CHECKING:
    from collections.abc import Callable

    from .coordinator import FraimicConfigEntry
    from .native_wakes import NativeWakes

_LOGGER = logging.getLogger(__name__)

# A tracker can report the frame before its HTTP server listens.
CHECK_TRIES = 3
CHECK_EVERY = 5
CHECK_TIMEOUT = 3
# Seconds between checks, however often a tracker flaps. A hint inside the
# interval is checked when it ends, so a wake is late rather than missed.
MIN_INTERVAL = 30


@callback
def _is_tracker(data: EventStateChangedData) -> bool:
    return data["entity_id"].startswith("device_tracker.")


class WakeTrackers:
    """Checks one frame when a tracker that matches it comes home."""

    def __init__(
        self, hass: HomeAssistant, entry: FraimicConfigEntry, wakes: NativeWakes
    ) -> None:
        self._hass = hass
        self._entry = entry
        # Not ``runtime.wakes``: that is unset while a frame that left local
        # delivery still has its old schedule caught once, to clear it.
        self._wakes = wakes
        self._unsub_states: Callable[[], None] | None = None
        self._unsub_later: Callable[[], None] | None = None
        self._checking = False
        self._last_check: float | None = None

    @callback
    def start(self) -> None:
        self._unsub_states = self._hass.bus.async_listen(
            EVENT_STATE_CHANGED, self._state_changed, event_filter=_is_tracker
        )
        if self._entry.runtime_data.coordinator.frame_online:
            return
        # No startup poll reached it (Minimum mode makes none), yet a tracker
        # that is already home will not report it again.
        if any(
            state.state == STATE_HOME and self._matches(state)
            for state in self._hass.states.async_all("device_tracker")
        ):
            self._hint()

    @callback
    def stop(self) -> None:
        if self._unsub_states is not None:
            self._unsub_states()
            self._unsub_states = None
        if self._unsub_later is not None:
            self._unsub_later()
            self._unsub_later = None

    def _matches(self, state: State) -> bool:
        runtime = self._entry.runtime_data
        return tracker_matches_frame(
            runtime.client.host,
            runtime.coordinator.data,
            state.entity_id,
            dict(state.attributes),
        )

    @callback
    def _state_changed(self, event: Event[EventStateChangedData]) -> None:
        new, old = event.data["new_state"], event.data["old_state"]
        if new is None or new.state != STATE_HOME:
            return
        if old is not None and old.state == STATE_HOME:
            return  # attributes changed; it was home already
        if self._matches(new):
            _LOGGER.debug("%s saw %s join the network", new.entity_id, self._entry.title)
            self._hint()

    @callback
    def _hint(self) -> None:
        """Check the frame now, or when the minimum interval has passed."""
        if self._unsub_later is not None:
            return
        wait = (
            0
            if self._last_check is None
            else self._last_check + MIN_INTERVAL - time.monotonic()
        )
        if wait > 0:
            self._unsub_later = async_call_later(self._hass, wait, self._start_check)
        else:
            self._start_check()

    @callback
    def _start_check(self, _now: Any = None) -> None:
        self._unsub_later = None
        if self._checking:
            # A check that outlasted the interval; this hint follows it.
            self._unsub_later = async_call_later(
                self._hass, CHECK_EVERY, self._start_check
            )
            return
        self._checking = True
        self._last_check = time.monotonic()
        self._entry.async_create_background_task(
            self._hass,
            self._async_check(),
            f"fraimic-tracker-check-{self._entry.entry_id}",
        )

    def _hands_off(self) -> bool:
        """The frame must not be contacted, or its wake is being handled."""
        window = self._entry.runtime_data.awake_window
        return (window is not None and window.resting) or self._wakes.catching

    async def _async_check(self) -> None:
        runtime = self._entry.runtime_data
        coordinator = runtime.coordinator
        try:
            for attempt in range(CHECK_TRIES):
                if attempt:
                    await asyncio.sleep(CHECK_EVERY)
                async with runtime.upload_lock:
                    pass  # the frame serves one request at a time
                if self._hands_off() or await coordinator.async_confirm_awake(
                    timeout=CHECK_TIMEOUT
                ):
                    return
        finally:
            self._checking = False
