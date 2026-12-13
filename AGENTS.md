# AGENTS.md — Fraimic E-Ink Canvas (Home Assistant integration)

## Contributor pull requests

- PRs from contributors other than `kristofferR` must include `AI models used: None`
  if no AI helped create or edit the contribution. Otherwise, list every
  model used to create or edit code, tests, or PR text by its most specific
  available name and version, for example `AI models used: GPT-6 Astra`.
- Include each model's reasoning level or effort when the tool exposes it, for
  example `Reasoning levels: GPT-6 Astra: high`. If unavailable, say
  `Reasoning levels: Unavailable (not exposed by tool)`. Never guess.
  Missing or unavailable reasoning levels do not block a PR.
- Routine automated review bots need not be listed. Put this disclosure in
  the PR description, never in commit authorship or co-author trailers.

Home Assistant custom integration (domain `fraimic`, `local_polling`) for the Fraimic E-Ink Canvas — a Spectra 6 (6-colour) e-ink art frame. All code lives in `custom_components/fraimic/`.

## Architecture at a glance

| File | Role |
|------|------|
| `__init__.py` | Entry setup/unload. Builds `FraimicClient` + coordinator, stores `FraimicRuntimeData` on `entry.runtime_data`, forwards platforms `[BINARY_SENSOR, BUTTON, IMAGE, MEDIA_PLAYER, SENSOR]`, registers services. Uses non-fatal `async_refresh()` (not first_refresh) so a sleeping frame doesn't abort setup. |
| `api.py` | `FraimicClient` async aiohttp REST client + error classes. The whole frame API surface. |
| `image_convert.py` | The entire image pipeline (decode → orient → fit → preprocess → OKLab dither → `.bin` pack → PNG preview). Pure/CPU-bound, no HA deps, unit-testable. |
| `services.py` | `fraimic.upload_image` service + `async_render_and_upload()` shared render+upload orchestration. |
| `coordinator.py` | Coordinator (polls `/api/info`), `FraimicRuntimeData` (coordinator, client, `preview_image`, `last_preview`), `normalize_info()` (flat/nested firmware JSON → one shape). |
| `entity.py` | `FraimicEntity` base (device_info, model naming from resolution). |
| `config_flow.py` | Config flow (host/zeroconf/DHCP/integration discovery, reconfigure, resolution detect/pick) + options flow (per-frame settings). |
| `discovery.py` | Shared `/24` `/api/info` scan (`async_scan_subnet`) used by IP-change self-healing and the periodic new-frame sweep. |
| `media_player.py` | Display images via media browser / `play_media`; camera snapshot refresh loop. |
| `image.py` | Write-only `image` entity showing the last-uploaded preview PNG. |
| `sensor.py` / `binary_sensor.py` / `button.py` | Description-driven diagnostic entities + Refresh/Sleep/Restart buttons. |
| `diagnostics.py` | Redacted config-entry diagnostics; includes recent `/logs` tail. |
| `info_page.py` | Pure parser for the `/info` HTML admin page (panel size, battery health). |
| `log_page.py` | Pure parser for the `/logs` ESP-IDF viewer (current + previous boot). |
| `cloud.py` | `FraimicCloudClient`: Supabase login (password grant, refresh) + account API (devices, settings, gallery upload, albums). Pure aiohttp. |
| `cloud_delivery.py` | Cloud delivery mode: one HA-owned art album per frame; each render becomes a pure-primary PNG upload and the album's single image; album interval = playlist interval + lead; turns keep-awake off after the first delivery. Planned wakes live on a second, empty wake album. |
| `local_backend.py` / `backend_voice.py` | Opt-in `backend` delivery. Narrow companion bridge, persisted delivery/wake identities, recorded STT/art/Assist jobs, original provenance and frozen results. No provider replay after an uncertain outcome; no transfer claims a physical display. Voice mode `fraimic` answers the companion with 202 `X-Fraimic-Forward`, and the companion repeats only the stock voice calls to Fraimic (presign, signed upload, finalize), never the poll, so no firmware. |
| `companion/` | Standalone aiohttp stock-protocol listener, SQLite transport journal, scoped tickets and TLS reload. Own project/test process: `cd companion && uv run pytest && uv run mypy`. Runbook: `docs/local-backend.md`. |
| `ai_art.py` / `ai_manager.py` / `ai_http.py` | AI art. `ai_art` (HA-free): styles as `{prompt}` templates, frame-shaped sizes, OpenRouter `/api/v1/images` (aspect ratio, resolution, `usage.cost`) and local servers (OpenAI images API or SD WebUI, auto-detected). `ai_manager`: one domain-wide store with every service's settings plus a default, styles, optional AI Task rewrite, the dictation pipeline and per-frame voice settings (not entry options, which reload the frame); saves each picture as a Creation with prompt, model and cost. `ai_http`: panel settings/check/models/create (create may pick another ready service); the key never leaves HA. `fraimic.create_art` reuses it. The panel's Create mic needs no endpoint: it streams PCM through `assist_pipeline/run` (stt to stt) over HA's websocket. |
| `creations.py` | `fraimic.import_creations`: copies the account gallery's voice items (`upload_type == "audio"`) into the library with a `LibraryImage.creation` record (the panel's Creations folder lists every image that has one) (transcript, style, vendor crop/metadata). Dedupes by account id + upload id; re-reads an item for a fresh URL when its signed one expired (403). HA-free. |
| `wake_schedule.py` | HA-free native wake schedules (fw 0.2.31+): validation, frame payloads, shifting HA-zone times onto the frame's clock, art-change slots. |
| `native_wakes.py` | Local frames that sleep between changes: writes the wake schedule when the frame answers, catches each wake (probe, poll, sleep), raises `wake_missed` after two misses. |
| `awake_window.py` | Hybrid awake windows (`set_awake_window`): steer the wake album to just before `start` (5-min standby checks from `standby_from`), keep-awake on, retire pending art and restart the timer wake on the LAN into a normal boot, keep-awake off at `end` with the next wake (or a daily heartbeat) on the wake album. |
| `wake_trackers.py` | Wake hints for LAN-fed frames (local, Hybrid): a `device_tracker` matching the frame's IP/MAC (`power.tracker_matches_frame`; router integrations, Ping) going `home` calls `coordinator.async_confirm_awake` (`/api/battery`, then a poll). Only that HTTP answer marks the frame online and fires data listeners; a silent frame changes nothing and `not_home` is ignored. Up to 3 tries per hint, one check per 30 s, after any holder of `upload_lock`, skipped while an awake window rests or a native wake is being caught. With a wrong frame at the host it asks `/api/info` instead, and a silent host restarts rediscovery. |
| `send_queue.py` | Queued delivery to sleeping frames: persist `.bin`+preview, flush on next successful poll, latest-wins + at-most-once, `send_status` sensor signals. |
| `scheduled_events.py` | One-shot/recurring scheduled sends (`schedule_send` etc.); at-most-once (fire recorded before send), missed one-shots fire on restart. |
| `auto_mode.py` | HA-free auto mode decisions: `AutoSettings` (validated partial updates), weighted `pick_source`, `AutoHistory` repeat avoidance, cadence `next_change`, queue end actions. |
| `auto_sources.py` | Resolves one auto source (shuffle, gallery location, playlist) into a concrete `provider_item`/`library_image` slide. |
| `providers/` | Keyless/keyed online artwork sources. Reframed provides hierarchical Collections/Colors/Tags/Artists/Vertical/Recent browsing. |
| `art_packs.py` / `pack_model.py` | Bundled + community + live Reframed art-pack catalogs. Reframed rows are lazy and resolve at most 24 current images on install. |
| `const.py` | All constants: resolutions, palette, dither modes, preprocessing defaults, config/service keys. |
| `tests/test_image_convert.py` | Standalone pipeline tests (no HA import). |
| `tests_ha/` | Entity-layer tests against a real Home Assistant (see Testing). |

