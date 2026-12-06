"""Lightweight async client for the Fraimic E-Ink Canvas REST API.

The frame exposes an unauthenticated HTTP API on the local network. See the
official "Fraimic REST API Guide" (firmware v0.2.16) for the full contract.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from typing import Any

import aiohttp

from .const import (
    DEFAULT_TIMEOUT,
    LARGE_FRAME_BIN_SIZE,
    LARGE_FRAME_UPLOAD_TIMEOUT,
    MAX_BIN_SIZE,
    RENDER_SETTLE_LARGE,
    RENDER_SETTLE_STANDARD,
    SLOW_UPLOAD_REPLY,
    UPLOAD_TIMEOUT,
)

_LOGGER = logging.getLogger(__name__)


class FraimicError(Exception):
    """Base error for the Fraimic API."""


class FraimicConnectionError(FraimicError):
    """Raised when the frame cannot be reached.

    This is the normal state while the frame is in deep sleep — it is then
    completely unreachable on the network until tapped awake.
    """


class FraimicTimeoutError(FraimicConnectionError):
    """Raised when a request timed out.

    Distinct from other connection errors because a timed-out *upload* is not
    a confirmed failure: the firmware can block the HTTP response for the full
    ~30 s redraw after accepting the image, so the upload may well have
    succeeded. Callers must never blindly retry an upload on this error — a
    retry would double-redraw the (slow, visible) panel.
    """


class FraimicWrongDeviceError(FraimicConnectionError):
    """Raised while a different frame answers at this entry's host.

    Stock frames all claim ``fraimic.local`` and DHCP can hand a sleeping
    frame's address to another one. The entry's own frame is then not
    reachable here, so its sends wait (or queue) as for a sleeping frame.
    """


class FraimicSleepingError(FraimicConnectionError):
    """The frame refused an upload because it has started going to sleep.

    Firmware 0.2.31 answers ``503 {"error": "sleeping"}`` near the end of a
    wake. Nothing was accepted, so the image waits for the next wake.
    """


class FraimicApiError(FraimicError):
    """Raised when the frame returns an error response.

    Attributes:
        status: HTTP status code.
        error: The ``error`` field from the JSON body, if any.
    """

    def __init__(self, message: str, *, status: int | None = None, error: str | None = None) -> None:
        super().__init__(message)
        self.status = status
        self.error = error


# Firmware command refusals with a clearer meaning than the raw error code.
COMMAND_ERROR_MESSAGES = {
    # Large firmware only (Standard 0.2.28 has no such guard): a voice
    # recording or an LED workflow, such as a maintenance redraw, is running.
    "device_busy": (
        "The frame is busy with a voice recording or its own redraw. "
        "Try again in a minute."
    ),
    "charging_cable_connected": (
        "The frame won't sleep while it reports a charging cable plugged in."
    ),
}


def command_error_message(err: FraimicError) -> str:
    """User-facing text for a failed restart, sleep or refresh command."""
    if isinstance(err, FraimicApiError) and err.error in COMMAND_ERROR_MESSAGES:
        return COMMAND_ERROR_MESSAGES[err.error]
    return str(err)


# The album proxy copies at most this many ID bytes and drops the rest.
MAX_ALBUM_ID_BYTES = 127

# First firmware verified (on real hardware) to accept POST /api/image with an
# application/octet-stream body. Older firmware (0.2.21) answered 501 and hung.
MIN_API_IMAGE_FIRMWARE = (0, 2, 28)

# Firmware-side (rate-limited) password gate on the /logs and /dev pages —
# literally "debug" reversed. Unlocks the Info-level log lines; Warning/Error
# are served without it. Verified on fw 0.2.21 and 0.2.28.
LOG_VERBOSE_PASSWORD = "gubed"


def parse_firmware(version: Any) -> tuple[int, ...] | None:
    """Parse a firmware string like ``0.2.28`` / ``v0.2.28`` into an int tuple."""
    if not isinstance(version, str):
        return None
    parts = version.strip().lstrip("vV").split(".")
    try:
        return tuple(int(p) for p in parts)
    except ValueError:
        return None


def firmware_supports_api_image(version: Any) -> bool:
    """True when this firmware's ``POST /api/image`` is safe to use.

    Verified on real hardware: 0.2.28 accepts an octet-stream body and returns
    structured errors; 0.2.21 answered 501 and wedged the HTTP server. Unknown
    or unparsable versions stay on the multipart ``/upload`` path, which works
    on every firmware seen so far.
    """
    parsed = parse_firmware(version)
    return parsed is not None and parsed >= MIN_API_IMAGE_FIRMWARE


def normalize_host(host: str) -> str:
    """Return a bare host (no scheme, no trailing slash) from user input."""
    host = host.strip()
    for prefix in ("http://", "https://"):
        if host.lower().startswith(prefix):
            host = host[len(prefix) :]
            break
    return host.strip("/")


class FraimicClient:
    """Talks to a single Fraimic frame."""

    def __init__(
        self,
        host: str,
        session: aiohttp.ClientSession,
        *,
        bin_size: int | None = None,
    ) -> None:
        self._host = normalize_host(host)
        # The panel's exact packed size. The firmware only rejects oversized
        # bodies: a short one is cached as last_image.bin and drawn with a
        # stale tail, or not at all, while the reply still says "rendering".
        self.bin_size = bin_size
        # Until when an accepted upload or refresh may still be drawing.
        # Uploads, sleep, restart and refresh wait for it: the firmware
        # neither protects the buffer being drawn nor joins the render.
        self.render_busy_until = 0.0
        self._command_lock = asyncio.Lock()
        self._render_settle = (
            RENDER_SETTLE_LARGE if bin_size == LARGE_FRAME_BIN_SIZE else RENDER_SETTLE_STANDARD
        )
        # Uploads go to POST /api/image (octet-stream) when the coordinator has
        # confirmed a firmware that supports it, else multipart /upload. False
        # until the first successful poll (e.g. frame asleep at startup).
        self.prefer_api_image = False
        # Epoch of the frame's latest HTTP response of any status. An error
        # response still proves the frame is awake and reachable.
        self.last_response: float | None = None
        # Called after every response; the coordinator persists the contact.
        self.on_response: Callable[[], None] | None = None
        # Set by the coordinator while another frame's device_key answers at
        # this host: every request except the identity poll is refused, and
        # responses don't count as contact with this entry's frame.
        self.wrong_device: str | None = None
        self.backend_managed = False
        self._session = session
        # Bracket bare IPv6 literals (2+ colons, not already bracketed) so the URL
        # is valid; a normal "host" or "host:port" is left untouched.
        url_host = self._host
        if url_host.count(":") >= 2 and not url_host.startswith("["):
            url_host = f"[{url_host}]"
        self._base = f"http://{url_host}"

    @property
    def host(self) -> str:
        """Return the normalized host."""
        return self._host

    def mark_rendering(self) -> None:
        """Note that the panel may be drawing from now on."""
        self.render_busy_until = time.time() + self._render_settle

    async def wait_for_render(self) -> None:
        """Sleep until a previous upload's render has had time to finish."""
        delay = self.render_busy_until - time.time()
        if delay > 0:
            _LOGGER.debug("Waiting %.0f s for %s to finish drawing", delay, self._host)
            await asyncio.sleep(delay)

    async def _request(self, method: str, path: str, **kwargs: Any) -> aiohttp.ClientResponse:
        if self.backend_managed and method == "POST" and path in {
            "/api/image", "/upload", "/api/refresh", "/api/sleep", "/api/restart",
        }:
            raise FraimicApiError(
                "The local backend owns delivery; LAN redraw and power commands are disabled"
            )
        if self.wrong_device is not None and path != "/api/info":
            raise FraimicWrongDeviceError(
                f"A different frame answers at {self._host}"
            )
        url = f"{self._base}{path}"
        timeout = aiohttp.ClientTimeout(total=kwargs.pop("timeout", DEFAULT_TIMEOUT))
        try:
            resp = await self._session.request(method, url, timeout=timeout, **kwargs)
        except asyncio.TimeoutError as err:
            raise FraimicTimeoutError(
                f"Request to Fraimic at {self._host} timed out"
            ) from err
        except aiohttp.ClientConnectionError as err:
            raise FraimicConnectionError(f"Cannot reach Fraimic at {self._host}: {err}") from err
        except aiohttp.ClientError as err:
            raise FraimicError(f"Unexpected error talking to {self._host}: {err}") from err
        if self.wrong_device is None:
            self.last_response = time.time()
            if self.on_response is not None:
                self.on_response()
        return resp

    async def _json(self, method: str, path: str, **kwargs: Any) -> dict[str, Any]:
        resp = await self._request(method, path, **kwargs)
        async with resp:
            try:
                data = await resp.json(content_type=None)
            except asyncio.TimeoutError as err:
                # Headers arrived, then the body stalled past the timeout.
                raise FraimicTimeoutError(
                    f"Reply from Fraimic at {self._host} timed out"
                ) from err
            except (aiohttp.ClientError, ValueError):
                data = None
            if resp.status >= 400:
                error = data.get("error") if isinstance(data, dict) else None
                raise FraimicApiError(
                    f"{method} {path} returned HTTP {resp.status}"
                    + (f" ({error})" if error else ""),
                    status=resp.status,
                    error=error,
                )
            if not isinstance(data, dict):
                raise FraimicError(f"{method} {path} returned a non-JSON body")
            return data

    async def get_info(self, *, timeout: float = DEFAULT_TIMEOUT) -> dict[str, Any]:
        """Return the full device snapshot from ``GET /api/info``."""
        return await self._json("GET", "/api/info", timeout=timeout)

    async def get_info_page(self) -> str:
        """Return the raw ``GET /info`` HTML admin page.

        Carries panel size and battery-health data absent from the JSON API;
        parsed by ``info_page.parse_info_page()``.
        """
        return await self._text("/info")

    async def get_wifi_stats(self) -> str:
        """Return the ``GET /wifi-stats`` HTML (association and failover history).

        Diagnostics only: it updates the frame's activity timer, so polling it
        would keep the frame awake.
        """
        return await self._text("/wifi-stats")

    async def check_internet(self) -> dict[str, Any]:
        """Run the frame's ``GET /check-internet`` TCP probe of ``8.8.8.8:53``.

        Diagnostics only, like ``get_wifi_stats``. ``{"reachable": bool}``.
        """
        return await self._json("GET", "/check-internet", timeout=15)

    async def _text(self, path: str) -> str:
        resp = await self._request("GET", path)
        async with resp:
            if resp.status >= 400:
                raise FraimicApiError(
                    f"GET {path} returned HTTP {resp.status}", status=resp.status
                )
            return await resp.text()

    async def get_logs(self, *, verbose: bool = True) -> str:
        """Return the raw ``GET /logs`` HTML admin page (ESP-IDF log viewer).

        Warning/Error lines are always present; ``verbose`` also fetches the
        Info level, which the firmware only serves after the ``gubed`` password
        gate. That gate is a ``POST /logs`` with ``password=gubed`` which sets a
        ``debug_session`` cookie (``Path=/logs``); we capture it and replay it
        on the follow-up ``GET`` rather than touching the shared session jar.
        A failed unlock simply yields the Warning/Error view. Parsed by
        ``log_page.parse_logs_page()``.
        """
        cookie: str | None = None
        if verbose:
            try:
                resp = await self._request(
                    "POST",
                    "/logs",
                    data={"password": LOG_VERBOSE_PASSWORD},
                    allow_redirects=False,
                )
                async with resp:
                    set_cookie = resp.headers.get("Set-Cookie", "")
                    if "debug_session" in set_cookie:
                        cookie = set_cookie.split(";", 1)[0]
            except FraimicError:
                # Unlock is best-effort; fall through to the unauthenticated view.
                cookie = None

        headers = {"Cookie": cookie} if cookie else None
        resp = await self._request("GET", "/logs", headers=headers)
        async with resp:
            if resp.status >= 400:
                raise FraimicApiError(
                    f"GET /logs returned HTTP {resp.status}", status=resp.status
                )
            return await resp.text()

    async def clear_logs(self) -> None:
        """Clear the frame's captured logs (``POST /logs/action`` action=clear)."""
        resp = await self._request(
            "POST",
            "/logs/action",
            data={"action": "clear"},
            allow_redirects=False,
        )
        async with resp:
            if resp.status >= 400:
                raise FraimicApiError(
                    f"POST /logs/action returned HTTP {resp.status}",
                    status=resp.status,
                )

    async def get_albums(self) -> list[dict[str, Any]]:
        """Return the frame's cloud albums (``GET /api/albums``).

        The frame proxies this to origin.fraimic.com using its own
        device_key, so it only works when the frame has real internet —
        LAN-only frames answer ``502 {"error": "server_unreachable"}``.

        The proxy streams whatever upstream sends: an empty body becomes
        ``{"status": "ok"}``, a read error can end it early, and HTML errors
        are labelled JSON. Anything but an album list is an error.
        """
        data = await self._json("GET", "/api/albums", timeout=30)
        albums = data.get("albums")
        if not isinstance(albums, list) or not all(
            isinstance(album, dict) for album in albums
        ):
            raise FraimicError("GET /api/albums returned no album list")
        return albums

    async def update_album(self, album_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        """Partially edit one album (``PUT /api/albums/{id}``, cloud proxy).

        The cloud does NOT merge the ``schedule`` object — a PUT with a
        partial schedule nulls the omitted fields, so callers must always
        read-modify-write the full schedule shape.

        Raises ``FraimicError`` when the reply isn't that album: the change
        may still have applied, so callers re-read to confirm it.
        """
        if len(album_id.encode()) > MAX_ALBUM_ID_BYTES:
            # The firmware silently cuts longer IDs, which could edit another album.
            raise FraimicError(f"Album ID is longer than {MAX_ALBUM_ID_BYTES} bytes")
        album = await self._json(
            "PUT", f"/api/albums/{album_id}", json=payload, timeout=30
        )
        if str(album.get("id")) != album_id:
            raise FraimicError(f"PUT /api/albums/{album_id} did not return the album")
        return album

    async def get_battery(self, *, timeout: float = DEFAULT_TIMEOUT) -> dict[str, Any]:
        """Return the lightweight battery status from ``GET /api/battery``."""
        return await self._json("GET", "/api/battery", timeout=timeout)

    async def get_wake_schedule(self) -> dict[str, Any]:
        """Return the frame's own wake schedule (``GET /api/wake-schedule``).

        Firmware 0.2.31+; older firmware answers 404. ``next_wakes`` lists the
        next five wakes with the frame's UTC offset, and is empty while the
        schedule is off or the clock is unsynced (``time_valid: false``).
        """
        return await self._json("GET", "/api/wake-schedule")

    async def set_wake_schedule(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Update the wake schedule (``POST /api/wake-schedule``).

        Omitted fields keep their value, and times and an interval replace
        each other. A bad value answers 400 with an ``error`` code and changes
        nothing. Returns the resulting schedule, as ``get_wake_schedule``.
        """
        return await self._json("POST", "/api/wake-schedule", json=payload)

    async def restart(self) -> dict[str, Any]:
        """Reboot the frame (``POST /api/restart``), after any render ends."""
        async with self._command_lock:
            await self.wait_for_render()
            return await self._json("POST", "/api/restart")

    async def sleep(self) -> dict[str, Any]:
        """Request deep sleep (``POST /api/sleep``).

        Blocked while a charging cable is connected; the frame then responds
        with ``{"error": "charging_cable_connected"}``. A ``sleeping`` reply
        only queues the request: the main loop re-checks the cable and can
        decline, and a pending OTA may install first. Waits for any render to
        end first: the pre-sleep routine powers the panel off mid-draw.
        """
        async with self._command_lock:
            await self.wait_for_render()
            return await self._json("POST", "/api/sleep")

    async def refresh(self) -> dict[str, Any]:
        """Trigger a full E-Ink refresh cycle (``POST /api/refresh``).

        Large firmware answers 409 ``device_busy`` during a voice recording
        or an LED workflow; Standard 0.2.28 has no such guard, so this waits
        for any render HA started to end first.
        """
        async with self._command_lock:
            await self.wait_for_render()
            result = await self._json("POST", "/api/refresh")
            self.mark_rendering()
            return result

    async def upload_image(
        self, data: bytes, *, refresh: bool = False, recover: bool = True
    ) -> None:
        """Upload a raw Spectra 6 ``.bin`` image and render it.

        Two firmware-dependent wire paths (both verified on real hardware):

        - Firmware >= 0.2.28 (``prefer_api_image``): ``POST /api/image`` with a
          raw ``application/octet-stream`` body. Returns
          ``{"status": "rendering", "bytes_received": N}`` in ~10 s and gives
          structured errors (``invalid_image_size``, ``unsupported_content_type``).
        - Otherwise: ``POST /upload`` with a ``multipart/form-data`` ``image``
          field — the path the frame's own portal uses, works on every firmware
          seen so far. On firmware 0.2.21, ``/api/image`` instead returned 501
          and hung the device, hence the version gate.

        Either way a successful upload renders the image by itself (~20-30 s),
        so no follow-up ``/api/refresh`` is needed — firing one mid-render just
        gets the connection reset by the busy ESP32. ``refresh`` stays available
        for firmwares that need the explicit kick.

        ``recover`` handles a firmware bug seen repeatedly on real hardware:
        after an aborted/interrupted upload the frame's upload handler wedges —
        upload connections get reset while the rest of the API still answers.
        A device restart clears it, so on a connection-level upload failure we
        restart the frame, wait for it to come back, and retry once.
        """
        if len(data) > MAX_BIN_SIZE:
            raise FraimicError(
                f"Image is {len(data)} bytes; the frame rejects uploads over "
                f"{MAX_BIN_SIZE} bytes"
            )
        if self.bin_size is not None and len(data) != self.bin_size:
            raise FraimicError(
                f"Image is {len(data)} bytes; this frame's panel needs exactly "
                f"{self.bin_size} bytes"
            )

        attempt = self._do_upload_api_image if self.prefer_api_image else self._do_upload
        try:
            await self._timed_attempt(attempt, data)
        except (FraimicWrongDeviceError, FraimicSleepingError):
            # Never restart a frame that isn't this entry's, or one going to sleep.
            raise
        except FraimicTimeoutError:
            # The image may already be drawing; never retry an upload timeout.
            raise
        except FraimicConnectionError:
            if not recover:
                raise
            # The wedge only affects uploads; if the whole frame is down (deep
            # sleep), the restart below fails the same way and we re-raise.
            _LOGGER.warning(
                "Upload to %s failed at the connection level — the frame's "
                "upload handler may be wedged; restarting the frame and "
                "retrying once",
                self._host,
            )
            await self.restart()
            await self._wait_reachable()
            await self._timed_attempt(attempt, data)

        if refresh:
            # A refresh failure is non-fatal (the image is already buffered), but
            # surface it so a silently-not-updating frame is diagnosable.
            try:
                await self.refresh()
            except FraimicError as err:
                _LOGGER.warning("Image uploaded but display refresh failed: %s", err)

    async def _timed_attempt(
        self, attempt: Callable[[bytes], Awaitable[None]], data: bytes
    ) -> None:
        # Keep the request and render-state update atomic with other commands.
        # Recheck the deadline under the lock: another waiter may start a draw.
        async with self._command_lock:
            await self.wait_for_render()
            started = time.monotonic()
            try:
                await attempt(data)
            except (asyncio.CancelledError, FraimicTimeoutError):
                # The frame may have accepted the image before the reply was
                # interrupted. Do not interrupt that draw or retry a timeout.
                self.mark_rendering()
                raise
            except FraimicConnectionError as err:
                # A disconnect after connecting may hide an accepted upload,
                # including on the recovery attempt or with recovery disabled.
                if not isinstance(
                    err, (FraimicWrongDeviceError, FraimicSleepingError)
                ) and not isinstance(err.__cause__, aiohttp.ClientConnectorError):
                    self.mark_rendering()
                raise
            self.mark_rendering()
        elapsed = time.monotonic() - started
        if elapsed > SLOW_UPLOAD_REPLY:
            _LOGGER.warning(
                "%s took %.0f s to accept an upload; a previous render was "
                "probably still running",
                self._host,
                elapsed,
            )

    async def _do_upload_api_image(self, data: bytes) -> None:
        """One ``POST /api/image`` attempt (firmware >= 0.2.28).

        The body must be raw bytes with ``Content-Type: application/octet-stream``
        — anything else (including multipart) gets a 501 ``unsupported_content_type``
        and, for large bodies, briefly wedges the frame's HTTP server because the
        firmware rejects without draining the request.
        """
        resp = await self._request(
            "POST",
            "/api/image",
            data=data,
            headers={"Content-Type": "application/octet-stream"},
            timeout=self._upload_timeout(data),
        )
        async with resp:
            try:
                body = await resp.json(content_type=None)
            except (aiohttp.ClientError, ValueError):
                body = None
            if resp.status >= 400:
                error = body.get("error") if isinstance(body, dict) else None
                if resp.status == 503 and error == "sleeping":
                    raise FraimicSleepingError(f"{self._host} is going to sleep")
                raise FraimicApiError(
                    f"Upload failed with HTTP {resp.status}"
                    + (f" ({error})" if error else ""),
                    status=resp.status,
                    error=error,
                )

    async def _do_upload(self, data: bytes) -> None:
        """One ``POST /upload`` attempt."""
        form = aiohttp.FormData()
        form.add_field(
            "image", data, filename="image.bin", content_type="application/octet-stream"
        )
        resp = await self._request(
            "POST", "/upload", data=form, timeout=self._upload_timeout(data)
        )
        async with resp:
            if resp.status >= 400:
                body = await resp.text()
                raise FraimicApiError(
                    f"Upload failed with HTTP {resp.status}: {body[:200]}",
                    status=resp.status,
                )

    @staticmethod
    def _upload_timeout(data: bytes) -> int:
        """Allow the large panel's multi-stage redraw to finish responding."""
        if len(data) == LARGE_FRAME_BIN_SIZE:
            return LARGE_FRAME_UPLOAD_TIMEOUT
        return UPLOAD_TIMEOUT

    async def _wait_reachable(self, *, attempts: int = 12, delay: float = 5.0) -> None:
        """Poll the lightweight battery endpoint until the frame answers."""
        for _ in range(attempts):
            await asyncio.sleep(delay)
            try:
                await self.get_battery()
            except FraimicError:
                continue
            return
        raise FraimicConnectionError(
            f"Fraimic at {self._host} did not come back after a restart"
        )
