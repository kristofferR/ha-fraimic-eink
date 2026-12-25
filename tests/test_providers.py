"""Tests for the online image providers (pure parsing/curation/engine).

Fixtures are trimmed API responses from July 2026 and December 2026
(APOD, Mia, Rijksmuseum and Commons landscapes). No network is touched.
"""

from __future__ import annotations

import asyncio
import json
import sys
import types
from datetime import date, timedelta
from pathlib import Path

import pytest
from conftest import load

base = load("providers.base")
curation = load("providers.curation")
cache_mod = load("providers.cache")
engine = load("providers.engine")
met = load("providers.met")
aic = load("providers.aic")
cleveland = load("providers.cleveland")
mia = load("providers.mia")
rijksmuseum = load("providers.rijksmuseum")
landscapes = load("providers.landscapes")
wikimedia = load("providers.wikimedia")
bing = load("providers.bing")
apod = load("providers.apod")
smk = load("providers.smk")
nasa = load("providers.nasa")
smithsonian = load("providers.smithsonian")
wellcome = load("providers.wellcome")
reframed = load("providers.reframed")
wallhaven = load("providers.wallhaven")
providers_pkg = load("providers")

FIXTURES = Path(__file__).parent / "fixtures" / "providers"
APOD_PLACEHOLDER = (
    "https://assets.science.nasa.gov/content/dam/science/astro/programs/"
    "cosmic-origins/images/misc/news-thumbnail.png"
)


def _fixture(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text())


# --- parsing -----------------------------------------------------------


def test_parse_met_object() -> None:
    candidate = met.parse_met_object(_fixture("met_object.json"))
    assert candidate is not None
    assert candidate.provider == "met"
    assert candidate.title == "Wheat Field with Cypresses"
    assert candidate.image_url.startswith("https://images.metmuseum.org/")
    assert candidate.thumb_url and "web-large" in candidate.thumb_url
    assert "Gogh" in (candidate.artist or "")
    assert "The Met" in candidate.attribution


def test_parse_met_object_without_image_is_rejected() -> None:
    assert met.parse_met_object(_fixture("met_object_no_image.json")) is None


def test_parse_aic_items_scale_metadata_dims() -> None:
    data = _fixture("aic_search.json")["data"]
    candidates = [aic.parse_aic_item(item) for item in data]
    first = candidates[0]
    assert first is not None
    assert first.image_url.endswith("/full/1686,/0/default.jpg")
    assert first.width == 1686  # master-scan dims scaled to IIIF delivery
    assert first.height and 0 < first.height < first.width * 2
    assert first.artist and "(" not in first.artist  # nationality stripped
    assert "Art Institute of Chicago" in first.attribution


def test_parse_cleveland_item() -> None:
    item = _fixture("cleveland_list.json")["data"][0]
    candidate = cleveland.parse_cleveland_item(item)
    assert candidate is not None
    assert candidate.image_url == item["images"]["print"]["url"]
    assert candidate.width and candidate.height
    assert "Cleveland Museum of Art" in candidate.attribution


def test_cleveland_searches_all_open_access_paintings() -> None:
    assert "highlight=1" in cleveland.ClevelandProvider._list_url(None)
    search_url = cleveland.ClevelandProvider._list_url("Georgia O'Keeffe")
    assert "highlight=1" not in search_url
    assert "q=Georgia+O%27Keeffe" in search_url


def test_parse_wikimedia_potd_prefers_sized_thumb() -> None:
    candidate = wikimedia.parse_potd(
        _fixture("wikimedia_potd.json"), "2026-07-04", 1600
    )
    assert candidate is not None
    assert "3840px-" in candidate.image_url  # snapped up from 1.5x target width
    assert candidate.license == "CC BY-SA 4.0"
    assert candidate.attribution  # attribution mandatory for CC BY-SA


def test_wikimedia_sized_thumb_rewrite() -> None:
    url = "https://upload.wikimedia.org/x/thumb/a/ab/Foo.jpg/960px-Foo.jpg"
    assert wikimedia.sized_thumb(url, 1800).endswith("/1920px-Foo.jpg")
    assert wikimedia.sized_thumb(url, 2400).endswith("/3840px-Foo.jpg")


def test_parse_bing_archive_rewrites_uhd() -> None:
    candidates = bing.parse_bing_archive(_fixture("bing_archive.json"))
    assert len(candidates) == 2
    assert candidates[0].image_url.endswith("_UHD.jpg")
    assert candidates[0].width == 3840


def test_apod_separates_images_from_articles_and_decodes_credits() -> None:
    item = _fixture("apod.json")
    candidates = apod.parse_apod_items([
        item,
        {**item, "media_type": "video"},
        {**item, "media_type": "iframe"},
        {**item, "hdurl": None},
        {**item, "hdurl": APOD_PLACEHOLDER},
    ])
    assert len(candidates) == 1
    candidate = candidates[0]
    assert candidate.item_id == "2026-07-04"
    assert candidate.image_url == item["hdurl"]
    assert candidate.thumb_url == (
        "https://assets.science.nasa.gov/dynamicimage/assets/science/cds/"
        "apod/apod/2026/july/PIA00621.jpg?w=480&h=480&fit=clip"
    )
    assert candidate.extra["source_url"] == item["permalink"]
    assert candidate.artist == "Mars Pathfinder, JPL, NASA"
    assert candidate.artist in candidate.attribution
    assert "<" not in candidate.attribution

    item.update(credit="JPL &amp; NASA", copyright=None, title="Ice &amp; Dust")
    candidate = apod.parse_apod_items(item)[0]
    assert candidate.title == "Ice & Dust"
    assert candidate.artist == "JPL & NASA"


def test_parse_smk_item() -> None:
    item = _fixture("smk_search.json")["items"][0]
    candidate = smk.parse_smk_item(item)
    assert candidate is not None
    assert candidate.item_id == "KMS8914"
    # IIIF sized tier, never the multi-hundred-MB native download URL.
    assert candidate.image_url.endswith("/full/!2400,2400/0/default.jpg")
    assert "api.smk.dk/api/v1/download" not in candidate.image_url
    # 9581x11258 master scaled to what the !2400,2400 IIIF request delivers.
    assert candidate.height == 2400
    assert candidate.width and candidate.width < 2400
    assert candidate.artist == "Mogens Ballin"  # surname-first field reordered
    assert "SMK" in candidate.attribution


def test_parse_smk_item_without_iiif_image_is_rejected() -> None:
    item = dict(_fixture("smk_search.json")["items"][0])
    item.pop("image_iiif_id")
    assert smk.parse_smk_item(item) is None


def test_parse_nasa_item_picks_largest_real_rendition() -> None:
    item = _fixture("nasa_search.json")["collection"]["items"][0]
    candidate = nasa.parse_nasa_item(item)
    assert candidate is not None
    assert candidate.item_id == "PIA14417"
    # The links list orig (2800x1400), medium and small renditions — orig must
    # win, and the rel=preview thumb must not be picked as the image.
    assert candidate.image_url.endswith("~orig.jpg")
    assert candidate.width == 2800 and candidate.height == 1400
    assert candidate.thumb_url and candidate.thumb_url.endswith("~thumb.jpg")
    assert "NASA" in candidate.attribution


def test_parse_nasa_item_without_image_links_is_rejected() -> None:
    item = dict(_fixture("nasa_search.json")["collection"]["items"][0])
    item["links"] = [{"href": "https://x/video.mp4", "rel": "canonical"}]
    assert nasa.parse_nasa_item(item) is None


def test_nasa_rendition_rank_prefers_orig_when_dims_unknown() -> None:
    ranks = [
        nasa._rendition_rank(f"https://x/a~{stem}.jpg")
        for stem in ("orig", "large", "medium", "small", "unknown")
    ]
    assert ranks == sorted(ranks, reverse=True)


