"""SMK — National Gallery of Denmark — open access, no key.

Public-domain paintings, sampled at a random offset. Use sized JPEGs for
IIIF masters (natives run 100+ MB). Some paintings have only a 1600px
JPEG served directly by the catalog on a separate host.
"""

from __future__ import annotations

import random
from typing import Any
from urllib.parse import quote_plus

from .base import ArtCandidate, ArtFetchError, ArtProvider, FetchRequest, api_headers
from .curation import acceptable_for_fit, large_enough
from .engine import async_fetch_json

SEARCH_URL = (
    "https://api.smk.dk/api/v1/art/search/?keys=*"
    "&filters=[has_image:true],[public_domain:true],[object_names:maleri]"
)
ITEM_URL = "https://api.smk.dk/api/v1/art?object_number={id}"
CATALOG_JPEG = "https://api.smk.dk/api/v1/thumbnail/"
FULL_SIZE = 2400  # IIIF long-edge cap; the server never upscales past native
COUNT_TTL = 24 * 3600
API_TIMEOUT = 20.0


def parse_smk_item(item: dict[str, Any]) -> ArtCandidate | None:
    iiif_id = item.get("image_iiif_id")
    object_number = item.get("object_number")
    if not object_number or not item.get("public_domain"):
        return None
    width, height = item.get("image_width"), item.get("image_height")
    if iiif_id:
        image_url = f"{iiif_id}/full/!{FULL_SIZE},{FULL_SIZE}/0/default.jpg"
        if width and height:
            scale = min(FULL_SIZE / width, FULL_SIZE / height, 1.0)
            width, height = round(width * scale), round(height * scale)
    else:
        image_url = item.get("image_thumbnail") or ""
        if (
            not image_url.startswith(CATALOG_JPEG)
            or image_url != item.get("image_native")
            or not large_enough(width or 0, height or 0)
        ):
            return None
    titles = item.get("titles") or []
    title = ((titles[0] or {}).get("title") if titles else None) or "Untitled"
    artist = None
    for production in item.get("production") or []:
        production = production or {}
        forename = production.get("creator_forename")
        surname = production.get("creator_surname")
        # "creator" is surname-first ("Ballin, Mogens") — prefer the parts.
        artist = (
            f"{forename} {surname}"
            if forename and surname
            else production.get("creator")
        )
        if artist:
            break
    attribution = (
        f"{title} — {artist}, SMK Copenhagen" if artist else f"{title}, SMK Copenhagen"
    )
    return ArtCandidate(
        provider="smk",
        item_id=str(object_number),
        image_url=image_url,
        thumb_url=item.get("image_thumbnail"),
        title=title,
        artist=artist,
        license="Public domain",
        attribution=attribution,
        width=width,
        height=height,
    )


class SmkProvider(ArtProvider):
    key = "smk"
    name = "SMK (National Gallery of Denmark)"
    supports_query = True
    min_interval = 1.0

    async def _total(self, session: Any, cache: Any, query: str | None = None) -> int:
        url = (
            SEARCH_URL.replace("keys=*", f"keys={quote_plus(query)}")
            if query
            else SEARCH_URL
        )
        cache_key = f"smk_total_{(query or '*').casefold()}"
        total: int | None = cache.get(cache_key, COUNT_TTL)
        if total is None:
            payload = await async_fetch_json(
                session,
                cache,
                key=self.key,
                min_interval=self.min_interval,
                url=f"{url}&offset=0&rows=1",
                error_label="SMK search",
                headers=api_headers(),
                timeout=API_TIMEOUT,
            )
            total = payload.get("found") or 0
            if not total and not query:
                raise ArtFetchError("SMK returned an empty painting pool")
            cache.set(cache_key, total)
        return total

    async def async_candidates(
        self, session: Any, cache: Any, request: FetchRequest, count: int
    ) -> list[ArtCandidate]:
        total = await self._total(session, cache, request.query)
        if total == 0:
            return []
        rows = min(total, max(count, 40))
        offset = random.randrange(total - rows + 1)
        url = (
            SEARCH_URL.replace("keys=*", f"keys={quote_plus(request.query)}")
            if request.query
            else SEARCH_URL
        )
        payload = await async_fetch_json(
            session,
            cache,
            key=self.key,
            min_interval=self.min_interval,
            url=f"{url}&offset={offset}&rows={rows}",
            error_label="SMK search",
            headers=api_headers(),
            timeout=API_TIMEOUT,
        )
        candidates = [
            candidate
            for item in payload.get("items", [])
            if (candidate := parse_smk_item(item)) is not None
        ]
        random.shuffle(candidates)
        # Keep the first pick random. If IIIF is down, the normal download
        # budget should also reach a suitable catalog JPEG when one exists.
        if candidates and not candidates[0].image_url.startswith(CATALOG_JPEG):
            for index, candidate in enumerate(candidates):
                if candidate.image_url.startswith(CATALOG_JPEG) and acceptable_for_fit(
                    candidate.width or 0, candidate.height or 0,
                    request.target_width, request.target_height, request.fit,
                ):
                    candidates.insert(1, candidates.pop(index))
                    break
        return candidates[:count]

    async def async_by_id(
        self, session: Any, cache: Any, item_id: str, request: FetchRequest
    ) -> ArtCandidate:
        payload = await async_fetch_json(
            session,
            cache,
            key=self.key,
            min_interval=self.min_interval,
            url=ITEM_URL.format(id=item_id),
            error_label=f"SMK artwork {item_id}",
            headers=api_headers(),
            timeout=API_TIMEOUT,
        )
        items = payload.get("items") or []
        candidate = parse_smk_item(items[0]) if items else None
        if candidate is None:
            raise ArtFetchError(f"SMK artwork {item_id} has no usable image")
        return candidate
