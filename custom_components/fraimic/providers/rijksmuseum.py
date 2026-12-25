"""Rijksmuseum paintings via the keyless Search and Linked Art APIs."""

from __future__ import annotations

import random
import re
from typing import Any

from .base import ArtCandidate, ArtFetchError, ArtNotFoundError, ArtProvider, FetchRequest, api_headers
from .engine import async_fetch_json

API = "https://data.rijksmuseum.nl"
ID_PREFIX = "https://id.rijksmuseum.nl/"
ENGLISH = "http://vocab.getty.edu/aat/300388277"
CREATOR_NAME = "http://vocab.getty.edu/aat/300435417"
PUBLIC_DOMAIN = "https://creativecommons.org/publicdomain/mark/1.0/"
OBJECT_TTL = 24 * 3600
MAX_LOOKUPS = 40  # Search returns IDs only. Bound the work even on deep gallery pages.


def _label(records: list[dict[str, Any]]) -> str | None:
    """Prefer the first English label, falling back to the original language."""
    fallback = None
    for record in records:
        content = record.get("content")
        if not content:
            continue
        if any(lang.get("id") == ENGLISH for lang in record.get("language", [])):
            return str(content)
        fallback = fallback or str(content)
    return fallback


def parse_painting(item: dict[str, Any]) -> ArtCandidate | None:
    item_id = item.get("id", "").removeprefix(ID_PREFIX)
    if not item_id.isdecimal():
        return None
    source = item["id"]
    image = None
    for subject in item.get("subject_of", []):
        for obj in subject.get("digitally_carried_by", []):
            # The catalog's own licence does not cover the reproduction.
            public = any(
                ref.get("content") == PUBLIC_DOMAIN
                for ref in obj.get("referred_to_by", [])
            )
            for point in obj.get("access_point", []):
                url = point.get("id", "")
                if url.startswith("https://www.rijksmuseum.nl/"):
                    source = url
                if public and re.fullmatch(
                    r"https://iiif\.micr\.io/[\w-]+/full/max/0/default\.jpg", url
                ):
                    image = url
    if not image:
        return None
    title = _label(
        [name for name in item.get("identified_by", []) if name.get("type") == "Name"]
    ) or "Untitled"
    production = item.get("produced_by") or {}
    artist = _label(
        [
            ref
            for part in production.get("part", [])
            for ref in part.get("referred_to_by", [])
            if any(c.get("id") == CREATOR_NAME for c in ref.get("classified_as", []))
        ]
    )
    year = _label((production.get("timespan") or {}).get("identified_by", []))
    credit = f"{title} — {artist}" if artist else title
    return ArtCandidate(
        provider="rijksmuseum",
        item_id=item_id,
        image_url=image.replace("/max/", "/!2400,2400/"),
        thumb_url=image.replace("/max/", "/!480,480/"),
        title=title,
        artist=artist,
        license="Public domain",
        attribution=f"{credit}, Rijksmuseum",
        extra={"source_url": source, "year": year},
    )


class RijksmuseumProvider(ArtProvider):
    key = "rijksmuseum"
    name = "Rijksmuseum"
    supports_query = True
    min_interval = 0.25

    async def _get(
        self, session: Any, cache: Any, path: str, **params: str
    ) -> dict[str, Any]:
        result: dict[str, Any] = await async_fetch_json(
            session,
            cache,
            key=self.key,
            min_interval=self.min_interval,
            url=f"{API}/{path}",
            params=params,
            headers=api_headers(),
            error_label=f"Rijksmuseum {path}",
            timeout=20.0,
        )
        return result

    async def _painting(
        self, session: Any, cache: Any, item_id: str
    ) -> ArtCandidate | None:
        if not item_id.isdecimal():
            raise ArtFetchError("Invalid Rijksmuseum object ID")
        cache_key = f"rijksmuseum_{item_id}"
        cached: ArtCandidate | None = cache.get(cache_key, OBJECT_TTL)
        if cached is not None:
            return cached
        item = await self._get(session, cache, item_id, _profile="la-framed")
        candidate = parse_painting(item)
        if candidate is None or candidate.item_id != item_id:
            return None
        cache.set(cache_key, candidate)
        return candidate

    async def async_candidates(
        self, session: Any, cache: Any, request: FetchRequest, count: int
    ) -> list[ArtCandidate]:
        # Search serves the first 100 IDs. Vary the decade for fresh selections.
        filters = {"type": "painting", "imageAvailable": "true"}
        if request.query:
            filters["creator"] = request.query
        else:
            filters["creationDate"] = f"{random.randint(160, 189)}?"
        payload = await self._get(session, cache, "search/collection", **filters)
        if request.query and not payload.get("orderedItems"):
            filters["title"] = filters.pop("creator")
            payload = await self._get(session, cache, "search/collection", **filters)
        pool = [
            obj["id"].removeprefix(ID_PREFIX)
            for obj in payload.get("orderedItems", [])
            if obj.get("id", "").startswith(ID_PREFIX)
        ]
        candidates = []
        for item_id in random.sample(pool, min(MAX_LOOKUPS, len(pool), count * 2)):
            try:
                candidate = await self._painting(session, cache, item_id)
            except ArtNotFoundError:
                continue
            if candidate is not None:
                candidates.append(candidate)
                if len(candidates) == count:
                    break
        return candidates

    async def async_by_id(
        self, session: Any, cache: Any, item_id: str, request: FetchRequest
    ) -> ArtCandidate:
        candidate = await self._painting(session, cache, item_id)
        if candidate is None:
            raise ArtFetchError(f"Rijksmuseum object {item_id} has no public image")
        return candidate
