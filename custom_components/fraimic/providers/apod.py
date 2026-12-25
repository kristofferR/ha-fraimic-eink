"""NASA Astronomy Picture of the Day, via the keyless APOD Basic archive.

The former api.nasa.gov endpoint retired in December 2026. APOD Basic lists
days newest first, so pick a random end date and shuffle the images locally.
"""

from __future__ import annotations

import random
import re
from datetime import UTC, date, datetime, timedelta
from typing import Any

from .base import (
    ArtCandidate,
    ArtFetchError,
    ArtProvider,
    FetchRequest,
    api_headers,
    plain_text,
)
from .engine import async_fetch_json

APOD_URL = "https://science.nasa.gov/wp-json/wp/v2/apod-basic"
API_TIMEOUT = 20.0
FIRST_APOD = date(1995, 6, 16)
PAGE_SIZE = 25  # APOD Basic's maximum
MAX_PAGES = 3  # Room for a 40-picture gallery page plus videos and missing images.
ASSET_ROOT = "https://assets.science.nasa.gov/content/dam/"
THUMB_ROOT = "https://assets.science.nasa.gov/dynamicimage/assets/"


def parse_apod_items(
    payload: list[dict[str, Any]] | dict[str, Any],
) -> list[ArtCandidate]:
    items = payload if isinstance(payload, list) else [payload]
    candidates = []
    for item in items:
        # The plain url is now the article. Even a video can have a still in hdurl.
        image_url = item.get("hdurl")
        day = item.get("date")
        if item.get("media_type") != "image" or not image_url or not day:
            continue
        thumb_url = image_url
        if image_url.startswith(ASSET_ROOT):
            path = image_url.removeprefix(ASSET_ROOT).partition("?")[0]
            # Some archive dates share NASA's generic news icon as their hdurl.
            if path.endswith("/cosmic-origins/images/misc/news-thumbnail.png"):
                continue
            thumb_url = f"{THUMB_ROOT}{path}?w=480&h=480&fit=clip"
        title = plain_text(item.get("title") or "Astronomy Picture of the Day")
        credit = plain_text(item.get("copyright") or item.get("credit") or "")
        artist = re.sub(r"^(?:Image )?Credit(?: & Copyright)?:\s*", "", credit, flags=re.I)
        candidates.append(
            ArtCandidate(
                provider="apod",
                item_id=day,
                image_url=image_url,
                thumb_url=thumb_url,
                title=title,
                artist=artist or "NASA",
                license="©" if item.get("copyright") else None,
                attribution=f"{title} — NASA APOD" + (f" · {credit}" if credit else ""),
                extra={"source_url": item.get("permalink") or item.get("url")},
            )
        )
    return candidates


class ApodProvider(ArtProvider):
    key = "apod"
    name = "NASA APOD"
    min_interval = 2.0

    async def async_candidates(
        self, session: Any, cache: Any, request: FetchRequest, count: int
    ) -> list[ArtCandidate]:
        today = datetime.now(UTC).date()
        offsets = range(PAGE_SIZE - 1, (today - FIRST_APOD).days + 1)
        # A whole page can consist of placeholders. Try one other end date.
        for offset in random.sample(offsets, 2):
            end = (FIRST_APOD + timedelta(days=offset)).strftime("%y%m%d")
            candidates = []
            for page in range(1, MAX_PAGES + 1):
                payload = await async_fetch_json(
                    session,
                    cache,
                    key=self.key,
                    min_interval=self.min_interval,
                    url=APOD_URL,
                    error_label="NASA APOD",
                    params={"date_to": end, "per_page": PAGE_SIZE, "page": page},
                    headers=api_headers(),
                    timeout=API_TIMEOUT,
                )
                candidates.extend(parse_apod_items(payload))
                if not candidates or len(candidates) >= count or len(payload) < PAGE_SIZE:
                    break
            if candidates:
                random.shuffle(candidates)
                return candidates[:count]
        raise ArtFetchError("NASA APOD returned no usable images")

    async def async_by_id(
        self, session: Any, cache: Any, item_id: str, request: FetchRequest
    ) -> ArtCandidate:
        """Restore a saved YYYY-MM-DD selection after the browse cache expires."""
        try:
            day = date.fromisoformat(item_id)
        except ValueError as err:
            raise ArtFetchError("Invalid APOD date") from err
        payload = await async_fetch_json(
            session,
            cache,
            key=self.key,
            min_interval=self.min_interval,
            url=f"{APOD_URL}/{day:%y%m%d}",
            error_label="NASA APOD",
            headers=api_headers(),
            timeout=API_TIMEOUT,
        )
        candidates = parse_apod_items(payload)
        if not candidates or candidates[0].item_id != item_id:
            raise ArtFetchError(f"NASA APOD has no image for {item_id}")
        return candidates[0]
