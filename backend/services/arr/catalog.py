"""Local copy of each provider's On Demand catalog, and lookups against it.

Sonarr/Radarr ask "do you have TVDB 81189 season 2?" or "anything new?" many
times a day. The movie and series *lists* are synced from the provider in the
background (every ``catalog_refresh_hours``) and answered from SQLite. Episode
lists are only fetched for a series somebody actually asked about, and kept in
memory for a few hours.
"""
import asyncio
import logging
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Sequence, Tuple

from sqlalchemy import delete, insert, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from database import async_session_maker
from models import ArrSettings, VodCatalogItem, XtreamAccount
from services.account_credentials import resolve_account_password_with_migration
from services.arr.naming import clean_title, split_provider_name
from services.log_stream import backend_log_stream
from services.xtream_client import XtreamClient

logger = logging.getLogger(__name__)

EPISODE_CACHE_SECONDS = 6 * 3600
_LOOP_SECONDS = 10 * 60
MAX_MATCHES = 5


def _int(value: Any) -> Optional[int]:
    try:
        number = int(str(value).strip())
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


def _first(item: dict, *keys) -> Any:
    for key in keys:
        value = item.get(key)
        if value not in (None, "", "0", 0):
            return value
    return None


def _year_from(*values: Any) -> Optional[int]:
    for value in values:
        text = str(value or "").strip()
        if len(text) >= 4 and text[:4].isdigit() and text[:2] in ("19", "20"):
            return int(text[:4])
    return None


def catalog_row(account_id: int, kind: str, item: dict) -> Optional[dict]:
    """Provider list entry → ``vod_catalog`` row values, or None if unusable."""
    if not isinstance(item, dict):
        return None
    item_id = _first(item, "stream_id", "series_id", "id") if kind == "movie" else _first(item, "series_id", "id")
    name = item.get("name") or item.get("title")
    if not item_id or not name:
        return None
    title, name_year = split_provider_name(str(name))
    year = name_year or _year_from(
        item.get("year"), item.get("releaseDate"), item.get("releasedate"), item.get("release_date")
    )
    return {
        "account_id": account_id,
        "kind": kind,
        "item_id": str(item_id)[:64],
        "name": str(name)[:500],
        "clean_title": clean_title(title)[:500],
        "year": year,
        "tmdb_id": _int(_first(item, "tmdb", "tmdb_id")),
        "container_extension": (str(item.get("container_extension") or "")[:16] or None),
        "added_at": _int(_first(item, "added", "last_modified")) or 0,
        "seen_at": datetime.utcnow(),
    }


@dataclass
class Episode:
    id: str
    season: int
    episode: int
    title: str
    container_extension: Optional[str]
    direct_source: Optional[str]
    minutes: Optional[float]
    added_at: int


@dataclass
class SeriesDetails:
    account_id: int
    series_id: str
    raw: dict
    episodes: List[Episode] = field(default_factory=list)

    def season(self, number: int) -> List[Episode]:
        return sorted((e for e in self.episodes if e.season == number), key=lambda e: e.episode)

    def find(self, season: int, episode: int) -> Optional[Episode]:
        return next((e for e in self.episodes if e.season == season and e.episode == episode), None)

    @property
    def runtime_minutes(self) -> Optional[float]:
        info = self.raw.get("info") if isinstance(self.raw.get("info"), dict) else {}
        run = info.get("episode_run_time")
        if isinstance(run, list):
            run = run[0] if run else None
        return float(_int(run) or 0) or None


