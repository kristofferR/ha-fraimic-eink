"""Storage failures must leave the shared library recoverable."""

from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.fraimic.const import LIBRARY_DIR
from custom_components.fraimic.library import get_library


@pytest.mark.usefixtures("frame_client")
async def test_unavailable_library_retries_without_replacing_the_manifest(
    hass: HomeAssistant, config_entry: MockConfigEntry,
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(hass.config, "config_dir", str(tmp_path))
    manifest = tmp_path / LIBRARY_DIR / "manifest.json"
    original = '{"images":{"a":{"filename":"lake.jpg","uploaded_at":1,"content_type":"image/jpeg"}}}'
    await hass.async_add_executor_job(manifest.parent.mkdir)
    await hass.async_add_executor_job(manifest.write_text, original)
    read = Path.read_text

    def unavailable(path: Path, *args: Any, **kwargs: Any) -> str:
        if path == manifest:
            raise PermissionError("Temporary storage error")
        return read(path, *args, **kwargs)

    config_entry.add_to_hass(hass)
    with (
        patch("custom_components.fraimic.async_register_panel"),
        patch("custom_components.fraimic._async_warm_catalogs"),
        patch("custom_components.fraimic.async_start_sweep", return_value=lambda: None),
    ):
        with patch.object(Path, "read_text", unavailable):
            await hass.config_entries.async_setup(config_entry.entry_id)
            assert config_entry.state == ConfigEntryState.SETUP_RETRY
            assert get_library(hass) is None
        assert await hass.async_add_executor_job(manifest.read_text) == original
        assert await hass.config_entries.async_reload(config_entry.entry_id)
        await hass.async_block_till_done()
        library = get_library(hass)
        assert library is not None
        assert library.get("a").filename == "lake.jpg"