def test_parse_smithsonian_row() -> None:
    row = _fixture("smithsonian_search.json")["response"]["rows"][0]
    candidate = smithsonian.parse_smithsonian_row(row)
    assert candidate is not None
    # The EDAN url, not the bare record_ID — the content endpoint 404s on that.
    assert candidate.item_id == "edanmdm:saam_1985.66.403_415"
    assert candidate.image_url.startswith("https://ids.si.edu/ids/deliveryService?id=")
    assert candidate.image_url.endswith("&max=3000")
    assert candidate.license == "CC0"
    # "Spencer Nichols, born Washington, DC 1875-died Kent, CT 1950" → name only
    assert candidate.artist and "born" not in candidate.artist
    assert candidate.artist in candidate.attribution


def test_parse_smithsonian_row_without_cc0_media_is_rejected() -> None:
    import copy

    row = copy.deepcopy(_fixture("smithsonian_search.json")["response"]["rows"][0])
    for entry in row["content"]["descriptiveNonRepeating"]["online_media"]["media"]:
        entry["usage"] = {"access": "Usage conditions apply"}
    assert smithsonian.parse_smithsonian_row(row) is None



def test_parse_wellcome_image() -> None:
    item = _fixture("wellcome_images.json")["results"][0]
    candidate = wellcome.parse_wellcome_image(item)
    assert candidate is not None
    assert candidate.image_url.endswith("/full/!2400,2400/0/default.jpg")
    assert candidate.image_url.startswith("https://iiif.wellcomecollection.org/image/")
    assert candidate.title.startswith("Botanical illustration")  # ref prefix dropped
    assert candidate.license and "CC BY" in candidate.license
    assert "Wellcome Collection" in candidate.attribution


def test_parse_wellcome_image_without_iiif_location_is_rejected() -> None:
    item = dict(_fixture("wellcome_images.json")["results"][0])
    item["locations"] = [{"url": "https://example.com/not-iiif.jpg"}]
    assert wellcome.parse_wellcome_image(item) is None


def test_wikimedia_attribution_does_not_duplicate_license_without_artist() -> None:
    payload = _fixture("wikimedia_potd.json")
    payload["image"]["artist"]["text"] = ""
    candidate = wikimedia.parse_potd(payload, "2026-07-04", 1600)

    assert candidate is not None
    assert candidate.attribution.endswith("(CC BY-SA 4.0)")
    assert "CC BY-SA 4.0 — CC BY-SA 4.0" not in candidate.attribution


REFRAMED_ARTWORK_HTML = """
<div class="Tile-module__hash__wrapper">
  <div class="Tile-module__hash__tile">
    <a class="Tile-module__hash__link" href="/albert-bierstadt/elk-in-oak-grove">
      <img class="Tile-module__hash__image" src="https://images.test/thumb"
           alt="Elk in Oak Grove" />
    </a>
    <button data-download-url="https://files.test/originals/Albert Bierstadt - Elk in Oak Grove - reframed.jpg"></button>
  </div>
</div>
<a href="/recent/page/2">2</a><a href="/recent/page/8">8</a>
"""


def test_parse_reframed_artwork_tiles_and_pagination() -> None:
    candidates = reframed.parse_artwork_tiles(REFRAMED_ARTWORK_HTML)

    assert len(candidates) == 1
    candidate = candidates[0]
    assert candidate.provider == "reframed"
    assert candidate.item_id == "albert-bierstadt/elk-in-oak-grove"
    assert candidate.title == "Elk in Oak Grove"
    assert candidate.artist == "Albert Bierstadt"
    assert candidate.thumb_url == "https://images.test/thumb"
    assert candidate.extra == {
        "source_url": ("https://www.reframed.gallery/albert-bierstadt/elk-in-oak-grove")
    }
    assert reframed.parse_page_count(REFRAMED_ARTWORK_HTML, "recent") == 8


def test_parse_reframed_current_artwork_tile() -> None:
    html = (FIXTURES / "reframed_artwork.html").read_text()
    candidates = reframed.parse_artwork_tiles(html)

    assert len(candidates) == 1
    candidate = candidates[0]
    assert candidate.item_id == "wheres-wally/the-land-of-waldos"
    assert candidate.title == "The Land of Waldos"
    assert candidate.artist == "Where's Wally"
    assert candidate.image_url == (
        "https://cdn.reframed.gallery/originals/"
        "Where's%20Wally%20-%20The%20Land%20of%20Waldos%20-%20reframed.jpg"
    )
    assert candidate.thumb_url and "/cdn-cgi/image/" in candidate.thumb_url


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("cdn.reframed.gallery", "images.example.com"),
        ("/originals/", "/thumbnails/"),
        ("downloadButton", "unrelatedButton"),
    ],
)
def test_reframed_thumbnail_fallback_requires_known_download(
    old: str, new: str
) -> None:
    html = (FIXTURES / "reframed_artwork.html").read_text().replace(old, new)

    assert reframed.parse_artwork_tiles(html) == []


def test_reframed_explicit_download_takes_precedence() -> None:
    html = (FIXTURES / "reframed_artwork.html").read_text().replace(
        "<button ", '<button data-download-url="https://files.test/original.jpg" '
    )

    assert reframed.parse_artwork_tiles(html)[0].image_url == (
        "https://files.test/original.jpg"
    )


def test_parse_reframed_group_tiles_and_color_tabs() -> None:
    groups_html = """
    <div class="Tile-module__hash__wrapper"><div>
      <a class="Tile-module__hash__link" href="/collections/after-the-storm">
        <img class="Tile-module__hash__image" src="https://images.test/storm"
             alt="After the Storm" />
      </a>
      <span class="Tile-module__hash__name">After the Storm</span>
      <span class="Tile-module__hash__count">22</span>
    </div></div>
    <a href="/colors/red"><span></span>Red</a>
    <a href="/colors/blue"><span></span>Blue</a>
    <a href="/colors/blue/page/2">2</a>
    """

    folders = reframed.parse_group_tiles(groups_html, "collections")
    assert folders == [
        base.BrowseFolder(
            item_id="collections/after-the-storm",
            title="After the Storm",
            thumb_url="https://images.test/storm",
            count=22,
        )
    ]
    assert [folder.title for folder in reframed.parse_color_links(groups_html)] == [
        "Red",
        "Blue",
    ]


def test_parse_reframed_artwork_detail_json_ld() -> None:
    artwork = {
        "@type": "VisualArtwork",
        "name": "Elk in Oak Grove",
        "artist": {"name": "Albert Bierstadt"},
        "contentUrl": "https://files.test/elk.jpg",
        "thumbnailUrl": "https://images.test/elk",
    }
    for document in (artwork, [artwork], {"@graph": [artwork]}):
        html = f'<script type="application/ld+json">{json.dumps(document)}</script>'

        candidate = reframed.parse_artwork_page(
            html, "albert-bierstadt/elk-in-oak-grove"
        )

        assert candidate is not None
        assert candidate.image_url == "https://files.test/elk.jpg"
        assert candidate.artist == "Albert Bierstadt"
        assert candidate.attribution.endswith("Reframed Gallery")


def test_parse_wallhaven_listing_is_sfw_and_size_aware() -> None:
    candidates = wallhaven.parse_wallhaven_listing(_fixture("wallhaven_search.json"))

    assert len(candidates) == 1
    candidate = candidates[0]
    assert candidate.provider == "wallhaven"
    assert candidate.item_id == "mlg7qm"
    assert candidate.title == "General Wallpaper mlg7qm"
    assert candidate.width == 3840 and candidate.height == 2160
    assert candidate.thumb_url == "https://th.wallhaven.cc/lg/ml/mlg7qm.jpg"
    assert candidate.extra == {"source_url": "https://wallhaven.cc/w/mlg7qm"}
    oversized = dict(_fixture("wallhaven_search.json")["data"][0])
    oversized["file_size"] = wallhaven.MAX_SOURCE_BYTES + 1
    assert wallhaven.parse_wallhaven_wallpaper(oversized) is None


def test_parse_wallhaven_detail_uses_tags_and_uploader() -> None:
    candidate = wallhaven.parse_wallhaven_wallpaper(
        _fixture("wallhaven_detail.json")["data"]
    )

    assert candidate is not None
    assert candidate.title == "Mountains · Landscape · Clouds"
    assert candidate.artist == "test-user"
    assert candidate.attribution.endswith("test-user, Wallhaven")