def parse_series_info(account_id: int, series_id: str, raw: Any) -> SeriesDetails:
    raw = raw if isinstance(raw, dict) else {}
    details = SeriesDetails(account_id, str(series_id), raw)
    seasons = raw.get("episodes") or {}
    if isinstance(seasons, list):
        seasons = {str(i): eps for i, eps in enumerate(seasons, 1)}
    if not isinstance(seasons, dict):
        return details
    for season_key, episodes in seasons.items():
        for ep in episodes or []:
            if not isinstance(ep, dict):
                continue
            ep_id = _first(ep, "id", "stream_id", "episode_id")
            info = ep.get("info") if isinstance(ep.get("info"), dict) else {}
            season = _int(ep.get("season")) or _int(info.get("season")) or _int(season_key) or 0
            number = _int(ep.get("episode_num")) or _int(ep.get("episode")) or 0
            if not ep_id or number <= 0:
                continue
            seconds = _int(info.get("duration_secs"))
            if not seconds and isinstance(info.get("duration"), str) and ":" in info["duration"]:
                try:
                    h, m, s = (int(x) for x in info["duration"].split(":")[-3:])
                    seconds = h * 3600 + m * 60 + s
                except ValueError:
                    seconds = None
            details.episodes.append(
                Episode(
                    id=str(ep_id),
                    season=season,
                    episode=number,
                    title=str(ep.get("title") or ""),
                    container_extension=ep.get("container_extension") or None,
                    direct_source=ep.get("direct_source") or None,
                    minutes=(seconds / 60.0) if seconds else None,
                    added_at=_int(ep.get("added")) or 0,
                )
            )
    return details


async def client_for(session: AsyncSession, account: XtreamAccount) -> XtreamClient:
    password = await resolve_account_password_with_migration(session, account)
    return XtreamClient(account.server_url, account.username, password)


async def get_arr_settings(session: AsyncSession) -> ArrSettings:
    row = (await session.execute(select(ArrSettings))).scalars().first()
    if row is None:
        import secrets

        row = ArrSettings(enabled=False, api_key=secrets.token_hex(16))
        session.add(row)
        await session.commit()
        await session.refresh(row)
    return row


