"""TMDB lookups the ARR bridge needs: external id → TMDB id, and canonical titles.

Sonarr identifies shows by TVDB id, Radarr by IMDb/TMDB id. Providers that
publish an id at all publish TMDB, so everything is converted to TMDB here.
Uses the TMDB key already saved in Mustarrd's settings (for poster art).
"""
import logging
import time
from dataclasses import dataclass
from typing import Any, Dict, Optional, Tuple

from services.poster_lookup import TMDB_API_BASE, AiohttpJsonClient, JsonClient

logger = logging.getLogger(__name__)

_CACHE_SECONDS = 24 * 3600
_MISS_SECONDS = 3600


@dataclass(frozen=True)
class TmdbTitle:
    tmdb_id: int
    title: str
    year: Optional[int]
    original_title: Optional[str] = None


def _year(date_text: Optional[str]) -> Optional[int]:
    if date_text and len(date_text) >= 4 and date_text[:4].isdigit():
        return int(date_text[:4])
    return None


class TmdbResolver:
    def __init__(self, api_key: Optional[str], http: Optional[JsonClient] = None) -> None:
        self._key = (api_key or "").strip()
        self._http = http or AiohttpJsonClient()

    @property
    def available(self) -> bool:
        return bool(self._key)

    def _auth(self) -> Tuple[Dict[str, str], Dict[str, str]]:
        if self._key.startswith("eyJ") or len(self._key) > 64:
            return {}, {"Authorization": f"Bearer {self._key}"}
        return {"api_key": self._key}, {}

    async def _get(self, path: str, params: Optional[Dict[str, str]] = None) -> Optional[Any]:
        if not self._key:
            return None
        cache_key = (path, tuple(sorted((params or {}).items())))
        hit = _cache.get(cache_key)
        if hit and hit[0] > time.monotonic():
            return hit[1]
        auth_params, headers = self._auth()
        merged = dict(params or {})
        merged.update(auth_params)
        try:
            status, data = await self._http.get(f"{TMDB_API_BASE}{path}", params=merged, headers=headers)
        except Exception:  # noqa: BLE001 - a TMDB outage must not break a search
            logger.warning("TMDB request failed: %s", path, exc_info=True)
            return None
        ttl = _CACHE_SECONDS if status == 200 else _MISS_SECONDS
        value = data if status == 200 else None
        _cache[cache_key] = (time.monotonic() + ttl, value)
        return value

    async def find(self, external_id: str, source: str, kind: str) -> Optional[TmdbTitle]:
        """``source`` is ``tvdb_id`` or ``imdb_id``; ``kind`` is ``tv`` or ``movie``."""
        data = await self._get(f"/find/{external_id}", {"external_source": source})
        if not isinstance(data, dict):
            return None
        results = data.get("tv_results" if kind == "tv" else "movie_results") or []
        if not results:
            return None
        return self._title(results[0], kind)

    async def details(self, tmdb_id: int, kind: str) -> Optional[TmdbTitle]:
        data = await self._get(f"/{'tv' if kind == 'tv' else 'movie'}/{int(tmdb_id)}")
        if not isinstance(data, dict):
            return None
        return self._title(data, kind)

    @staticmethod
    def _title(item: dict, kind: str) -> Optional[TmdbTitle]:
        try:
            tmdb_id = int(item.get("id"))
        except (TypeError, ValueError):
            return None
        if kind == "tv":
            return TmdbTitle(
                tmdb_id,
                item.get("name") or item.get("original_name") or "",
                _year(item.get("first_air_date")),
                item.get("original_name"),
            )
        return TmdbTitle(
            tmdb_id,
            item.get("title") or item.get("original_title") or "",
            _year(item.get("release_date")),
            item.get("original_title"),
        )


# Process-wide: TMDB answers do not change minute to minute, and Sonarr asks
# the same questions every RSS cycle.
_cache: Dict[Tuple[str, tuple], Tuple[float, Any]] = {}


def clear_cache() -> None:
    _cache.clear()
