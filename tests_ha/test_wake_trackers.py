"""Network trackers as wake hints: only the frame's HTTP answer counts."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import timedelta
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

import pytest
from homeassistant.const import CONF_HOST
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)

from custom_components.fraimic import wake_trackers
from custom_components.fraimic.api import FraimicClient, FraimicConnectionError
from custom_components.fraimic.const import (
    CONF_DELIVERY_MODE,
    CONF_HEIGHT,
    CONF_POWER_MODE,
    CONF_WIDTH,
    DELIVERY_BACKEND,
    DOMAIN,
    POWER_MODE_MINIMUM,
)
from custom_components.fraimic.coordinator import FraimicDataUpdateCoordinator
from custom_components.fraimic.local_backend import (
    CONF_BACKEND_TOKEN,
    CONF_BACKEND_URL,
    LocalBackend,
)
from custom_components.fraimic.power import TRIGGER_MANUAL

from .conftest import DEVICE_KEY, HOST, setup_entry

TRACKER = "device_tracker.frame"
ASLEEP = FraimicConnectionError("asleep")


@pytest.fixture(autouse=True)
def no_retry_wait() -> object:
    with patch.object(wake_trackers, "CHECK_EVERY", 0):
        yield


def _minimum_entry(**options: object) -> MockConfigEntry:
    """A frame Home Assistant never polls by itself."""
    return MockConfigEntry(
        domain=DOMAIN,
        version=3,
        unique_id=DEVICE_KEY,
        data={CONF_HOST: HOST, CONF_WIDTH: 1600, CONF_HEIGHT: 1200},
        options={CONF_POWER_MODE: POWER_MODE_MINIMUM, **options},
    )


@pytest.fixture
async def entry(
    hass: HomeAssistant, frame_client: dict[str, AsyncMock], tmp_path: Path
) -> MockConfigEntry:
    hass.config.config_dir = str(tmp_path)
    entry = _minimum_entry()
    await setup_entry(hass, entry)
    return entry


def _come_home(hass: HomeAssistant, entity_id: str = TRACKER, ip: str = HOST) -> None:
    hass.states.async_set(entity_id, "not_home", {"ip": ip})
    hass.states.async_set(entity_id, "home", {"ip": ip})


async def _until(hass: HomeAssistant, done: Callable[[], bool]) -> None:
    """Run the loop until ``done``; the integration's own workers never finish."""
    for _ in range(500):
        await hass.async_block_till_done()
        if done():
            return
        await asyncio.sleep(0)
    raise AssertionError("never settled")


async def _settle(hass: HomeAssistant) -> None:
    for _ in range(20):
        await hass.async_block_till_done()
        await asyncio.sleep(0)


async def test_matching_tracker_coming_home_polls_the_frame(
    hass: HomeAssistant, entry: MockConfigEntry, frame_client: dict[str, AsyncMock]
) -> None:
    coordinator = entry.runtime_data.coordinator
    frame_client["get_info"].assert_not_awaited()
    polls_heard: list[int] = []
    coordinator.async_add_listener(
        lambda: polls_heard.append(frame_client["get_info"].await_count)
    )

    _come_home(hass)
    await _until(hass, lambda: frame_client["get_info"].await_count == 1)
    await _settle(hass)

    frame_client["get_battery"].assert_awaited_once_with(
        timeout=wake_trackers.CHECK_TIMEOUT
    )
    # Listeners can take the upload lock, which would skip the poll as busy.
    assert polls_heard[0] == 1
    assert coordinator.frame_online
    assert coordinator.data["battery"]["percent"] == 81