# --- curation ----------------------------------------------------------


@pytest.mark.parametrize(
    "w,h,tw,th,ok",
    [
        (3000, 2400, 1600, 1200, True),  # landscape art on landscape frame
        (1200, 1500, 1200, 1600, True),  # portrait art on portrait frame
        (900, 3000, 1600, 1200, False),  # tall scroll on landscape frame
        (6000, 1500, 1600, 1200, False),  # extreme panorama
        (800, 600, 1600, 1200, False),  # too small
        (2400, 1000, 1200, 1600, False),  # wide landscape art on portrait frame
        (3000, 2000, 2560, 1440, True),  # 3:2 on 16:9 trims 16%
        (1600, 1200, 2560, 1440, False),  # 4:3 on 16:9 would trim 25%
        (2000, 2000, 2560, 1440, False),  # square on 16:9 would trim 44%
        (0, 100, 1600, 1200, False),
    ],
)
def test_acceptable(w, h, tw, th, ok) -> None:
    assert curation.acceptable(w, h, tw, th) is ok


def test_contain_fit_relaxes_aspect_but_not_resolution() -> None:
    assert curation.acceptable_for_fit(3840, 2160, 1200, 1600, "contain") is True
    assert curation.acceptable_for_fit(3840, 2160, 1200, 1600, "cover") is False
    assert curation.acceptable_for_fit(800, 450, 1200, 1600, "contain") is False


def test_aspect_score_prefers_matching_aspect() -> None:
    perfect = curation.aspect_score(3200, 2400, 1600, 1200)
    skewed = curation.aspect_score(3200, 1200, 1600, 1200)
    tiny = curation.aspect_score(400, 300, 1600, 1200)
    assert perfect > skewed
    assert perfect > tiny


# --- engine ------------------------------------------------------------


class FakeResponse:
    def __init__(self, *, status=200, body=b"", payload=None):
        self.status = status
        self._body = body
        self._consumed = False
        self._payload = payload
        self.content = self

    async def read(self, _n=-1):
        # Mimic a stream: full body once, then EOF (read_capped loops).
        if self._consumed:
            return b""
        self._consumed = True
        return self._body

    async def json(self, content_type=None):
        return self._payload

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False


class FakeSession:
    """Maps URL prefixes to queued responses."""

    def __init__(self):
        self.routes: list[tuple[str, FakeResponse]] = []
        self.requests: list[str] = []
        self.calls: list[dict[str, object]] = []

    def add(self, prefix: str, response: FakeResponse) -> None:
        self.routes.append((prefix, response))

    async def get(self, url, headers=None, timeout=None, **kwargs):
        self.requests.append(url)
        self.calls.append(
            {"url": url, "headers": headers, "timeout": timeout, **kwargs}
        )
        for index, (prefix, response) in enumerate(self.routes):
            if url.startswith(prefix):
                # Consume queued responses so retries get the next one.
                if sum(1 for p, _ in self.routes if p == prefix) > 1:
                    self.routes.pop(index)
                return response
        raise AssertionError(f"unexpected request: {url}")

    async def post(self, url, headers=None, timeout=None, **kwargs):
        return await self.get(url, headers=headers, timeout=timeout, **kwargs)


class _Provider(base.ArtProvider):
    key = "fake"
    name = "Fake"

    def __init__(self, candidates):
        self._candidates = candidates

    async def async_candidates(self, session, cache, request, count):
        return self._candidates[:count]


def _candidate(item_id: str, url: str, width=None, height=None):
    return base.ArtCandidate(
        provider="fake",
        item_id=item_id,
        image_url=url,
        title=item_id,
        width=width,
        height=height,
    )


def _run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


async def _dims_from_png(data: bytes) -> tuple[int, int]:
    import io

    from PIL import Image

    with Image.open(io.BytesIO(data)) as img:
        return img.size


def _png(width: int, height: int) -> bytes:
    import io

    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (width, height), (200, 100, 50)).save(buf, format="PNG")
    return buf.getvalue()


REQUEST = base.FetchRequest(target_width=1600, target_height=1200)


class SpyCache(cache_mod.ProviderCache):
    def __init__(self) -> None:
        super().__init__()
        self.throttles: list[tuple[str, float]] = []

    async def async_throttle(self, key: str, min_interval: float) -> None:
        self.throttles.append((key, min_interval))


def test_provider_timeouts_identify_the_failing_stage() -> None:
    class StalledSession:
        async def get(self, *args, **kwargs):
            raise TimeoutError()

    with pytest.raises(base.ArtFetchError, match="SMK search timed out after 20s"):
        _run(smk.SmkProvider().async_candidates(StalledSession(), SpyCache(), REQUEST, 1))

    class StalledImage(FakeResponse):
        async def read(self, _n=-1):
            raise TimeoutError()

    session = FakeSession()
    session.add("https://x/image", StalledImage())
    with pytest.raises(base.ArtFetchError, match="Image download timed out after 45s"):
        _run(engine.async_download(session, "https://x/image", {}))


def test_mia_search_and_saved_print_use_the_same_public_renditions() -> None:
    item = _fixture("mia.json")
    hits = [{"_source": {**item, "restricted": 1}}, {"_source": item}]
    session = FakeSession()
    session.add(f"{mia.API}/random/art", FakeResponse(payload=hits))
    session.add(f"{mia.API}/id/7505", FakeResponse(payload=item))
    request = base.FetchRequest(1600, 1200, query='Hokusai "OR" Fuji')
    provider = mia.MiaProvider()
    cache = SpyCache()
    candidate, = _run(provider.async_candidates(session, cache, request, 8))
    assert session.calls[0]["params"]["q"].endswith('AND "Hokusai" AND "OR" AND "Fuji"')
    assert candidate == _run(provider.async_by_id(session, cache, "7505", REQUEST))
    assert candidate.image_url.endswith("/007000/500/00/7505/mia_7021684_full.jpg")
    assert candidate.thumb_url.endswith("mia_7021684_400.jpg")
    assert candidate.width == 9396 and candidate.height == 6503
    assert "Hokusai" in candidate.attribution
    item["Rights_Image_Display"] = "Thumbnail"
    with pytest.raises(base.ArtFetchError):
        _run(provider.async_by_id(session, cache, "7505", REQUEST))


def test_rijksmuseum_resolves_artist_then_title_and_checks_the_image_rights() -> None:
    item = _fixture("rijksmuseum.json")
    session = FakeSession()
    search = f"{rijksmuseum.API}/search/collection"
    session.add(search, FakeResponse(payload={"orderedItems": []}))
    session.add(search, FakeResponse(payload={"orderedItems": [{"id": item["id"]}]}))
    session.add(f"{rijksmuseum.API}/200108369", FakeResponse(payload=item))
    provider = rijksmuseum.RijksmuseumProvider()
    cache = SpyCache()
    request = base.FetchRequest(1600, 1200, query="The Milkmaid")
    candidate, = _run(provider.async_candidates(session, cache, request, 8))
    assert session.calls[0]["params"]["creator"] == "The Milkmaid"
    assert session.calls[1]["params"]["title"] == "The Milkmaid"
    assert session.calls[2]["params"] == {"_profile": "la-framed"}
    assert candidate.title == "The Milkmaid"
    assert candidate.artist == "Johannes Vermeer"
    assert candidate.extra["year"] == "c. 1660"
    assert candidate.image_url == "https://iiif.micr.io/QkOGy/full/!2400,2400/0/default.jpg"
    assert candidate.thumb_url.endswith("/!480,480/0/default.jpg")
    assert candidate.extra["source_url"].startswith("https://www.rijksmuseum.nl/")
    assert _run(provider.async_by_id(session, cache, "200108369", REQUEST)) == candidate
    assert len(session.calls) == 3

    image = item["subject_of"][0]["digitally_carried_by"][0]
    item["referred_to_by"] = image.pop("referred_to_by")
    with pytest.raises(base.ArtFetchError):
        _run(provider.async_by_id(session, SpyCache(), "200108369", REQUEST))


