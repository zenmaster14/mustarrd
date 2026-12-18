"""Turn a Sonarr/Radarr search into releases from the provider's catalog."""
import logging
import re
import time
from dataclasses import dataclass, field
from typing import Dict, List, Optional

from sqlalchemy.ext.asyncio import AsyncSession

from models import ArrSettings, VodCatalogItem
from services.arr import naming
from services.arr.catalog import CatalogService, SeriesDetails, catalog_service
from services.arr.tmdb import TmdbResolver, TmdbTitle

logger = logging.getLogger(__name__)

CAT_MOVIE = 2000
CAT_TV = 5000
_HD = {"720p", "1080p"}
MAX_SERIES_MATCHES = 3
RSS_MOVIES = 50
RSS_SERIES = 10
RSS_EPISODES_PER_SERIES = 5


@dataclass
class Release:
    title: str
    payload: dict
    size: int
    category: int
    published: int
    ids: Dict[str, str] = field(default_factory=dict)
    info_hash: str = ""
    magnet: str = ""

    def __post_init__(self) -> None:
        self.payload["rn"] = self.title
        self.info_hash, self.magnet = naming.encode_payload(self.payload)


def subcategory(base: int, quality: str) -> int:
    q = (quality or "").lower()
    if q == "2160p":
        return base + 45
    if q in _HD:
        return base + 40
    return base + 30


def imdb_digits(value: Optional[str]) -> Optional[str]:
    digits = re.sub(r"\D", "", str(value or ""))
    return digits.lstrip("0") or None if digits else None


def split_query(q: str):
    """``"Heat 1995"`` / ``"Heat (1995)"`` → ``("Heat", 1995)``."""
    title, year = naming.split_provider_name(q)
    if year is None:
        match = re.match(r"^(.*\S)\s+((?:19|20)\d{2})$", title)
        if match:
            title, year = match.group(1), int(match.group(2))
    return title, year


def _int(value) -> Optional[int]:
    try:
        number = int(str(value).strip())
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


