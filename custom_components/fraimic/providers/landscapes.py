"""Featured landscape photographs on Wikimedia Commons, grouped by country."""

from __future__ import annotations

import random
from typing import Any

from ..const import MAX_SOURCE_BYTES, MAX_SOURCE_PIXELS
from .base import (
    ArtCandidate,
    ArtFetchError,
    ArtProvider,
    BrowseFolder,
    BrowsePage,
    FetchRequest,
    api_headers,
    plain_text,
)
from .curation import large_enough
from .engine import async_fetch_json
from .wikimedia import sized_thumb

API = "https://commons.wikimedia.org/w/api.php"
COUNTRIES = {
    "norway": "Norway",
    "iceland": "Iceland",
    "france": "France",
    "germany": "Germany",
    "india": "India",
    "italy": "Italy",
    "united-states": "United States",
}
FOLDER_TTL = 6 * 3600


def parse_landscape(page: dict[str, Any]) -> ArtCandidate | None:
    """Prefer the standard 3840px rendition over a huge panorama original."""
    item_id = str(page.get("pageid", ""))
    info = (page.get("imageinfo") or [{}])[0]
    width, height = info.get("width"), info.get("height")
    thumb = info.get("thumburl")
    image = info.get("url")
    source = info.get("descriptionurl")
    if (
        not item_id.isdecimal()
        or info.get("mime") != "image/jpeg"
        or not width
        or not height
        or not thumb
        or not image
        or not source
    ):
        return None
    if width > 3840:
        image = sized_thumb(thumb, 3840)
        height = round(height * 3840 / width)
        width = 3840
    elif info.get("size", 0) > MAX_SOURCE_BYTES:
        return None
    if width * height > MAX_SOURCE_PIXELS or not large_enough(width, height):
        return None

    metadata = info.get("extmetadata") or {}

    def field(key: str) -> str:
        return plain_text((metadata.get(key) or {}).get("value") or "")

    artist = field("Attribution") or field("Artist")
    license_name = field("LicenseShortName")
    # Some file pages put a whole contact/instructions table in the artist
    # field. Skip these rather than truncating attribution or showing emails.
    if not artist or len(artist) > 120 or "@" in artist:
        return None
    if not (
        license_name in {"CC0", "Public domain"}
        or license_name.startswith(("CC BY ", "CC BY-SA "))
    ):
        return None
    title = field("ObjectName") or page["title"].removeprefix("File:").rsplit(".", 1)[0]
    return ArtCandidate(
        provider="landscapes",
        item_id=item_id,
        image_url=image,
        thumb_url=thumb,
        title=title,
        artist=artist,
        width=width,
        height=height,
        license=license_name,
        attribution=f"{title} — {artist}, Wikimedia Commons ({license_name})",
        extra={"source_url": source},
    )


class LandscapesProvider(ArtProvider):
    key = "landscapes"
    name = "Featured landscapes"
    hierarchical_browse = True
    min_interval = 2.0

    async def _query(
        self, session: Any, cache: Any, **params: str
    ) -> dict[str, Any]:
        result: dict[str, Any] = await async_fetch_json(
            session,
            cache,
            key=self.key,
            min_interval=self.min_interval,
            url=API,
            params={
                "action": "query",
                "format": "json",
                "formatversion": "2",
                "prop": "imageinfo",
                "iiprop": "url|size|mime|extmetadata",
                "iiextmetadatafilter": "Artist|Attribution|LicenseShortName|ObjectName",
                "iiurlwidth": "500",
                **params,
            },
            headers=api_headers(),
            error_label="Wikimedia Commons",
            timeout=20.0,
        )
        if "error" in result:
            raise ArtFetchError(f"Wikimedia Commons: {result['error'].get('info')}")
        return result

    async def async_browse(
        self, session: Any, cache: Any, browse_id: str, request: FetchRequest
    ) -> BrowsePage:
        if not browse_id:
            return BrowsePage(
                title=self.name,
                folders=tuple(BrowseFolder(k, v) for k, v in COUNTRIES.items()),
            )
        if browse_id not in COUNTRIES:
            raise ArtFetchError("Unknown landscape folder")
        cache_key = f"landscapes_{browse_id}"
        cached: BrowsePage | None = cache.get(cache_key, FOLDER_TTL)
        if cached is not None:
            return cached

        country = COUNTRIES[browse_id]
        category = "the United States" if country == "United States" else country
        candidates: list[ArtCandidate] = []
        continuation: dict[str, str] = {}
        # Commons delivers resized image info for at most 50 files per call.
        for _ in range(3):
            payload = await self._query(
                session,
                cache,
                generator="categorymembers",
                gcmtitle=f"Category:Featured pictures of landscapes in {category}",
                gcmtype="file",
                gcmlimit="50",
                **continuation,
            )
            candidates.extend(
                candidate
                for item in payload.get("query", {}).get("pages", [])
                if (candidate := parse_landscape(item))
            )
            continuation = payload.get("continue", {})
            if not continuation:
                break
        page = BrowsePage(title=country, candidates=tuple(candidates))
        if candidates:
            cache.set(cache_key, page)
        return page

    async def async_candidates(
        self, session: Any, cache: Any, request: FetchRequest, count: int
    ) -> list[ArtCandidate]:
        folder = (request.query or "").casefold().replace(" ", "-")
        if folder not in COUNTRIES:
            folder = random.choice(tuple(COUNTRIES))
        pool = (await self.async_browse(session, cache, folder, request)).candidates
        return random.sample(pool, min(count, len(pool)))

    async def async_by_id(
        self, session: Any, cache: Any, item_id: str, request: FetchRequest
    ) -> ArtCandidate:
        if not item_id.isdecimal():
            raise ArtFetchError("Invalid Commons page ID")
        payload = await self._query(session, cache, pageids=item_id)
        for page in payload.get("query", {}).get("pages", []):
            candidate = parse_landscape(page)
            if candidate and candidate.item_id == item_id:
                return candidate
        raise ArtFetchError(f"Commons page {item_id} has no usable photograph")