def test_rijksmuseum_skips_removed_search_hits_but_reports_outages() -> None:
    provider = rijksmuseum.RijksmuseumProvider()
    session = FakeSession()
    item = _fixture("rijksmuseum.json")
    ids = [item["id"], rijksmuseum.ID_PREFIX + "1", rijksmuseum.ID_PREFIX + "2"]
    session.add(f"{rijksmuseum.API}/search/collection", FakeResponse(
        payload={"orderedItems": [{"id": ident} for ident in ids]},
    ))
    session.add(f"{rijksmuseum.API}/200108369", FakeResponse(payload=item))
    missing = FakeResponse(status=404)
    session.add(f"{rijksmuseum.API}/1", missing)
    session.add(f"{rijksmuseum.API}/2", FakeResponse(status=410))
    found, = _run(provider.async_candidates(session, SpyCache(), REQUEST, 8))
    assert found.item_id == "200108369"
    with pytest.raises(base.ArtFetchError, match="404"):
        _run(provider.async_by_id(session, SpyCache(), "1", REQUEST))
    missing.status = 503
    with pytest.raises(base.ArtFetchError, match="503"):
        _run(provider.async_candidates(session, SpyCache(), REQUEST, 8))


def test_landscape_folders_follow_continuations_and_keep_stable_photo_ids() -> None:
    item = _fixture("landscape.json")
    next_page = {"continue": "gcmcontinue||", "gcmcontinue": "file|next"}
    first = {"query": {"pages": [{"pageid": 1}]}, "continue": next_page}
    second = {"query": {"pages": [item]}}
    session = FakeSession()
    session.add(landscapes.API, FakeResponse(payload=first))
    session.add(landscapes.API, FakeResponse(payload=second))
    provider = landscapes.LandscapesProvider()
    cache = SpyCache()
    root = _run(provider.async_browse(session, cache, "", REQUEST))
    assert base.BrowseFolder("norway", "Norway") in root.folders
    with pytest.raises(base.ArtFetchError):
        _run(provider.async_browse(session, cache, "unknown", REQUEST))
    assert not session.requests

    page = _run(provider.async_browse(session, cache, "norway", REQUEST))
    photo, = page.candidates
    assert session.calls[0]["params"]["gcmtitle"].endswith("landscapes in Norway")
    assert session.calls[1]["params"]["gcmcontinue"] == "file|next"
    assert photo.artist == "Ximonic (Simo Räsänen)"
    assert photo.license == "CC BY-SA 4.0"
    assert photo.license in photo.attribution
    assert "/3840px-" in photo.image_url and "/500px-" in photo.thumb_url
    assert (photo.width, photo.height) == (3840, 2561)
    request = base.FetchRequest(1600, 1200, query="Norway")
    assert _run(provider.async_candidates(session, cache, request, 8)) == [photo]
    assert len(session.requests) == 2
    assert _run(provider.async_by_id(session, SpyCache(), "126031088", REQUEST)) == photo
    assert session.calls[-1]["params"]["pageids"] == "126031088"


def test_landscapes_require_a_usable_photo_credit_and_licence() -> None:
    item = _fixture("landscape.json")
    info = item["imageinfo"][0]
    info["width"] = 2000
    info["height"] = 1500
    assert landscapes.parse_landscape(item).image_url == info["url"]
    metadata = info["extmetadata"]
    metadata["Attribution"] = {"value": "Credit <b>A &amp; B</b>"}
    assert landscapes.parse_landscape(item).artist == "Credit A & B"
    metadata["Attribution"]["value"] = "Contact " + "text " * 100
    assert landscapes.parse_landscape(item) is None
    del metadata["Attribution"]
    metadata["LicenseShortName"]["value"] = "GFDL"
    assert landscapes.parse_landscape(item) is None


def test_engine_returns_first_acceptable_candidate() -> None:
    session = FakeSession()
    session.add("https://x/big.png", FakeResponse(body=_png(2000, 1500)))
    provider = _Provider([_candidate("a", "https://x/big.png")])
    image = _run(
        engine.async_pick_and_download(
            provider,
            session,
            cache_mod.ProviderCache(),
            REQUEST,
            dims_of=_dims_from_png,
        )
    )
    assert image.candidate.item_id == "a"


def test_engine_skips_bad_metadata_dims_without_downloading() -> None:
    session = FakeSession()
    session.add("https://x/good.png", FakeResponse(body=_png(2000, 1500)))
    provider = _Provider(
        [
            _candidate("panorama", "https://x/pano.png", width=6000, height=1000),
            _candidate("good", "https://x/good.png"),
        ]
    )
    image = _run(
        engine.async_pick_and_download(
            provider,
            session,
            cache_mod.ProviderCache(),
            REQUEST,
            dims_of=_dims_from_png,
        )
    )
    assert image.candidate.item_id == "good"
    assert all("pano" not in url for url in session.requests)


def test_engine_falls_back_to_best_metadata_rejected_candidate() -> None:
    # A single-shape source (Bing: always 16:9) on a 4:3 cover frame.
    session = FakeSession()
    session.add("https://x/wide.png", FakeResponse(body=_png(3840, 2160)))
    provider = _Provider(
        [
            _candidate("pano", "https://x/pano.png", width=6000, height=1000),
            _candidate("wide", "https://x/wide.png", width=3840, height=2160),
        ]
    )
    image = _run(
        engine.async_pick_and_download(
            provider,
            session,
            cache_mod.ProviderCache(),
            REQUEST,
            dims_of=_dims_from_png,
        )
    )
    assert image.candidate.item_id == "wide"
    assert session.requests == ["https://x/wide.png"]


def test_engine_accepts_wide_metadata_dims_for_contain_fit() -> None:
    session = FakeSession()
    session.add("https://x/wide.png", FakeResponse(body=_png(3840, 2160)))
    provider = _Provider(
        [_candidate("wide", "https://x/wide.png", width=3840, height=2160)]
    )
    request = base.FetchRequest(target_width=1200, target_height=1600, fit="contain")

    image = _run(
        engine.async_pick_and_download(
            provider,
            session,
            cache_mod.ProviderCache(),
            request,
            dims_of=_dims_from_png,
        )
    )

    assert image.candidate.item_id == "wide"


def test_engine_falls_back_to_best_scored_download() -> None:
    # Both candidates decode too small; the better-scoring one must win.
    session = FakeSession()
    session.add("https://x/small_ok_aspect.png", FakeResponse(body=_png(800, 600)))
    session.add("https://x/small_bad_aspect.png", FakeResponse(body=_png(800, 200)))
    provider = _Provider(
        [
            _candidate("ok", "https://x/small_ok_aspect.png"),
            _candidate("bad", "https://x/small_bad_aspect.png"),
        ]
    )
    image = _run(
        engine.async_pick_and_download(
            provider,
            session,
            cache_mod.ProviderCache(),
            REQUEST,
            dims_of=_dims_from_png,
        )
    )
    assert image.candidate.item_id == "ok"


def test_engine_skips_candidate_when_dimension_probe_raises() -> None:
    session = FakeSession()
    session.add("https://x/bad.png", FakeResponse(body=b"bad"))
    session.add("https://x/good.png", FakeResponse(body=_png(2000, 1500)))
    provider = _Provider(
        [
            _candidate("bad", "https://x/bad.png"),
            _candidate("good", "https://x/good.png"),
        ]
    )

    async def dims_of(data: bytes) -> tuple[int, int]:
        if data == b"bad":
            raise RuntimeError("decode failed")
        return await _dims_from_png(data)

    image = _run(
        engine.async_pick_and_download(
            provider, session, cache_mod.ProviderCache(), REQUEST, dims_of=dims_of
        )
    )

    assert image.candidate.item_id == "good"