## Frame REST API (`api.py`) — verified on firmware 0.2.21 + 0.2.28

Base `http://{host}`, **unauthenticated**, local HTTP.

- `GET /api/info` — device snapshot (polled). `GET /api/battery` — liveness.
- `GET /info` — HTML admin page; scraped daily for panel size + battery health
  (cycles, SOH, current, temperature) via `info_page.parse_info_page()`.
- `GET/PUT /api/albums` — cloud albums proxied by the frame (needs frame
  internet; LAN-only frames answer 502 `server_unreachable`). Polled every
  30 min; the PUT does NOT merge `schedule` — always read-modify-write it.
- Upload timeouts raise `FraimicTimeoutError` and are never blindly retried:
  the firmware can block the response for the full ~30 s redraw after
  accepting, so a retry could double-redraw the panel.
- `POST /api/restart` / `/api/sleep` (blocked while charging) / `/api/refresh`.
- `POST /api/image` — raw `application/octet-stream` `.bin` body; used on firmware >= 0.2.28.
- `POST /upload` — multipart `image` field; fallback for older/unknown firmware.
- `GET/POST /api/wake-schedule` (fw 0.2.31+) — the frame's own wakes: up to
  four daily times or an interval from its midnight, weekdays, `max_idle`.
  Times are on the frame's zone; replies list `next_wakes` with its offset.
