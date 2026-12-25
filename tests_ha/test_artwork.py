"""Online artwork across Home Assistant restarts and provider changes."""

from dataclasses import asdict
from pathlib import Path

import pytest
from homeassistant.core import HomeAssistant
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker

from custom_components.fraimic.artwork_cache import DATA_ARTWORK_CACHE, ArtworkCache
from custom_components.fraimic.const import DOMAIN
from custom_components.fraimic.providers.apod import APOD_URL
from custom_components.fraimic.providers.base import ArtCandidate
from custom_components.fraimic.providers.ha import async_art_by_media_id


@pytest.mark.parametrize("old_body", [b"<!doctype html><html>", b"cached image"])
async def test_saved_apod_after_api_move(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    old_body: bytes,
) -> None:
    """Keep valid bytes, but replace an HTML redirect cached by an old release."""
    monkeypatch.setattr(hass.config, "config_dir", str(tmp_path))
    old = ArtworkCache(hass)
    await old.async_setup()
    day = "2026-07-04"
    retired = ArtCandidate(
        "apod", day, "https://apod.nasa.gov/apod/image/2607/PIA00621.jpg", "Mars"
    )
    await old.async_store_metadata(f"candidate:apod:{day}", asdict(retired), config_entry)
    await old.async_store_source(f"provider:apod:{day}:original", config_entry, old_body)

    cache = ArtworkCache(hass)
    await cache.async_setup()
    hass.data[DOMAIN] = {DATA_ARTWORK_CACHE: cache}
    image_url = "https://assets.science.nasa.gov/mars.jpg"
    aioclient_mock.get(
        f"{APOD_URL}/260704",
        json={"date": day, "media_type": "image", "hdurl": image_url},
    )
    aioclient_mock.get(image_url, content=b"fresh image")

    image = await async_art_by_media_id(hass, config_entry, "apod", day)
    assert image.candidate.image_url == image_url
    assert image.data == (b"fresh image" if old_body.startswith(b"<") else old_body)
    assert aioclient_mock.call_count == (2 if old_body.startswith(b"<") else 1)