def test_engine_skips_candidate_over_source_pixel_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = FakeSession()
    session.add("https://x/huge.png", FakeResponse(body=b"huge"))
    session.add("https://x/good.png", FakeResponse(body=_png(2000, 1500)))
    provider = _Provider(
        [
            _candidate("huge", "https://x/huge.png"),
            _candidate("good", "https://x/good.png"),
        ]
    )
    monkeypatch.setattr(engine, "MAX_SOURCE_PIXELS", 3_500_000)

    async def dims_of(data: bytes) -> tuple[int, int]:
        if data == b"huge":
            return (2_000, 2_000)
        return await _dims_from_png(data)

    image = _run(
        engine.async_pick_and_download(
            provider, session, cache_mod.ProviderCache(), REQUEST, dims_of=dims_of
        )
    )

    assert image.candidate.item_id == "good"


def test_engine_raises_when_nothing_downloads() -> None:
    session = FakeSession()
    session.add("https://x/", FakeResponse(status=404))
    provider = _Provider([_candidate("a", "https://x/a.png")])
    with pytest.raises(base.ArtFetchError):
        _run(
            engine.async_pick_and_download(
                provider,
                session,
                cache_mod.ProviderCache(),
                REQUEST,
                dims_of=_dims_from_png,
            )
        )


def test_engine_raises_on_empty_candidates() -> None:
    with pytest.raises(base.ArtFetchError):
        _run(
            engine.async_pick_and_download(
                _Provider([]),
                FakeSession(),
                cache_mod.ProviderCache(),
                REQUEST,
                dims_of=_dims_from_png,
            )
        )


