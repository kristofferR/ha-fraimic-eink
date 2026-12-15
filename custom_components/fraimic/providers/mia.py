"""Japanese woodblock prints from the Minneapolis Institute of Art (Mia)."""

from __future__ import annotations

import re
from typing import Any

from ..const import MAX_SOURCE_PIXELS
from .base import ArtCandidate, ArtFetchError, ArtProvider, FetchRequest, api_headers
from .engine import async_fetch_json

API = "https://search.artsmia.org"
PRINTS = (
    'country:"Japan" AND classification:Prints AND medium:woodblock '
    'AND rights_type:"Public Domain" AND image:valid'
)


def parse_print(item: dict[str, Any]) -> ArtCandidate | None:
    """Check the image permissions too, including on direct ID lookups."""
    item_id = str(item.get("id", ""))
    if (
        not item_id.isdecimal()
        or item.get("country") != "Japan"
        or item.get("classification") != "Prints"
        or "woodblock" not in (item.get("medium") or "").lower()
        or item.get("rights_type") != "Public Domain"
        or item.get("restricted")
        or item.get("public_access") != 1
        or item.get("Rights_Image_Display") != "Full"
        or item.get("image") != "valid"
    ):
        return None
    width, height = item.get("image_width"), item.get("image_height")
    if not width or not height or width * height > MAX_SOURCE_PIXELS:
        return None

    # Mia publishes 400, 800 and full renditions under this catalog path.
    path = (item.get("Cache_Location") or "").replace("\\", "/")
    file = item.get("Primary_RenditionNumber") or ""
    if not re.fullmatch(r"[0-9]+(?:/[0-9]+)*", path) or not re.fullmatch(
        r"[\w-]+\.jpg", file, flags=re.I
    ):
        return None
    image = f"https://img.artsmia.org/web_objects_cache/{path}/{file[:-4]}"
    title = item.get("title") or "Untitled"
    artist = item.get("artist") or None
    credit = f"{title} — {artist}" if artist else title
    return ArtCandidate(
        provider="mia",
        item_id=item_id,
        image_url=f"{image}_full.jpg",
        thumb_url=f"{image}_400.jpg",
        title=title,
        artist=artist,
        width=width,
        height=height,
        license="Public domain",
        attribution=f"{credit}, Minneapolis Institute of Art",
        extra={
            "source_url": f"https://collections.artsmia.org/art/{item_id}",
            "year": item.get("dated"),
        },
    )


class MiaProvider(ArtProvider):
    key = "mia"
    name = "Japanese woodblocks (Mia)"
    supports_query = True

    async def async_candidates(
        self, session: Any, cache: Any, request: FetchRequest, count: int
    ) -> list[ArtCandidate]:
        # Treat search words as literals, never as part of the catalog filters.
        terms = re.findall(r"\w+", request.query or "")
        query = PRINTS + "".join(f' AND "{term}"' for term in terms)
        hits = await async_fetch_json(
            session,
            cache,
            key=self.key,
            min_interval=self.min_interval,
            url=f"{API}/random/art",
            params={"q": query, "size": min(count + 10, 50)},
            headers=api_headers(),
            error_label="Mia print search",
            timeout=20.0,
        )
        if not isinstance(hits, list):
            # The random endpoint returns this object instead of an empty list.
            if terms and hits == {"error": True}:
                return []
            raise ArtFetchError("Mia print search failed")
        return [
            candidate
            for hit in hits
            if (candidate := parse_print(hit.get("_source") or {}))
        ][:count]

    async def async_by_id(
        self, session: Any, cache: Any, item_id: str, request: FetchRequest
    ) -> ArtCandidate:
        if not item_id.isdecimal():
            raise ArtFetchError("Invalid Mia artwork ID")
        item = await async_fetch_json(
            session,
            cache,
            key=self.key,
            min_interval=self.min_interval,
            url=f"{API}/id/{item_id}",
            headers=api_headers(),
            error_label="Mia artwork",
            timeout=20.0,
        )
        candidate = parse_print(item)
        if candidate is None or candidate.item_id != item_id:
            raise ArtFetchError(f"Mia artwork {item_id} has no usable print")
        return candidate