@pytest.mark.parametrize("silence", [ASLEEP, TimeoutError()], ids=["asleep", "stalled"])
async def test_silent_frame_changes_nothing(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    frame_client: dict[str, AsyncMock],
    silence: Exception,
) -> None:
    """A tracker's word alone never reaches the send queue or scheduler."""
    coordinator = entry.runtime_data.coordinator
    coordinator.frame_online = True  # stale: nothing has polled it since
    frame_client["get_battery"].side_effect = silence
    listener = Mock()
    coordinator.async_add_listener(listener)

    _come_home(hass)
    await _until(
        hass,
        lambda: frame_client["get_battery"].await_count == wake_trackers.CHECK_TRIES,
    )
    await _settle(hass)

    listener.assert_not_called()
    frame_client["get_info"].assert_not_awaited()
    assert coordinator.frame_online
    assert coordinator.consecutive_failures == 0


async def test_only_a_matching_tracker_coming_home_counts(
    hass: HomeAssistant, entry: MockConfigEntry, frame_client: dict[str, AsyncMock]
) -> None:
    _come_home(hass, "device_tracker.phone", "192.168.1.77")
    await _settle(hass)
    frame_client["get_battery"].assert_not_awaited()

    hass.states.async_set(TRACKER, "home", {"ip": HOST})
    await _until(hass, lambda: frame_client["get_info"].await_count == 1)
    await _settle(hass)
    frame_client["get_battery"].reset_mock()

    # Still home with new attributes, then gone: neither is a wake.
    with patch.object(wake_trackers, "MIN_INTERVAL", 0):
        hass.states.async_set(TRACKER, "home", {"ip": HOST, "essid": "HomeNet"})
        hass.states.async_set(TRACKER, "not_home", {"ip": HOST})
        await _settle(hass)

    frame_client["get_battery"].assert_not_awaited()


async def test_flapping_tracker_is_checked_once_per_interval(
    hass: HomeAssistant, entry: MockConfigEntry, frame_client: dict[str, AsyncMock]
) -> None:
    frame_client["get_battery"].side_effect = ASLEEP
    tries = wake_trackers.CHECK_TRIES

    for _ in range(5):
        _come_home(hass)
    await _until(hass, lambda: frame_client["get_battery"].await_count == tries)
    await _settle(hass)
    assert frame_client["get_battery"].await_count == tries

    # The flaps inside the interval are answered by one check when it ends.
    async_fire_time_changed(
        hass, dt_util.utcnow() + timedelta(seconds=wake_trackers.MIN_INTERVAL + 1)
    )
    await _until(hass, lambda: frame_client["get_battery"].await_count == 2 * tries)
    await _settle(hass)
    assert frame_client["get_battery"].await_count == 2 * tries


async def test_wrong_frame_at_the_host_is_asked_for_its_identity(
    hass: HomeAssistant, entry: MockConfigEntry, frame_client: dict[str, AsyncMock]
) -> None:
    """The client refuses /api/battery there; a silent host still counts nothing."""
    coordinator = entry.runtime_data.coordinator
    entry.runtime_data.client.wrong_device = "fk_other"
    frame_client["get_info"].side_effect = ASLEEP
    tries = wake_trackers.CHECK_TRIES

    with patch.object(
        FraimicDataUpdateCoordinator, "_async_rediscover", AsyncMock()
    ) as rediscover:
        _come_home(hass)
        await _until(hass, lambda: frame_client["get_info"].await_count == tries)
        await _settle(hass)

        assert coordinator.consecutive_failures == 0
        # The tracker saw ours somewhere, and it is not at this address.
        rediscover.assert_awaited_once()

        frame_client["get_info"].side_effect = None
        with patch.object(wake_trackers, "MIN_INTERVAL", 0):
            _come_home(hass)
            await _until(hass, lambda: entry.runtime_data.client.wrong_device is None)

    frame_client["get_battery"].assert_not_awaited()
    assert coordinator.frame_online


async def test_busy_frame_is_asked_once_it_is_free(
    hass: HomeAssistant, entry: MockConfigEntry, frame_client: dict[str, AsyncMock]
) -> None:
    lock = entry.runtime_data.upload_lock
    await lock.acquire()  # an upload has the frame's one HTTP task

    _come_home(hass)
    await _settle(hass)
    frame_client["get_battery"].assert_not_awaited()

    lock.release()
    await _until(hass, lambda: frame_client["get_info"].await_count == 1)