- `GET /test` — HTML web page (open in a browser, not an API call) exposing a
  **factory reset** (wipes frame settings/pairing). Destructive; not wired into
  the integration.

Full local API reference: [`docs/frame-api/routes.md`](docs/frame-api/routes.md).

Hardware quirks the code accounts for:

- **Upload path is firmware-gated** (`client.prefer_api_image`, set by the
  coordinator): fw >= 0.2.28 uses `POST /api/image` octet-stream (structured
  errors: `invalid_image_size`, `unsupported_content_type`); older/unknown fw
  uses `POST /upload` multipart, filename `image.bin`. 90s timeout either way.
  A successful upload renders by itself (~20-30s); no follow-up `/api/refresh`.
- `/api/image` requires `Content-Type: application/octet-stream` exactly —
  multipart or other types get a 501 `unsupported_content_type`, and a large
  rejected body briefly wedges the HTTP server (firmware 0.2.21 wedged hard,
  which is why older firmware stays on `/upload`).
- `upload_image(recover=True)` restarts + retries once on connection-level
  failure (firmware upload-handler wedge), after the failed attempt's
  render window.
- Render-busy window: the reply comes when the render task starts, and the
  firmware neither guards the buffer being drawn nor joins the render on
  sleep/restart. After an accepted upload or refresh the client waits
  `RENDER_SETTLE_STANDARD`/`_LARGE` (60/90 s) before the next upload, sleep,
  restart or refresh (buttons included). LAN sends that queue behind it
  collapse to the newest user-initiated one (`runtime.send_seq`,
  `SKIP_COALESCED`); automatic sends never replace a waiting one.
- One HTTP task with blocking handlers serves every client, so polls, probes
  and on-demand `/info`/`/logs`/album fetches skip the frame while
  `upload_lock` is held (`coordinator.frame_busy`).
- Frame is battery-powered; deep sleep = unreachable (polls fail; entities keep
  last-known values, see availability below).
- `display.last_refresh` tracks only the *scheduled* maintenance cycle, not
  uploads. Maintenance redraws `last_image.bin` (HA's last upload), so it
  keeps the duplicate guard and overlay state.
- `device.local_time` and `display.last/next_refresh` are frame-local time with
  no offset, in the frame's own POSIX timezone (often `EST5EDT`, not HA's).
  The coordinator derives `device.utc_offset_minutes` from synced polls and
  adds epoch `display.*_at` fields; read those, never the strings. Timezone
  differences do not raise repair issues.