def test_reframed_provider_uses_recent_pages_for_random_candidates(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = FakeSession()
    session.add(
        f"{reframed.BASE_URL}/recent",
        FakeResponse(body=REFRAMED_ARTWORK_HTML.encode()),
    )
    monkeypatch.setattr(reframed.random, "randint", lambda start, end: 1)
    monkeypatch.setattr(reframed.random, "shuffle", lambda candidates: None)
    provider = reframed.ReframedProvider()
    provider.min_interval = 0

    candidates = _run(
        provider.async_candidates(session, cache_mod.ProviderCache(), REQUEST, 20)
    )

    assert [candidate.item_id for candidate in candidates] == [
        "albert-bierstadt/elk-in-oak-grove"
    ]
    assert session.requests == [f"{reframed.BASE_URL}/recent"]


@pytest.mark.parametrize("failure", ["empty", "http", "timeout"])
def test_reframed_random_page_failure_keeps_recent_art(monkeypatch, failure):
    provider = reframed.ReframedProvider()
    paths = []

    async def page(_session, _cache, path):
        paths.append(path)
        if path == "recent":
            return REFRAMED_ARTWORK_HTML
        if failure == "http":
            raise base.ArtFetchError("HTTP 503")
        if failure == "timeout":
            raise TimeoutError()
        return "<html>No artwork</html>"

    monkeypatch.setattr(provider, "_page", page)
    monkeypatch.setattr(reframed.random, "randint", lambda _start, _end: 2)
    candidates = _run(provider.async_candidates(None, None, REQUEST, 20))

    assert [art.item_id for art in candidates] == ["albert-bierstadt/elk-in-oak-grove"]
    assert paths == ["recent", "recent/page/2"]


def test_reframed_empty_catalogue_is_an_error_not_a_cached_empty_success(monkeypatch):
    provider = reframed.ReframedProvider()

    async def page(*_args):
        return "<html>No artwork</html>"

    monkeypatch.setattr(provider, "_page", page)
    with pytest.raises(base.ArtFetchError, match="no artwork tiles"):
        _run(provider.async_candidates(None, None, REQUEST, 20))


def test_reframed_provider_browse_root_preserves_site_taxonomy() -> None:
    page = _run(reframed.ReframedProvider().async_browse(None, None, "", REQUEST))

    assert [folder.item_id for folder in page.folders] == [
        "collections",
        "colors",
        "tags",
        "artists",
        "verticals",
        "recent",
    ]


@pytest.mark.parametrize("path", ["recent", "recent/page/2"])
def test_reframed_empty_recent_browse_retries_instead_of_caching_success(path):
    session = FakeSession()
    url = f"{reframed.BASE_URL}/{path}"
    session.add(url, FakeResponse(body=b"<html>Temporarily unavailable</html>"))
    session.add(url, FakeResponse(body=REFRAMED_ARTWORK_HTML.encode()))
    cache = cache_mod.ProviderCache()
    provider = reframed.ReframedProvider()
    provider.min_interval = 0

    with pytest.raises(base.ArtFetchError, match="no artwork tiles"):
        _run(provider.async_browse(session, cache, path, REQUEST))

    recovered = _run(provider.async_browse(session, cache, path, REQUEST))
    assert [art.item_id for art in recovered.candidates] == [
        "albert-bierstadt/elk-in-oak-grove"
    ]
    assert session.requests == [url, url]


def test_reframed_provider_browse_artwork_listing_includes_page_folders() -> None:
    path = "collections/after-the-storm"
    html = REFRAMED_ARTWORK_HTML.replace("/recent/page/", f"/{path}/page/")
    session = FakeSession()
    session.add(f"{reframed.BASE_URL}/{path}", FakeResponse(body=html.encode()))
    provider = reframed.ReframedProvider()
    provider.min_interval = 0

    page = _run(
        provider.async_browse(session, cache_mod.ProviderCache(), path, REQUEST)
    )

    assert [candidate.item_id for candidate in page.candidates] == [
        "albert-bierstadt/elk-in-oak-grove"
    ]
    assert [folder.item_id for folder in page.folders] == [
        f"{path}/page/{number}" for number in range(2, 9)
    ]


def test_wallhaven_candidates_use_query_and_frame_orientation() -> None:
    session = FakeSession()
    session.add(
        wallhaven.SEARCH_URL,
        FakeResponse(payload=_fixture("wallhaven_search.json")),
    )
    provider = wallhaven.WallhavenProvider()
    provider.min_interval = 0
    request = base.FetchRequest(
        target_width=1200,
        target_height=1600,
        query="northern lights",
    )

    candidates = _run(
        provider.async_candidates(session, cache_mod.ProviderCache(), request, 8)
    )

    assert [candidate.item_id for candidate in candidates] == ["mlg7qm"]
    assert session.calls[0]["params"] == {
        "categories": "111",
        "purity": "100",
        "atleast": "1200x1600",
        "ratios": "portrait",
        "order": "desc",
        "sorting": "random",
        "q": "northern lights",
    }


def test_wallhaven_browse_root_exposes_sorting_and_filters() -> None:
    page = _run(wallhaven.WallhavenProvider().async_browse(None, None, "", REQUEST))

    assert [folder.item_id for folder in page.folders] == [
        "latest",
        "random",
        "views",
        "favorites",
        "top",
        "categories",
        "colors",
    ]


@pytest.mark.parametrize(
    ("browse_id", "expected"),
    [
        ("latest", {"sorting": "date_added"}),
        ("views", {"sorting": "views"}),
        ("favorites", {"sorting": "favorites"}),
        ("top/1M", {"sorting": "toplist", "topRange": "1M"}),
        (
            "category/100",
            {"sorting": "toplist", "topRange": "1M", "categories": "100"},
        ),
        (
            "color/000000",
            {"sorting": "toplist", "topRange": "1M", "colors": "000000"},
        ),
    ],
)
def test_wallhaven_browse_applies_selected_filter(
    browse_id: str, expected: dict[str, str]
) -> None:
    session = FakeSession()
    session.add(
        wallhaven.SEARCH_URL,
        FakeResponse(payload=_fixture("wallhaven_search.json")),
    )
    provider = wallhaven.WallhavenProvider()
    provider.min_interval = 0

    page = _run(
        provider.async_browse(session, cache_mod.ProviderCache(), browse_id, REQUEST)
    )

    assert [candidate.item_id for candidate in page.candidates] == ["mlg7qm"]
    params = session.calls[0]["params"]
    assert all(params[key] == value for key, value in expected.items())
    assert params["purity"] == "100"
    assert params["ratios"] == "landscape"
    assert [folder.item_id for folder in page.folders] == [
        f"{browse_id}/page/2",
        f"{browse_id}/page/3",
    ]


def test_wallhaven_by_id_uses_detail_metadata() -> None:
    session = FakeSession()
    session.add(
        f"{wallhaven.WALLPAPER_URL}/mlg7qm",
        FakeResponse(payload=_fixture("wallhaven_detail.json")),
    )
    provider = wallhaven.WallhavenProvider()
    provider.min_interval = 0

    candidate = _run(
        provider.async_by_id(session, cache_mod.ProviderCache(), "mlg7qm", REQUEST)
    )

    assert candidate.title == "Mountains · Landscape · Clouds"
    assert candidate.artist == "test-user"
    with pytest.raises(base.ArtFetchError, match="Invalid Wallhaven"):
        _run(
            provider.async_by_id(session, cache_mod.ProviderCache(), "../bad", REQUEST)
        )


def test_engine_wraps_body_read_failures() -> None:
    class BrokenResponse(FakeResponse):
        async def read(self, _n=-1):
            raise RuntimeError("stream broke")

    session = FakeSession()
    session.add("https://x/broken.png", BrokenResponse())

    with pytest.raises(base.ArtFetchError, match="stream broke"):
        _run(engine.async_download(session, "https://x/broken.png", {}))


def test_met_search_uses_the_first_v11_page() -> None:
    url = met._search_url("*")
    assert url.startswith(f"{met.SEARCH_URL}?")
    assert "/collection/v1.1/search" in url
    assert "/collection/v1/search" not in url
    assert "hasImages=true" in url
    assert "isHighlight=true" in url
    assert "q=%2A" in url
    assert "offset=0" in url
    assert f"limit={met.PAGE_LIMIT}" in url
    assert met.PAGE_LIMIT <= 500
    queried = met._search_url("sunflowers", offset=500, limit=100)
    assert "q=sunflowers" in queried
    assert "offset=500" in queried
    assert "limit=100" in queried


def test_met_provider_retries_past_imageless_objects() -> None:
    session = FakeSession()
    search = _fixture("met_search.json")
    session.add(
        met.SEARCH_URL,
        FakeResponse(payload={"total": 2, "objectIDs": [1, 436535]}),
    )
    session.add(
        "https://collectionapi.metmuseum.org/public/collection/v1/objects/1",
        FakeResponse(payload=_fixture("met_object_no_image.json")),
    )
    session.add(
        "https://collectionapi.metmuseum.org/public/collection/v1/objects/436535",
        FakeResponse(payload=_fixture("met_object.json")),
    )
    provider = met.MetProvider()
    provider.min_interval = 0  # no throttling in tests
    candidates = _run(
        provider.async_candidates(session, cache_mod.ProviderCache(), REQUEST, 2)
    )
    assert session.requests[0] == met._search_url("*")
    assert [c.title for c in candidates] == ["Wheat Field with Cypresses"]
    assert search["total"] > 0  # fixture sanity


def test_aic_candidates_sample_a_random_page_of_the_cached_pool(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The AIC API ignores function_score/random_score (verified live), so
    # variety must come from a random page offset over the cached pool total.
    session = FakeSession()
    session.add(
        aic.SEARCH_URL, FakeResponse(payload={"pagination": {"total": 119}, "data": []})
    )
    session.add(aic.SEARCH_URL, FakeResponse(payload=_fixture("aic_search.json")))
    session.add(aic.SEARCH_URL, FakeResponse(payload=_fixture("aic_search.json")))
    monkeypatch.setattr(aic.random, "randrange", lambda stop: 2)
    provider = aic.AicProvider()
    provider.min_interval = 0

    candidates = _run(
        provider.async_candidates(session, cache_mod.ProviderCache(), REQUEST, 8)
    )

    assert candidates
    assert session.calls[0]["json"]["limit"] == 1  # pool-total probe
    body = session.calls[1]["json"]
    assert body["limit"] == 16
    assert body["page"] == 3  # randrange(ceil(119/16)) + 1
    assert "function_score" not in json.dumps(body)


def test_aic_pool_total_is_cached_across_calls() -> None:
    session = FakeSession()
    session.add(
        aic.SEARCH_URL, FakeResponse(payload={"pagination": {"total": 10}, "data": []})
    )
    session.add(aic.SEARCH_URL, FakeResponse(payload=_fixture("aic_search.json")))
    session.add(aic.SEARCH_URL, FakeResponse(payload=_fixture("aic_search.json")))
    cache = cache_mod.ProviderCache()
    provider = aic.AicProvider()
    provider.min_interval = 0

    _run(provider.async_candidates(session, cache, REQUEST, 4))
    _run(provider.async_candidates(session, cache, REQUEST, 4))

    # 1 total probe + 2 page fetches; no second total probe.
    assert len(session.calls) == 3


def test_apod_pages_through_a_random_archive_date_without_a_key() -> None:
    session = FakeSession()
    item = _fixture("apod.json")
    days = [
        {**item, "date": (date(2026, 7, 4) - timedelta(days=offset)).isoformat()}
        for offset in range(50)
    ]
    days[0]["media_type"] = "video"
    for page in (days[:25], days[25:]):
        session.add(apod.APOD_URL, FakeResponse(payload=page))
    cache = SpyCache()
    provider = apod.ApodProvider()
    request = base.FetchRequest(1600, 1200, api_key="legacy-key")
    candidates = _run(provider.async_candidates(session, cache, request, 40))

    assert len({candidate.item_id for candidate in candidates}) == 40
    assert all(candidate.item_id != days[0]["date"] for candidate in candidates)
    assert session.requests == ["https://science.nasa.gov/wp-json/wp/v2/apod-basic"] * 2
    end = session.calls[0]["params"]["date_to"]
    assert len(end) == 6 and end.isdigit()
    assert [call["params"] for call in session.calls] == [
        {"date_to": end, "page": page, "per_page": 25} for page in (1, 2)
    ]
    assert "legacy-key" not in str(session.calls)
    assert cache.throttles == [(provider.key, provider.min_interval)] * 2


@pytest.mark.parametrize("recovers", [True, False])
def test_apod_retries_an_empty_archive_window_once(recovers: bool) -> None:
    session = FakeSession()
    item = _fixture("apod.json")
    missing = {**item, "date": "1995-07-10", "hdurl": APOD_PLACEHOLDER}
    session.add(apod.APOD_URL, FakeResponse(payload=[missing]))
    if recovers:
        session.add(apod.APOD_URL, FakeResponse(payload=[item]))
    pick = apod.ApodProvider().async_candidates(session, SpyCache(), REQUEST, 1)
    if recovers:
        assert [c.item_id for c in _run(pick)] == [item["date"]]
    else:
        with pytest.raises(base.ArtFetchError, match="no usable images"):
            _run(pick)
    first, second = (call["params"] for call in session.calls)
    assert first["page"] == second["page"] == 1
    assert first["date_to"] != second["date_to"]


def test_apod_resolves_only_the_date_requested() -> None:
    session = FakeSession()
    session.add(apod.APOD_URL, FakeResponse(payload=_fixture("apod.json")))
    cache = SpyCache()
    provider = apod.ApodProvider()
    candidate = _run(provider.async_by_id(session, cache, "2026-07-04", REQUEST))
    assert candidate.item_id == "2026-07-04"
    assert session.requests == [f"{apod.APOD_URL}/260704"]
    with pytest.raises(base.ArtFetchError):
        _run(provider.async_by_id(session, cache, "2026-07-05", REQUEST))
    with pytest.raises(base.ArtFetchError):
        _run(provider.async_by_id(session, cache, "2026-02-31", REQUEST))
    assert len(session.calls) == 2


def test_smk_candidates_use_random_offset_and_cache_total(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = FakeSession()
    search_payload = _fixture("smk_search.json")
    session.add(
        smk.SEARCH_URL[: smk.SEARCH_URL.index("?")],
        FakeResponse(payload=search_payload),
    )
    session.add(
        smk.SEARCH_URL[: smk.SEARCH_URL.index("?")],
        FakeResponse(payload=search_payload),
    )
    session.add(
        smk.SEARCH_URL[: smk.SEARCH_URL.index("?")],
        FakeResponse(payload=search_payload),
    )
    monkeypatch.setattr(smk.random, "randrange", lambda stop: 41)
    cache = cache_mod.ProviderCache()
    provider = smk.SmkProvider()
    provider.min_interval = 0

    candidates = _run(provider.async_candidates(session, cache, REQUEST, 2))

    assert candidates and all(c.provider == "smk" for c in candidates)
    assert "rows=1" in session.calls[0]["url"]  # pool-total probe
    assert "offset=41&rows=40" in session.calls[1]["url"]

    _run(provider.async_candidates(session, cache, REQUEST, 2))
    assert len(session.calls) == 3  # total probe not repeated


@pytest.mark.parametrize("fit", ["contain", "cover"])
def test_smk_can_deliver_catalog_jpegs_when_the_iiif_host_is_down(
    monkeypatch: pytest.MonkeyPatch, fit: str,
) -> None:
    search = _fixture("smk_search.json")
    url = "https://api.smk.dk/api/v1/thumbnail/6d720d0f-e554-4f24-aae7-7693e872e4c4.jpg"
    item = {
        "object_number": "KMS3109", "public_domain": True,
        "image_native": url, "image_thumbnail": url,
        "image_width": 1600, "image_height": 1246,
    }
    if fit == "cover":
        # The engine defers the portrait before spending its download budget.
        portrait_url = smk.CATALOG_JPEG + "portrait.jpg"
        portrait = {
            **item, "object_number": "portrait", "image_native": portrait_url,
            "image_thumbnail": portrait_url, "image_width": 1246, "image_height": 1600,
        }
        search["items"] = [portrait] + [search["items"][1]] * engine.MAX_DOWNLOAD_ATTEMPTS
    search["items"].append(item)
    session = FakeSession()
    session.add(smk.SEARCH_URL, FakeResponse(payload=search))
    session.add("https://iip.smk.dk/", FakeResponse(status=503))
    session.add(url, FakeResponse(body=_png(1600, 1246)))
    monkeypatch.setattr(smk.random, "shuffle", lambda items: None)
    image = _run(engine.async_pick_and_download(
        smk.SmkProvider(), session, SpyCache(), base.FetchRequest(1600, 1200, fit=fit),
        dims_of=_dims_from_png,
    ))
    assert image.candidate.item_id == "KMS3109"
    assert session.requests[-1] == url
    assert sum(link.startswith("https://iip.smk.dk/") for link in session.requests) == (
        1 if fit == "contain" else 0
    )
    assert smk.parse_smk_item({**item, "public_domain": False}) is None
    assert smk.parse_smk_item({**item, "image_width": 300}) is None


def test_nasa_candidates_probe_total_then_fetch_random_page(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = FakeSession()
    payload = _fixture("nasa_search.json")
    session.add(nasa.SEARCH_URL, FakeResponse(payload=payload))
    session.add(nasa.SEARCH_URL, FakeResponse(payload=payload))
    monkeypatch.setattr(nasa.random, "randint", lambda a, b: b)
    cache = cache_mod.ProviderCache()
    provider = nasa.NasaImagesProvider()
    provider.min_interval = 0
    request = base.FetchRequest(target_width=1600, target_height=1200, query="nebula")

    candidates = _run(provider.async_candidates(session, cache, request, 2))

    assert candidates
    assert session.calls[0]["params"]["page_size"] == 1  # total probe
    # total_hits=316, page_size=10 → last full page 31.
    assert session.calls[1]["params"] == {
        "q": "nebula",
        "media_type": "image",
        "page": 31,
        "page_size": 10,
    }


def test_smithsonian_demo_key_results_are_cached() -> None:
    session = FakeSession()
    payload = _fixture("smithsonian_search.json")
    session.add(smithsonian.SEARCH_URL, FakeResponse(payload=payload))
    session.add(smithsonian.SEARCH_URL, FakeResponse(payload=payload))
    cache = cache_mod.ProviderCache()
    provider = smithsonian.SmithsonianProvider()
    provider.min_interval = 0

    candidates = _run(provider.async_candidates(session, cache, REQUEST, 2))
    assert candidates
    assert session.calls[0]["params"]["api_key"] == smithsonian.DEMO_KEY
    calls_after_first = len(session.calls)

    cached = _run(provider.async_candidates(session, cache, REQUEST, 2))
    assert cached == candidates
    assert len(session.calls) == calls_after_first  # served from the demo cache


# --- cache -------------------------------------------------------------


def test_cache_ttl_with_fake_clock() -> None:
    clock = {"t": 0.0}
    cache = cache_mod.ProviderCache(clock=lambda: clock["t"])
    cache.set("k", [1, 2, 3])
    assert cache.get("k", ttl=100) == [1, 2, 3]
    clock["t"] = 101
    assert cache.get("k", ttl=100) is None


def test_cache_evicts_least_recently_used_entry_at_size_limit() -> None:
    cache = cache_mod.ProviderCache(max_entries=2)
    cache.set("old", 1)
    cache.set("recent", 2)
    assert cache.get("old", ttl=100) == 1

    cache.set("new", 3)

    assert cache.get("recent", ttl=100) is None
    assert cache.get("old", ttl=100) == 1
    assert cache.get("new", ttl=100) == 3


def test_byte_cache_is_ttl_and_byte_size_bounded() -> None:
    clock = {"t": 0.0}
    cache = cache_mod.ByteCache(max_bytes=6, clock=lambda: clock["t"])
    cache.set("old", b"123", "image/jpeg")
    cache.set("recent", b"45", "image/png")
    assert cache.get("old", ttl=100) == (b"123", "image/jpeg")

    cache.set("new", b"678", "image/webp")

    assert cache.get("recent", ttl=100) is None
    assert cache.get("old", ttl=100) == (b"123", "image/jpeg")
    assert cache.get("new", ttl=100) == (b"678", "image/webp")
    clock["t"] = 101
    assert cache.get("old", ttl=100) is None


def test_byte_cache_replacement_and_oversized_values_do_not_leak_capacity() -> None:
    cache = cache_mod.ByteCache(max_bytes=4)
    cache.set("same", b"1234", "image/jpeg")
    cache.set("same", b"1", "image/png")
    cache.set("other", b"234", "image/webp")

    assert cache.get("same", ttl=100) == (b"1", "image/png")
    assert cache.get("other", ttl=100) == (b"234", "image/webp")

    cache.set("too-large", b"12345", "image/jpeg")
    assert cache.get("too-large", ttl=100) is None


def test_byte_cache_discards_matching_keys() -> None:
    cache = cache_mod.ByteCache(max_bytes=10)
    cache.set(("entry-1", "slide-1"), b"1", "image/png")
    cache.set(("entry-1", "slide-2"), b"2", "image/png")
    cache.set(("entry-2", "slide-1"), b"3", "image/png")

    cache.discard_where(lambda key: key[0] == "entry-1")

    assert cache.get(("entry-1", "slide-1"), ttl=100) is None
    assert cache.get(("entry-1", "slide-2"), ttl=100) is None
    assert cache.get(("entry-2", "slide-1"), ttl=100) == (b"3", "image/png")


def test_browse_selection_survives_provider_cache_eviction(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    homeassistant = types.ModuleType("homeassistant")
    homeassistant.__path__ = []
    core = types.ModuleType("homeassistant.core")
    core.HomeAssistant = object
    exceptions = types.ModuleType("homeassistant.exceptions")
    exceptions.HomeAssistantError = type("HomeAssistantError", (Exception,), {})
    helpers = types.ModuleType("homeassistant.helpers")
    helpers.__path__ = []
    aiohttp = types.ModuleType("aiohttp")
    aiohttp.ClientError = OSError
    aiohttp_client = types.ModuleType("homeassistant.helpers.aiohttp_client")
    aiohttp_client.async_get_clientsession = lambda _hass: None
    artwork_cache = types.ModuleType("fraimic.artwork_cache")
    artwork_cache.get_artwork_cache = lambda _hass: None

    monkeypatch.setitem(sys.modules, "fraimic.artwork_cache", artwork_cache)
    monkeypatch.setitem(sys.modules, "homeassistant", homeassistant)
    monkeypatch.setitem(sys.modules, "homeassistant.core", core)
    monkeypatch.setitem(sys.modules, "homeassistant.exceptions", exceptions)
    monkeypatch.setitem(sys.modules, "homeassistant.helpers", helpers)
    monkeypatch.setitem(sys.modules, "aiohttp", aiohttp)
    monkeypatch.setitem(
        sys.modules, "homeassistant.helpers.aiohttp_client", aiohttp_client
    )
    previous_ha = sys.modules.pop("fraimic.providers.ha", None)
    try:
        provider_ha = load("providers.ha")

        class SelectedProvider(base.ArtProvider):
            key = "fake"
            name = "Fake"

            async def async_by_id(self, session, cache, item_id, request):
                raise AssertionError("browse selection was evicted")

        hass = types.SimpleNamespace(data={})
        entry = types.SimpleNamespace(entry_id="frame", options={})
        candidate = base.ArtCandidate(
            provider="fake",
            item_id="selected",
            image_url="https://x/selected.png",
            thumb_url="https://x/selected-thumb.png",
            title="selected",
        )
        provider_ha._stash_candidates(hass, entry, "fake", [candidate])

        provider_cache = provider_ha._cache(hass)
        for index in range(cache_mod.DEFAULT_MAX_ENTRIES + 1):
            provider_cache.set(f"provider-{index}", index)

        session = FakeSession()
        session.add("https://x/selected.png", FakeResponse(body=b"selected"))
        session.add(
            "https://x/selected-thumb.png", FakeResponse(body=b"selected-thumb")
        )
        monkeypatch.setattr(
            provider_ha, "get_provider", lambda _key: SelectedProvider()
        )
        monkeypatch.setattr(
            provider_ha, "async_get_clientsession", lambda _hass: session
        )
        target_entry = types.SimpleNamespace(entry_id="other-frame", options={})

        image = _run(
            provider_ha.async_art_by_media_id(
                hass, target_entry, "fake", candidate.item_id
            )
        )

        assert image.candidate is candidate
        assert image.data == b"selected"

        thumbnail = _run(
            provider_ha.async_art_by_media_id(
                hass, target_entry, "fake", candidate.item_id,
                thumbnail=True,
            )
        )
        assert thumbnail.candidate.image_url == candidate.thumb_url
        assert thumbnail.data == b"selected-thumb"
    finally:
        sys.modules.pop("fraimic.providers.ha", None)
        if previous_ha is not None:
            sys.modules["fraimic.providers.ha"] = previous_ha


# --- media ids + caption ------------------------------------------------


def test_media_id_roundtrip() -> None:
    media_id = providers_pkg.build_media_id("met", "436535")
    assert media_id == "fraimic-online://met/436535"
    assert providers_pkg.parse_media_id(media_id) == ("met", "436535")
    assert providers_pkg.parse_media_id("media-source://other") is None
    assert providers_pkg.parse_media_id("fraimic-online://noslash") is None


def test_caption_strip_is_palette_pure_and_composite_sizes() -> None:
    import io

    import numpy as np
    from PIL import Image

    caption = load("providers.caption")
    const = load("const")

    strip = caption.caption_strip_png("Wheat Field — Van Gogh, The Met", 800, 48)
    arr = np.asarray(Image.open(io.BytesIO(strip)).convert("RGB")).reshape(-1, 3)
    palette = np.array(const.SPECTRA6_RGB, dtype=np.uint8)
    exact = np.zeros(arr.shape[0], dtype=bool)
    for color in palette:
        exact |= (arr == color).all(axis=1)
    assert exact.mean() == 1.0

    composed = caption.composite_with_caption(_png(1000, 700), "Some credit", 800, 480)
    with Image.open(io.BytesIO(composed)) as img:
        assert img.size == (800, 480)


def test_caption_composite_preserves_contain_fit() -> None:
    import io

    from PIL import Image

    caption = load("providers.caption")
    composed = caption.composite_with_caption(
        _png(1000, 100), "Some credit", 800, 480, "contain"
    )

    with Image.open(io.BytesIO(composed)).convert("RGB") as img:
        assert img.getpixel((10, 10)) == (255, 255, 255)
        assert img.size == (800, 480)


def test_caption_composite_rejects_oversized_sources(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    caption = load("providers.caption")
    monkeypatch.setattr(caption, "MAX_SOURCE_PIXELS", 1)

    with pytest.raises(ValueError, match="too large"):
        caption.composite_with_caption(_png(2, 2), "Some credit", 800, 480)


def test_shuffle_and_availability() -> None:
    from types import SimpleNamespace

    entry = SimpleNamespace(options={})
    keys = providers_pkg.available_provider_keys(entry)
    assert tuple(providers_pkg.PROVIDERS) == load("const").PROVIDER_KEYS
    assert {"mia", "rijksmuseum", "landscapes"} <= set(keys)
    assert {"met", "aic", "cleveland", "smk"} <= set(keys)
    assert "reframed" in keys
    assert "wallhaven" in keys
    # Keyed providers hidden without keys, shown with them.
    assert "unsplash" not in keys
    assert "pexels" not in keys
    keyed = SimpleNamespace(
        options={"unsplash_access_key": "abc", "pexels_api_key": "def"}
    )
    keyed_keys = providers_pkg.available_provider_keys(keyed)
    assert "unsplash" in keyed_keys
    assert "pexels" in keyed_keys


def test_parse_unsplash_photo() -> None:
    unsplash = load("providers.unsplash")

    item = _fixture("unsplash_random.json")[0]
    candidate = unsplash.parse_unsplash_photo(item, 3200)
    assert candidate is not None
    assert candidate.image_url.startswith("https://images.unsplash.com/")
    assert "w=3200" in candidate.image_url and "fm=jpg" in candidate.image_url
    assert candidate.attribution == "Photo by Jeff Sheldon on Unsplash"
    assert candidate.extra["download_location"].endswith("download?ixid=abc123")
    assert candidate.title == "A man drinking a coffee."


def test_unsplash_candidates_do_not_store_api_key() -> None:
    unsplash = load("providers.unsplash")
    session = FakeSession()
    session.add(
        unsplash.RANDOM_URL, FakeResponse(payload=_fixture("unsplash_random.json"))
    )
    provider = unsplash.UnsplashProvider()
    provider.min_interval = 0
    request = base.FetchRequest(
        target_width=1600,
        target_height=1200,
        query="coffee",
        api_key="secret-key",
    )

    candidates = _run(
        provider.async_candidates(session, cache_mod.ProviderCache(), request, 40)
    )

    assert candidates
    assert session.calls[0]["params"]["count"] == 30
    assert "api_key" not in (candidates[0].extra or {})


def test_parse_pexels_photo() -> None:
    pexels = load("providers.pexels")

    photos = _fixture("pexels_search.json")["photos"]
    candidate = pexels.parse_pexels_photo(photos[0])
    assert candidate is not None
    assert candidate.image_url == photos[0]["src"]["original"]
    assert candidate.attribution == "Photo by Joey Farina on Pexels"
    assert candidate.width == 3024
    # Item without src urls is rejected.
    assert pexels.parse_pexels_photo(photos[1]) is None


def test_pexels_search_uses_first_page_original_size_and_hourly_throttle() -> None:
    pexels = load("providers.pexels")
    session = FakeSession()
    session.add(pexels.SEARCH_URL, FakeResponse(payload=_fixture("pexels_search.json")))
    cache = SpyCache()
    provider = pexels.PexelsProvider()
    request = base.FetchRequest(
        target_width=1600,
        target_height=1200,
        query="coffee",
        api_key="secret-key",
    )

    candidates = _run(provider.async_candidates(session, cache, request, 1))

    assert (
        candidates[0].image_url
        == _fixture("pexels_search.json")["photos"][0]["src"]["original"]
    )
    assert session.calls[0]["params"] == {
        "query": "coffee",
        "orientation": "landscape",
        "per_page": 1,
        "page": 1,
    }
    assert cache.throttles == [("pexels", 18.0)]