async def test_hint_at_the_end_of_the_interval_follows_a_running_check(
    hass: HomeAssistant, entry: MockConfigEntry, frame_client: dict[str, AsyncMock]
) -> None:
    lock = entry.runtime_data.upload_lock
    await lock.acquire()  # keeps the first check waiting past the interval
    later = dt_util.utcnow() + timedelta(seconds=wake_trackers.MIN_INTERVAL + 1)

    with patch.object(wake_trackers, "CHECK_EVERY", 1):
        _come_home(hass)
        _come_home(hass)
        await _settle(hass)
        async_fire_time_changed(hass, later)
        await _settle(hass)

        lock.release()
        await _until(hass, lambda: frame_client["get_info"].await_count == 1)
        async_fire_time_changed(hass, later + timedelta(seconds=2))
        await _until(hass, lambda: frame_client["get_battery"].await_count == 2)


@pytest.mark.parametrize("owner", ["awake_window", "native_wake"])
async def test_tracker_does_not_contact_a_frame_it_must_leave_alone(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    frame_client: dict[str, AsyncMock],
    owner: str,
) -> None:
    runtime = entry.runtime_data
    if owner == "awake_window":
        runtime.awake_window = Mock(resting=True)  # sleeping between windows
    else:
        runtime.wakes._catching = True  # the scheduled wake's own probes run

    _come_home(hass)
    await _settle(hass)

    frame_client["get_battery"].assert_not_awaited()
    frame_client["get_info"].assert_not_awaited()


async def test_backend_frames_are_not_watched(
    hass: HomeAssistant, frame_client: dict[str, AsyncMock], tmp_path: Path
) -> None:
    hass.config.config_dir = str(tmp_path)
    entry = _minimum_entry(
        **{
            CONF_DELIVERY_MODE: DELIVERY_BACKEND,
            CONF_BACKEND_URL: "http://companion.example:8443",
            CONF_BACKEND_TOKEN: "private-fixture-bridge-token" * 2,
        }
    )
    with patch.object(
        LocalBackend, "request", AsyncMock(return_value={"busy": False, "jobs": []})
    ):
        await setup_entry(hass, entry)
        _come_home(hass)
        await _settle(hass)

    frame_client["get_battery"].assert_not_awaited()


async def test_tracker_home_at_startup_checks_an_unpolled_frame(
    hass: HomeAssistant, frame_client: dict[str, AsyncMock], tmp_path: Path
) -> None:
    hass.config.config_dir = str(tmp_path)
    hass.states.async_set(TRACKER, "home", {"ip": HOST})

    await setup_entry(hass, _minimum_entry())

    await _until(hass, lambda: frame_client["get_info"].await_count == 1)


async def test_queued_send_waits_for_the_frame_to_answer(
    hass: HomeAssistant, entry: MockConfigEntry, frame_client: dict[str, AsyncMock]
) -> None:
    """An upload timeout would clear the queue, so no upload on a hint alone."""
    queue = entry.runtime_data.send_queue
    frame_client["get_battery"].side_effect = ASLEEP
    with (
        patch.object(FraimicClient, "upload_image", AsyncMock()) as upload,
        patch.object(wake_trackers, "MIN_INTERVAL", 0),
    ):
        await queue.async_queue_deferred(
            bytes(960_000), None, "none", "Art", "hash", TRIGGER_MANUAL
        )
        _come_home(hass)
        await _until(
            hass,
            lambda: frame_client["get_battery"].await_count
            == wake_trackers.CHECK_TRIES,
        )
        await _settle(hass)
        upload.assert_not_awaited()
        assert queue.pending is not None

        frame_client["get_battery"].side_effect = None
        _come_home(hass)
        await _until(hass, lambda: queue.pending is None)
        upload.assert_awaited_once()