- Stock firmware needs TCP `8.8.8.8:53` and NTP even for LAN-only use. A
  `time_unsynced` repair fires after 2 polls unsynced past 5 min uptime;
  AP switches (`wifi.bssid`/`channel` changes) are counted per 24 h.
  `/wifi-stats` and `/check-internet` update the activity timer, so they are
  read only for the diagnostics download.
- A reported charging cable blocks `/api/sleep`. A `phantom_cable` repair
  fires when the cable stays reported while the battery falls 5+ points over
  6+ h (readings at 95 % and above are ignored: the gauge plateaus there).
- Resolution is stored per config entry (`CONF_WIDTH/HEIGHT` in `entry.data`).

## Image pipeline (`image_convert.py`)

Entry point:

```python
convert_image(
    raw, *, width, height, fit, rotate, mode, saturation,
    contrast, sharpen, tone, preview, preview_rotate,
) -> (bin, preview_png, resolved_mode)
```

Convenience: `image_to_bin(...)`.

Highest-level reuse: `services.async_render_and_upload(hass, entry, raw, overrides)` —
hand it encoded image bytes; it resolves per-frame options, runs conversion in an
executor, uploads, and updates the preview.

Pipeline:

1. Decode (HEIC/AVIF via pillow-heif)
2. EXIF transpose
3. Flatten alpha on white
4. Rotate
5. `_auto_mode` classify (before fit)
6. `_fit_image`
7. `_preprocess` (autocontrast → tone LUT → contrast → saturation → unsharp)
8. `_render_indices` (sRGB → linear → OKLab, `_gamut_soft_clamp`, dither)
9. `_pack_nibbles`
10. PNG preview

Dither modes (`const.DITHER_MODES`): `auto` (picks FS for photos, Bayer for flat
graphics), `floyd_steinberg`, `atkinson`, `bayer`, `none`, and opt-in `official`.
The `official` compatibility path replaces steps 6-8 with Fraimic's published
fit/enhancement, pure-primary RGB+luma matching, and left-to-right Atkinson
recipe; it intentionally ignores the normal processing sliders.

### `.bin` format (reverse-engineered, NOT row-major)

Raw headerless 4bpp. The 13.3" layout is `width*height/2` bytes: bottom half
first, then top half; each half column-major, columns left→right scanned
**bottom-up**, two vertically-adjacent pixels per byte (high nibble first).
The 31.5" EL315 is portrait-native 1440x2560 and uses eight padded controller
blocks for an exact 2,304,000-byte payload. Palette position → E Ink nibble
via `SPECTRA6_PANEL_INDEX = (0x0, 0x1, 0x2, 0x3, 0x5, 0x6)` (0x4 unused).

**height must be divisible by 4.** Buffer capped at `MAX_BIN_SIZE` (4 MB).
Uploads must be exactly `frame_bin_size()`: the firmware draws a short body
with a stale tail and caches it. The client refuses other sizes, and the
render caches treat a wrong-size or invalid-nibble `.bin` as a miss
(`image_convert.is_valid_bin`).

Palette is only 6 colours (`SPECTRA6_RGB`): black, white, yellow `#f0e050`,
red `#a02020`, blue `#5080b8`, green `#608050` — *calibrated muted* values,
not primaries.

## Config / options

- Config flow: host (default `fraimic.local`), zeroconf, or DHCP (Fraimic MAC
  OUIs `1CDBD4*`/`3CDC75*`); resolution auto-detect (`FRAME_MODELS`: standard
  1600×1200, large 1440×2560) else user picks; resolution saved to `entry.data`.
- Entry unique_id is the frame's stable `device.device_key` (host as fallback);
  the coordinator backfills it on the first successful poll of older entries,
  but never replaces a device-key unique_id. A `reconfigure` step changes the
  host in place (aborts on device_key mismatch), and discovery of a known
  device_key rewrites the stored host. Setup and reconfigure store the
  frame's reported IP for an mDNS name: every stock frame claims
  `fraimic.local`, and stock firmware advertises no mDNS service.
