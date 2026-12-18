"""Background fill for the On Demand library: details, TMDB matches, posters.

Three independent loops, each deliberately slow:

* **details** - one provider request every ``provider_request_seconds``
  (default 15 s): show episode lists first (new shows first, then shows the
  provider marks as changed), then movie details. A large catalog takes a few
  days the first time and minutes a day after that.
* **tmdb** - matches titles to TMDB (by the provider's TMDB id, else by title
  and year) to get a good poster. About three requests a second.
* **posters** - downloads each poster once into a disk cache, a few a second.

Anything a person is looking at jumps the queue (``prioritize``).
"""
import asyncio
import collections
import hashlib
import json
import logging
from datetime import datetime
from typing import Any, Deque, Iterable, Optional, Tuple

from sqlalchemy import and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from database import async_session_maker
from models import AppSettings, VodItem, XtreamAccount
from services.poster_art import PosterCache, tmdb_api_key_from
from services.poster_lookup import TMDB_API_BASE, AiohttpJsonClient, JsonClient
from services.vod_library.sync import client_for, get_library_settings
from services.vod_library.text import same_title

logger = logging.getLogger(__name__)

TMDB_IMAGE_BASE = "https://image.tmdb.org/t/p/w342"
TMDB_REQUEST_GAP = 0.35
POSTER_GAP = 0.2
IDLE_SECONDS = 60


class VodPosterCache(PosterCache):
    cache_subdir = "vod_posters"


vod_poster_cache = VodPosterCache()


def poster_source(item: VodItem) -> Optional[str]:
    """The image URL a title's poster comes from: TMDB when matched, else the provider's."""
    if item.tmdb_poster_path:
        return f"{TMDB_IMAGE_BASE}{item.tmdb_poster_path}"
    return item.provider_image or None


def poster_version(item: VodItem) -> str:
    """Changes when the poster source changes, so browsers do not keep a stale copy."""
    source = poster_source(item) or ""
    return hashlib.sha1(source.encode("utf-8")).hexdigest()[:8] if source else "0"


# --------------------------------------------------------------------- TMDB

def _year(text: Optional[str]) -> Optional[int]:
    if text and len(text) >= 4 and text[:4].isdigit():
        return int(text[:4])
    return None


class VodTmdb:
    def __init__(self, api_key: str, http: Optional[JsonClient] = None) -> None:
        self._key = (api_key or "").strip()
        self._http = http or AiohttpJsonClient()

    def _auth(self):
        if self._key.startswith("eyJ") or len(self._key) > 64:
            return {}, {"Authorization": f"Bearer {self._key}"}
        return {"api_key": self._key}, {}

    async def _get(self, path: str, params: Optional[dict] = None) -> Tuple[int, Any]:
        auth_params, headers = self._auth()
        merged = dict(params or {})
        merged.update(auth_params)
        return await self._http.get(f"{TMDB_API_BASE}{path}", params=merged, headers=headers)

    async def match(self, kind: str, title: str, year: Optional[int], tmdb_id: Optional[int]):
        """→ (tmdb_id, poster_path) on a confident match, None when there is none,
        or raise on a transport error (so the item is retried later)."""
        media = "tv" if kind == "series" else "movie"
        if tmdb_id:
            status, data = await self._get(f"/{media}/{int(tmdb_id)}")
            if status == 200 and isinstance(data, dict):
                return int(data.get("id") or tmdb_id), data.get("poster_path")
            if status not in (404,):
                raise RuntimeError(f"TMDB answered {status}")
        if not title:
            return None
        year_key = "first_air_date_year" if media == "tv" else "year"
        attempts = [{"query": title, year_key: str(year)}] if year else []
        attempts.append({"query": title})
        for params in attempts:
            status, data = await self._get(f"/search/{media}", params)
            if status != 200:
                raise RuntimeError(f"TMDB answered {status}")
            for result in (data or {}).get("results") or []:
                names = (result.get("name"), result.get("original_name")) if media == "tv" else (
                    result.get("title"), result.get("original_title"))
                if not any(same_title(title, n) for n in names):
                    continue
                result_year = _year(result.get("first_air_date") if media == "tv" else result.get("release_date"))
                if year and result_year and abs(result_year - year) > 1:
                    continue
                return int(result["id"]), result.get("poster_path")
        return None


# -------------------------------------------------------------------- loops