class CatalogService:
    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._episodes: Dict[Tuple[int, str], Tuple[float, SeriesDetails]] = {}
        self._running = False

    # ------------------------------------------------------------------ sync

    async def refresh_all(self, session_maker=async_session_maker) -> dict:
        """Re-sync every active account's movie and series lists."""
        async with self._lock:
            counts: Dict[str, int] = {"movies": 0, "series": 0, "accounts": 0}
            errors: List[str] = []
            async with session_maker() as session:
                accounts = (
                    await session.execute(select(XtreamAccount).where(XtreamAccount.is_active.is_(True)))
                ).scalars().all()
                for account in accounts:
                    if account.vod_available is False:
                        continue
                    try:
                        movies, series = await self._refresh_account(session, account)
                        counts["movies"] += movies
                        counts["series"] += series
                        counts["accounts"] += 1
                    except Exception as exc:  # noqa: BLE001 - one bad account must not stop the rest
                        logger.warning("Catalog sync failed for account %s", account.id, exc_info=True)
                        errors.append(f"{account.name}: {exc}")
                settings = await get_arr_settings(session)
                settings.last_catalog_refresh = datetime.utcnow()
                settings.last_catalog_error = "; ".join(errors)[:2000] or None
                await session.commit()
            self._episodes.clear()
            message = (
                f"ARR catalog synced: {counts['movies']} movies, {counts['series']} shows "
                f"from {counts['accounts']} account(s)."
            )
            await backend_log_stream.emit(source="arr", message=message, level="warning" if errors else "info")
            counts["errors"] = errors
            return counts

    async def _refresh_account(self, session: AsyncSession, account: XtreamAccount) -> Tuple[int, int]:
        client = await client_for(session, account)
        try:
            movies = await client.get_vod_streams(None)
            series = await client.get_series(None)
        finally:
            await client.close()
        totals = []
        for kind, items in (("movie", movies), ("series", series)):
            rows: Dict[str, dict] = {}
            for item in items or []:
                row = catalog_row(account.id, kind, item)
                if row:
                    rows[row["item_id"]] = row
            await session.execute(
                delete(VodCatalogItem).where(
                    VodCatalogItem.account_id == account.id, VodCatalogItem.kind == kind
                )
            )
            values = list(rows.values())
            for start in range(0, len(values), 2000):
                await session.execute(insert(VodCatalogItem), values[start:start + 2000])
            totals.append(len(values))
        await session.commit()
        return totals[0], totals[1]

    async def process_queue(self) -> None:
        """Background loop: sync when the bridge is on and the copy is stale."""
        self._running = True
        while self._running:
            try:
                async with async_session_maker() as session:
                    settings = await get_arr_settings(session)
                    due = settings.enabled and (
                        settings.last_catalog_refresh is None
                        or datetime.utcnow() - settings.last_catalog_refresh
                        >= timedelta(hours=max(1, int(settings.catalog_refresh_hours or 12)))
                    )
                if due:
                    await self.refresh_all()
            except asyncio.CancelledError:
                break
            except Exception:  # noqa: BLE001
                logger.exception("ARR catalog loop error")
            await asyncio.sleep(_LOOP_SECONDS)

    # --------------------------------------------------------------- lookups

    @staticmethod
    async def find(
        session: AsyncSession,
        kind: str,
        tmdb_ids: Sequence[int] = (),
        titles: Sequence[str] = (),
        year: Optional[int] = None,
    ) -> List[VodCatalogItem]:
        """Catalog entries for one title: by TMDB id first, then by exact clean title."""
        ids = [int(t) for t in tmdb_ids if t]
        if ids:
            rows = (
                await session.execute(
                    select(VodCatalogItem)
                    .where(VodCatalogItem.kind == kind, VodCatalogItem.tmdb_id.in_(ids))
                    .order_by(VodCatalogItem.added_at.desc())
                    .limit(MAX_MATCHES)
                )
            ).scalars().all()
            if rows:
                return list(rows)
        cleaned = sorted({clean_title(t) for t in titles if t and clean_title(t)})
        if not cleaned:
            return []
        rows = (
            await session.execute(
                select(VodCatalogItem)
                .where(VodCatalogItem.kind == kind, VodCatalogItem.clean_title.in_(cleaned))
                .order_by(VodCatalogItem.added_at.desc())
                .limit(50)
            )
        ).scalars().all()
        if year:
            # A remake shares its title; only trust a year that is close.
            rows = [r for r in rows if r.year is None or abs(r.year - year) <= 1]
            # Prefer entries whose year is known and right.
            rows.sort(key=lambda r: r.year is None)
        # Entries already tagged with another TMDB id are a different title.
        if ids:
            rows = [r for r in rows if r.tmdb_id is None or r.tmdb_id in ids]
        return list(rows[:MAX_MATCHES])

    @staticmethod
    async def search_text(session: AsyncSession, kind: str, query: str, limit: int = 25) -> List[VodCatalogItem]:
        cleaned = clean_title(query)
        if not cleaned:
            return []
        words = cleaned.split()
        stmt = select(VodCatalogItem).where(VodCatalogItem.kind == kind)
        for word in words[:6]:
            stmt = stmt.where(VodCatalogItem.clean_title.like(f"%{word}%"))
        rows = (await session.execute(stmt.order_by(VodCatalogItem.added_at.desc()).limit(limit))).scalars().all()
        return list(rows)

    @staticmethod
    async def recent(session: AsyncSession, kind: str, limit: int) -> List[VodCatalogItem]:
        rows = (
            await session.execute(
                select(VodCatalogItem)
                .where(VodCatalogItem.kind == kind)
                .order_by(VodCatalogItem.added_at.desc())
                .limit(limit)
            )
        ).scalars().all()
        return list(rows)

    @staticmethod
    async def is_empty(session: AsyncSession) -> bool:
        return (await session.execute(select(VodCatalogItem.id).limit(1))).first() is None

    async def series_details(
        self, session: AsyncSession, account_id: int, series_id: str, fresh: bool = False
    ) -> Optional[SeriesDetails]:
        key = (int(account_id), str(series_id))
        hit = self._episodes.get(key)
        if hit and not fresh and hit[0] > time.monotonic():
            return hit[1]
        account = await session.get(XtreamAccount, int(account_id))
        if account is None:
            return None
        client = await client_for(session, account)
        try:
            raw = await client.get_series_info(str(series_id))
        except Exception:  # noqa: BLE001
            logger.warning("Series info failed account=%s series=%s", account_id, series_id, exc_info=True)
            return hit[1] if hit else None
        finally:
            await client.close()
        details = parse_series_info(int(account_id), str(series_id), raw)
        self._episodes[key] = (time.monotonic() + EPISODE_CACHE_SECONDS, details)
        return details


catalog_service = CatalogService()