- Wrong frame at the host: a poll answered with another device_key fails
  without storing data, sets `client.wrong_device` (the client then refuses
  everything but `/api/info`, as `FraimicWrongDeviceError`, a connection
  error so sends queue) and starts rediscovery at once.
- IP-change self-healing: after 3 consecutive failed polls the coordinator
  scans the local /24 (rate-limited to 1/hour, only when the host is an IP
  literal) for the entry's device_key and rewrites `CONF_HOST` on a match.
- New-frame sweep (`discovery.py`): one per HA instance while any entry is
  loaded. Runs once HA has started, then every 20 min (1 s probes, 32
  concurrent), over the private /24s of HA's enabled network adapters.
  Frames whose device_key (or host) matches no entry, ignored ones included,
  become `integration_discovery` flows that wait for confirmation in the
  Discovered card. The `network_scan` option (default on) is global: any
  frame turning it off stops the sweep.
- Options (per frame):
  - `scan_interval` (min 30s)
  - `rotation` (base mount 0/90/180/270)
  - `camera_refresh_interval` (0 or ≥60s)
  - Image defaults: `mode`, `fit`, `saturation`, `contrast`, `sharpen`, `tone`
- Param resolution order: **call override > per-frame option > global default**.
- Options change reloads the entry.

## Delivery modes

`CONF_DELIVERY_MODE` (options): `local` pushes the `.bin` over the LAN;
`cloud` uploads through the Fraimic account instead (`cloud_delivery.py`).
Cloud facts verified on hardware: album slots fire at *last album edit +
interval*, every slot is a full re-download/re-render, an album-timer wake
lasts ~2m40s then deep-sleeps, keep-awake changes apply on the next poll.
`services.async_render_and_upload` switches transport on `runtime.cloud`;
the LAN power budget and send queue are bypassed in cloud mode, and the
coordinator falls back to the account's device record when the LAN poll
fails. Timer (album) wakes never start keep-awake; a `POST /api/restart`
during one does, which is how Hybrid awake windows (`awake_window.py`) work.
Any edit to an album with an image (even schedule-only) redraws an awake
frame, so planned wakes use a separate empty wake album, which never redraws.
While a wake is planned, art edits use `steered_minutes` so the art lands on
the wake grid, and move the wake album onto the art's grid. Full notes: [`docs/fraimic-cloud-api/albums-scheduling.md`](docs/fraimic-cloud-api/albums-scheduling.md).

## Scheduling

`scheduler.py` owns one persistent per-frame `PlaybackQueue` (`playback_queue.py`).
Saved playlists are copied into independent queue entries with unique IDs;
playlist edits/deletion never rebase playback. Queue order, cursor, shuffle,
repeat, and interval persist separately from the catalog. Legacy assigned
playlists migrate once into snapshots, preserving current/upcoming order and
interval, with repeat enabled to retain their existing rotation.

The queue’s `end_action` decides what happens when it runs out: `stop`,
`repeat` (replaces the old `repeat` flag, migrated on load), or `auto`. Auto
mode tops up `LOOKAHEAD` concrete picks (`QueueItem.auto_source` set) after the
hand-queued items, inside the serial prefetch worker. Hand items always insert
above auto picks; `reorder(keep_ids=...)` turns a pick into a hand item.
Settings changes and New picks drop unplayed picks and bump a generation so
in-flight resolutions are discarded. Failing or empty sources back off for
15 minutes. Cover-fit picks may trim at most `MAX_COVER_CROP` (20%) of
the art. Online draws, Surprise me included (any available provider), redraw
misfits in either orientation mode; in prefer mode, library and folder sources
fall back to the frame's orientation, then anything. Active hours are applied
as time windows on each pick. Auto
picks use their own cadence (`_due_at`), except in cloud mode, where album
wakes follow the queue interval and so does auto mode. Leaving auto mode
untags shown picks so Repeat treats them as ordinary history. Every displayed picture is recorded in the per-frame
history used for repeat avoidance; played auto picks beyond 25 are trimmed.