class ArrSearch:
    def __init__(
        self,
        session: AsyncSession,
        settings: ArrSettings,
        resolver: TmdbResolver,
        catalog: CatalogService = catalog_service,
    ) -> None:
        self.session = session
        self.settings = settings
        self.tmdb = resolver
        self.catalog = catalog
        self.quality = settings.quality_label or "1080p"
        self.source = settings.source_label or "WEB-DL"

    # ---------------------------------------------------------------- movies

    async def movies(
        self, imdbid: Optional[str] = None, tmdbid: Optional[str] = None, q: Optional[str] = None
    ) -> List[Release]:
        target: Optional[TmdbTitle] = None
        tmdb_id = _int(tmdbid)
        imdb = imdb_digits(imdbid)
        if tmdb_id:
            target = await self.tmdb.details(tmdb_id, "movie") or TmdbTitle(tmdb_id, "", None)
        elif imdb:
            target = await self.tmdb.find(f"tt{int(imdb):07d}", "imdb_id", "movie")

        ids: Dict[str, str] = {}
        if imdb:
            ids["imdb"] = imdb
        if target:
            ids["tmdbid"] = str(target.tmdb_id)

        if target:
            rows = await self.catalog.find(
                self.session, "movie", [target.tmdb_id],
                [target.title, target.original_title or ""], target.year,
            )
        elif q and not (tmdbid or imdbid):
            query, year = split_query(q)
            rows = await self.catalog.find(self.session, "movie", (), [query], year)
            if not rows:
                rows = await self.catalog.search_text(self.session, "movie", query)
        else:
            # An id we could not resolve (no TMDB key): nothing safe to offer.
            rows = []
        return [self._movie_release(row, target, ids) for row in rows]

    def _movie_release(self, row: VodCatalogItem, target: Optional[TmdbTitle], ids: Dict[str, str]) -> Release:
        provider_title, provider_year = naming.split_provider_name(row.name)
        title = (target.title if target and target.title else provider_title)
        year = (target.year if target and target.year else None) or row.year or provider_year
        release_ids = dict(ids)
        if row.tmdb_id and "tmdbid" not in release_ids:
            release_ids["tmdbid"] = str(row.tmdb_id)
        return Release(
            title=naming.movie_release_name(title, year, self.quality, self.source),
            payload={
                "k": "movie", "a": row.account_id, "id": row.item_id,
                "x": row.container_extension, "t": title, "y": year,
            },
            size=naming.fake_size(self.quality, naming.DEFAULT_MOVIE_MINUTES),
            category=subcategory(CAT_MOVIE, self.quality),
            published=row.added_at or int(time.time()),
            ids=release_ids,
        )

    # -------------------------------------------------------------------- tv

    async def tv(
        self,
        tvdbid: Optional[str] = None,
        tmdbid: Optional[str] = None,
        imdbid: Optional[str] = None,
        q: Optional[str] = None,
        season: Optional[str] = None,
        ep: Optional[str] = None,
    ) -> List[Release]:
        target: Optional[TmdbTitle] = None
        tmdb_id, tvdb_id, imdb = _int(tmdbid), _int(tvdbid), imdb_digits(imdbid)
        if tmdb_id:
            target = await self.tmdb.details(tmdb_id, "tv") or TmdbTitle(tmdb_id, "", None)
        elif tvdb_id:
            target = await self.tmdb.find(str(tvdb_id), "tvdb_id", "tv")
        elif imdb:
            target = await self.tmdb.find(f"tt{int(imdb):07d}", "imdb_id", "tv")

        # Echo Sonarr's own ids so it maps results to the series it asked about,
        # whatever the provider calls the show.
        ids: Dict[str, str] = {}
        if tvdb_id:
            ids["tvdbid"] = str(tvdb_id)
        if imdb:
            ids["imdb"] = imdb
        if target:
            ids["tmdbid"] = str(target.tmdb_id)

        if target:
            rows = await self.catalog.find(
                self.session, "series", [target.tmdb_id], [target.title, target.original_title or ""]
            )
        elif q and not (tvdbid or tmdbid or imdbid):
            query, _year = split_query(q)
            rows = await self.catalog.find(self.session, "series", (), [query])
            if not rows:
                rows = await self.catalog.search_text(self.session, "series", query, limit=MAX_SERIES_MATCHES)
        else:
            rows = []

        season_n, ep_n = _int(season), _int(ep)
        if season is not None and str(season).strip() == "0":
            season_n = 0
        releases: List[Release] = []
        for row in rows[:MAX_SERIES_MATCHES]:
            details = await self.catalog.series_details(self.session, row.account_id, row.item_id)
            if not details or not details.episodes:
                continue
            title = target.title if target and target.title else naming.split_provider_name(row.name)[0]
            release_ids = dict(ids)
            if row.tmdb_id and "tmdbid" not in release_ids:
                release_ids["tmdbid"] = str(row.tmdb_id)
            releases.extend(self._series_releases(row, details, title, release_ids, season_n, ep_n))
        return releases

    def _series_releases(
        self,
        row: VodCatalogItem,
        details: SeriesDetails,
        title: str,
        ids: Dict[str, str],
        season: Optional[int],
        ep: Optional[int],
    ) -> List[Release]:
        out: List[Release] = []
        seasons = sorted({e.season for e in details.episodes})
        if season is not None and ep:
            episode = details.find(season, ep)
            return [self._episode_release(row, details, title, ids, episode)] if episode else []
        wanted = [season] if season is not None else seasons
        for number in wanted:
            episodes = details.season(number)
            if not episodes:
                continue
            if len(episodes) > 1:
                out.append(self._season_release(row, details, title, ids, number, episodes))
            if season is not None:
                out.extend(self._episode_release(row, details, title, ids, e) for e in episodes)
        return out

    def _episode_minutes(self, details: SeriesDetails, minutes: Optional[float]) -> float:
        return minutes or details.runtime_minutes or naming.DEFAULT_EPISODE_MINUTES

    def _episode_release(self, row, details, title, ids, episode) -> Release:
        return Release(
            title=naming.episode_release_name(title, episode.season, episode.episode, self.quality, self.source),
            payload={
                "k": "episode", "a": row.account_id, "sid": row.item_id, "id": episode.id,
                "s": episode.season, "e": episode.episode, "x": episode.container_extension,
                "t": title, "et": episode.title or None,
            },
            size=naming.fake_size(self.quality, self._episode_minutes(details, episode.minutes)),
            category=subcategory(CAT_TV, self.quality),
            published=episode.added_at or row.added_at or int(time.time()),
            ids=ids,
        )

    def _season_release(self, row, details, title, ids, number, episodes) -> Release:
        minutes = sum(self._episode_minutes(details, e.minutes) for e in episodes)
        return Release(
            title=naming.season_release_name(title, number, self.quality, self.source),
            payload={"k": "season", "a": row.account_id, "sid": row.item_id, "s": number, "t": title},
            size=naming.fake_size(self.quality, minutes),
            category=subcategory(CAT_TV, self.quality),
            published=max((e.added_at for e in episodes), default=0) or row.added_at or int(time.time()),
            ids=ids,
        )

    # ------------------------------------------------------------------- rss

    async def _known_title(self, row: VodCatalogItem, kind: str) -> Optional[TmdbTitle]:
        if row.tmdb_id and self.tmdb.available:
            return await self.tmdb.details(row.tmdb_id, kind)
        return None

    async def rss_movies(self) -> List[Release]:
        out = []
        for row in await self.catalog.recent(self.session, "movie", RSS_MOVIES):
            target = await self._known_title(row, "movie")
            out.append(self._movie_release(row, target, {}))
        return out

    async def rss_tv(self) -> List[Release]:
        out: List[Release] = []
        for row in await self.catalog.recent(self.session, "series", RSS_SERIES):
            details = await self.catalog.series_details(self.session, row.account_id, row.item_id)
            if not details or not details.episodes:
                continue
            target = await self._known_title(row, "tv")
            title = target.title if target and target.title else naming.split_provider_name(row.name)[0]
            ids = {"tmdbid": str(row.tmdb_id)} if row.tmdb_id else {}
            newest = sorted(details.episodes, key=lambda e: (e.added_at, e.season, e.episode), reverse=True)
            out.extend(
                self._episode_release(row, details, title, ids, e) for e in newest[:RSS_EPISODES_PER_SERIES]
            )
        return out