class LibraryFill:
    def __init__(self) -> None:
        self._details_first: Deque[int] = collections.deque(maxlen=500)
        self._tmdb_first: Deque[int] = collections.deque(maxlen=2000)
        # row id -> the image URL that failed; a different URL is tried again.
        self._poster_failed: dict = {}
        self._poster_offset = 0
        self._tasks = []
        self._events: list = []

    # ---- waking

    def wake(self) -> None:
        """New work may exist (sync finished, key saved, someone is browsing)."""
        for event in self._events:
            event.set()

    async def _sleep(self, seconds: float, event: Optional[asyncio.Event]) -> None:
        if event is None or seconds <= 1:
            await asyncio.sleep(seconds)
            return
        try:
            await asyncio.wait_for(event.wait(), timeout=seconds)
        except asyncio.TimeoutError:
            pass
        event.clear()

    # ---- priority

    def prioritize_details(self, row_ids: Iterable[int]) -> None:
        added = False
        for row_id in row_ids:
            if row_id in self._details_first:
                continue
            self._details_first.appendleft(int(row_id))
            added = True
        if added:
            self.wake()

    def prioritize_tmdb(self, row_ids: Iterable[int]) -> None:
        added = False
        for row_id in reversed(list(row_ids)):
            if row_id not in self._tmdb_first:
                self._tmdb_first.appendleft(int(row_id))
                added = True
        if added:
            self.wake()

    # ---- details

    @staticmethod
    def details_stale(item: VodItem) -> bool:
        if item.info_fetched_at is None:
            return True
        if item.kind == "series" and item.modified_at and item.info_modified_at != item.modified_at:
            return True
        return False

    async def fetch_details(self, session: AsyncSession, item: VodItem) -> Optional[dict]:
        """Ask the provider for one title's details and store them. Returns them."""
        account = await session.get(XtreamAccount, item.account_id)
        if account is None:
            return None
        client = await client_for(session, account)
        try:
            if item.kind == "series":
                info = await client.get_series_info(item.item_id)
            else:
                info = await client.get_vod_info(item.item_id)
        finally:
            await client.close()
        if not isinstance(info, (dict, list)):
            info = {}
        item.info_json = json.dumps(info, separators=(",", ":"), default=str)
        item.info_fetched_at = datetime.utcnow()
        item.info_modified_at = item.modified_at
        await session.commit()
        return info

    async def _next_details(self, session: AsyncSession) -> Optional[VodItem]:
        while self._details_first:
            item = await session.get(VodItem, self._details_first.popleft())
            if item is not None and self.details_stale(item):
                return item
        series_stale = and_(
            VodItem.kind == "series",
            or_(
                VodItem.info_fetched_at.is_(None),
                and_(VodItem.modified_at > 0, VodItem.info_modified_at.is_distinct_from(VodItem.modified_at)),
            ),
        )
        item = (
            await session.execute(
                select(VodItem).where(series_stale)
                .order_by(VodItem.first_seen_at.desc(), VodItem.added_at.desc()).limit(1)
            )
        ).scalars().first()
        if item is not None:
            return item
        return (
            await session.execute(
                select(VodItem).where(VodItem.kind == "movie", VodItem.info_fetched_at.is_(None))
                .order_by(VodItem.first_seen_at.desc(), VodItem.added_at.desc()).limit(1)
            )
        ).scalars().first()

    async def details_loop(self) -> None:
        event = self._new_event()
        while True:
            gap = IDLE_SECONDS
            try:
                async with async_session_maker() as session:
                    settings = await get_library_settings(session)
                    if settings.enabled and settings.fetch_episodes:
                        gap = max(2, int(settings.provider_request_seconds or 15))
                        item = await self._next_details(session)
                        if item is None:
                            gap = IDLE_SECONDS
                        else:
                            try:
                                await self.fetch_details(session, item)
                            except Exception as exc:  # noqa: BLE001 - park it; retried when the provider changes it
                                await session.rollback()
                                item = await session.get(VodItem, item.id)
                                if item is not None:
                                    item.info_fetched_at = datetime.utcnow()
                                    item.info_modified_at = item.modified_at
                                    await session.commit()
                                logger.warning("On Demand details failed for %s %s: %s",
                                               getattr(item, "kind", "?"), getattr(item, "item_id", "?"), exc)
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                logger.exception("On Demand details loop error")
            # The provider gap is a floor; only idle waits can be cut short.
            if gap == IDLE_SECONDS:
                await self._sleep(gap, event)
            else:
                await asyncio.sleep(gap)

    # ---- TMDB

    async def _tmdb_batch(self, session: AsyncSession, limit: int = 25):
        items = []
        while self._tmdb_first and len(items) < limit:
            item = await session.get(VodItem, self._tmdb_first.popleft())
            if item is not None and item.tmdb_status == "pending":
                items.append(item)
        if len(items) < limit:
            seen = [i.id for i in items]
            stmt = select(VodItem).where(VodItem.tmdb_status == "pending")
            if seen:
                stmt = stmt.where(VodItem.id.not_in(seen))
            items += (
                await session.execute(
                    stmt.order_by(VodItem.first_seen_at.desc(), VodItem.position).limit(limit - len(items))
                )
            ).scalars().all()
        return items

    async def tmdb_loop(self, http: Optional[JsonClient] = None) -> None:
        event = self._new_event()
        while True:
            pause = IDLE_SECONDS
            try:
                async with async_session_maker() as session:
                    settings = await get_library_settings(session)
                    app_settings = (await session.execute(select(AppSettings))).scalars().first()
                    key = tmdb_api_key_from(app_settings)
                    if settings.enabled and settings.match_tmdb and key:
                        tmdb = VodTmdb(key, http)
                        items = await self._tmdb_batch(session)
                        for item in items:
                            try:
                                found = await tmdb.match(item.kind, item.title, item.year, item.provider_tmdb_id)
                            except Exception as exc:  # noqa: BLE001 - leave pending, try later
                                logger.warning("TMDB lookup failed (%s); pausing matching for a minute", exc)
                                break
                            if found:
                                item.tmdb_status, item.tmdb_id = "matched", found[0]
                                if found[1] and found[1] != item.tmdb_poster_path:
                                    item.tmdb_poster_path, item.poster_cached = found[1], False
                            else:
                                item.tmdb_status = "none"
                            await session.commit()
                            await asyncio.sleep(TMDB_REQUEST_GAP)
                        else:
                            pause = 1 if items else IDLE_SECONDS
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                logger.exception("TMDB matching loop error")
            await self._sleep(pause, event)

    # ---- posters

    async def poster_loop(self) -> None:
        event = self._new_event()
        while True:
            pause = IDLE_SECONDS
            try:
                async with async_session_maker() as session:
                    settings = await get_library_settings(session)
                    app_settings = (await session.execute(select(AppSettings))).scalars().first()
                    has_key = bool(tmdb_api_key_from(app_settings)) and settings.match_tmdb
                    if settings.enabled and settings.prefetch_posters:
                        stmt = select(VodItem).where(VodItem.poster_cached.is_(False))
                        if has_key:
                            # Wait for the TMDB decision so each poster is fetched once.
                            stmt = stmt.where(VodItem.tmdb_status != "pending")
                        candidates = (
                            await session.execute(
                                stmt.order_by(VodItem.first_seen_at.desc(), VodItem.position, VodItem.id)
                                .offset(self._poster_offset).limit(500)
                            )
                        ).scalars().all()
                        items = [
                            i for i in candidates
                            if poster_source(i) and self._poster_failed.get(i.id) != poster_source(i)
                        ][:50]
                        # Page past a run of titles whose images keep failing.
                        if not items and len(candidates) == 500:
                            self._poster_offset += 500
                        elif len(candidates) < 500:
                            self._poster_offset = 0
                        for item in items:
                            if await self.cache_poster(item):
                                item.poster_cached = True
                                self._poster_failed.pop(item.id, None)
                                await session.commit()
                            else:
                                self._poster_failed[item.id] = poster_source(item)
                            await asyncio.sleep(POSTER_GAP)
                        pause = 1 if items or self._poster_offset else IDLE_SECONDS
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                logger.exception("Poster loop error")
            await self._sleep(pause, event)

    @staticmethod
    async def cache_poster(item: VodItem) -> bool:
        url = poster_source(item)
        if not url:
            return False
        return await vod_poster_cache.get_image(url) is not None

    # ---- lifecycle

    def _new_event(self) -> asyncio.Event:
        event = asyncio.Event()
        self._events.append(event)
        return event

    def start(self) -> list:
        self._tasks = [
            asyncio.create_task(self.details_loop()),
            asyncio.create_task(self.tmdb_loop()),
            asyncio.create_task(self.poster_loop()),
        ]
        return self._tasks


library_fill = LibraryFill()