The queue’s explicit interval overrides generic power-mode cooldowns and daily
budgets. Low battery still defers automatic playback and surfaces a reason and
retry time through the player API. Accepted cloud sends advance delivery order
without claiming a confirmed physical display. The media_player camera loop
is separate (`CONF_CAMERA_INTERVAL`, 0 = once, STOP cancels).

Native wakes (local delivery, fw 0.2.31+): once a wake schedule is picked in
the panel ("Changes at"), it replaces the queue interval, auto cadence
included. Art may change from `CATCH_LEAD` (30 s) before each slot, but
automatic rotation waits until the frame answers. `NativeWakes` probes from
that lead to `CATCH_END` (80 s) after the frame's own `next_wakes` entry, polls
on the first answer (the scheduler and send queue deliver from that poll),
re-syncs the schedule, then sends `/api/sleep` unless the frame is charging.
Keep-awake can only change through the cloud and keeps a frame up after a
scheduled wake (verified), so this explicit sleep is what lets such a frame
sleep between wakes. A frame schedule set
outside Home Assistant is left alone until one is picked here.

## Testing

Two pytest suites that must never share a process. CI runs all of these in
`.github/workflows/validate.yml`.

- `tests/`: HA-free. `tests/conftest.py` loads modules through a synthetic
  `fraimic` package and many tests stub `homeassistant` in `sys.modules`.
  Bare `pytest` runs only this suite (root `pytest.ini`).

  ```bash
  uv run --with pillow --with numpy --with pytest --with voluptuous --with resvg_py pytest
  bun test tests/*.test.js
  ```

- `tests_ha/`: real Home Assistant via pytest-homeassistant-custom-component
  (own `pytest.ini`, asyncio auto mode). The frame is mocked by patching
  `FraimicClient` methods; `frontend`, panel registration, and the catalog
  warm-up are stubbed in `tests_ha/conftest.py`. Covers diagnostics,
  coordinator polling, and the config/options flows. CI fails below 29%
  coverage; raise the gate as coverage grows.

  ```bash
  uv run --python 3.14 --with-requirements requirements_test.txt \
    pytest tests_ha --cov=custom_components.fraimic --cov-fail-under=29
  ```

Type checking uses the same requirements (`requirements_test.txt` pins the
harness, which pins `homeassistant`):

```bash
uv run --python 3.14 --with-requirements requirements_test.txt mypy
```

`mypy.ini` has three tiers: a baseline for every module, an explicit strict
list, and relaxed per-module `disable_error_code` sections. Ratchet only:
add modules to the strict list once they pass, and delete relaxed sections
once fixed.

## Conventions / gotchas

- Requirements (`manifest.json`): `numpy`, `pillow-heif>=0.16.0`. All numpy/Pillow
  work must run in an executor (it's CPU-bound and blocks the event loop otherwise).
- `normalize_info()` tolerates both flat and nested `/api/info` schemas — read
  frame data through it, never raw.
- Entity availability: frame sleep → quiet `UpdateFailed` (failure counters,
  send queue and rediscovery still see it), but `FraimicEntity.available` uses
  `coordinator.device_reachable`, which stays True until `UNAVAILABLE_AFTER`
  (72 h) without confirmed contact (LAN response or cloud check-in; a restored
  cache does not count). Reachability reporters (`last_seen`,
  `send_status`) set `_fraimic_always_available`; any frame HTTP response
  (client `on_response`) counts as contact;
  Refresh/Sleep/Restart buttons still require the last poll to succeed.
- Preview PNGs are rotated by `-base_rotation` so the dashboard matches the wall.
