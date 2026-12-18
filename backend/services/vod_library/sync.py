"""Daily sync of each provider's movie and show lists into ``vod_items``.

Four provider requests per account (two category lists, two item lists). The
result is compared with what is stored: new titles are inserted, changed ones
updated, and titles the provider dropped are deleted. Background work that
already happened for a title (TMDB match, cached poster, episode list) is kept
unless the title itself changed.
"""
import asyncio
import json
import logging
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import bindparam, delete, insert, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from database import async_session_maker
from models import VodCategory, VodItem, VodLibrarySettings, VodSyncState, XtreamAccount
from services.account_credentials import resolve_account_password_with_migration
from services.log_stream import backend_log_stream
from services.vod_library.text import fold, sort_key, split_provider_name
from services.xtream_client import XtreamClient

logger = logging.getLogger(__name__)

_LIST_FIELDS = (
    "category_id", "name", "title", "sort_title", "search_text", "year", "rating", "provider_image",
    "container_extension", "direct_source", "provider_tmdb_id", "position", "added_at", "modified_at",
    "list_json",
)


def _int(value: Any) -> Optional[int]:
    try:
        number = int(float(str(value).strip()))
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


def _float(value: Any) -> Optional[float]:
    try:
        number = float(str(value).strip())
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


def _first(item: dict, *keys) -> Any:
    for key in keys:
        value = item.get(key)
        if value not in (None, "", "0", 0, [], {}):
            return value
    return None


def _year_from(*values: Any) -> Optional[int]:
    for value in values:
        text = str(value or "").strip()
        if len(text) >= 4 and text[:4].isdigit() and text[:2] in ("19", "20"):
            return int(text[:4])
    return None


def _image(value: Any) -> Optional[str]:
    text = str(value or "").strip()
    return text if text.lower().startswith(("http://", "https://")) else None


def item_values(account_id: int, kind: str, position: int, entry: Any) -> Optional[dict]:
    """Provider list entry → ``vod_items`` column values (list fields only)."""
    if not isinstance(entry, dict):
        return None
    item_id = _first(entry, "stream_id", "id") if kind == "movie" else _first(entry, "series_id", "id")
    name = entry.get("name") or entry.get("title")
    if item_id is None or not name:
        return None
    name = str(name)
    title, name_year = split_provider_name(name)
    year = name_year or _year_from(
        entry.get("year"), entry.get("releaseDate"), entry.get("releasedate"), entry.get("release_date")
    )
    category = entry.get("category_id")
    if category in (None, "") and isinstance(entry.get("category_ids"), list) and entry["category_ids"]:
        category = entry["category_ids"][0]
    return {
        "account_id": account_id,
        "kind": kind,
        "item_id": str(item_id)[:64],
        "category_id": str(category)[:64] if category not in (None, "") else None,
        "name": name[:500],
        "title": title[:500],
        "sort_title": sort_key(title)[:500],
        "search_text": f"{fold(title)} {fold(name)}"[:1000],
        "year": year,
        "rating": _float(entry.get("rating")),
        "provider_image": _image(_first(entry, "stream_icon", "cover", "cover_big")),
        "container_extension": (str(entry.get("container_extension") or "")[:16] or None),
        "direct_source": (str(entry.get("direct_source") or "") or None),
        "provider_tmdb_id": _int(_first(entry, "tmdb", "tmdb_id")),
        "position": position,
        "added_at": _int(entry.get("added")) or 0,
        "modified_at": _int(entry.get("last_modified")) or 0,
        "list_json": json.dumps(entry, separators=(",", ":"), default=str),
    }


async def client_for(session: AsyncSession, account: XtreamAccount) -> XtreamClient:
    password = await resolve_account_password_with_migration(session, account)
    return XtreamClient(account.server_url, account.username, password)


async def get_library_settings(session: AsyncSession) -> VodLibrarySettings:
    row = (await session.execute(select(VodLibrarySettings))).scalars().first()
    if row is None:
        row = VodLibrarySettings()
        session.add(row)
        await session.commit()
        await session.refresh(row)
    return row


class LibrarySync:
    def __init__(self) -> None:
        self._locks: Dict[int, asyncio.Lock] = {}
        self._running: Dict[int, bool] = {}
        self._loop_running = False

    def is_running(self, account_id: int) -> bool:
        return self._running.get(int(account_id), False)

    def start(self, account_id: int) -> bool:
        """Kick off a sync in the background unless one is already running."""
        if self.is_running(account_id):
            return False
        self._running[int(account_id)] = True
        asyncio.create_task(self._sync_logged(int(account_id)))
        return True

    async def _sync_logged(self, account_id: int) -> None:
        try:
            await self.sync_account(account_id)
        except Exception:  # noqa: BLE001 - logged; the loop will try again later
            logger.exception("On Demand library sync failed for account %s", account_id)

    async def sync_account(self, account_id: int, session_maker=async_session_maker) -> Tuple[int, int, int]:
        lock = self._locks.setdefault(int(account_id), asyncio.Lock())
        async with lock:
            self._running[int(account_id)] = True
            try:
                async with session_maker() as session:
                    account = await session.get(XtreamAccount, int(account_id))
                    if account is None:
                        return 0, 0, 0
                    state = (
                        await session.execute(select(VodSyncState).where(VodSyncState.account_id == account.id))
                    ).scalars().first()
                    if state is None:
                        state = VodSyncState(account_id=account.id)
                        session.add(state)
                    try:
                        added, changed, removed = await self._sync(session, account)
                    except Exception as exc:
                        await session.rollback()
                        state = (
                            await session.execute(select(VodSyncState).where(VodSyncState.account_id == account.id))
                        ).scalars().first() or VodSyncState(account_id=account.id)
                        session.add(state)
                        state.last_sync_error = str(exc)[:2000] or exc.__class__.__name__
                        state.last_sync_at = datetime.utcnow()
                        await session.commit()
                        await backend_log_stream.emit(
                            source="vod", level="error", account_id=account.id, account_name=account.name,
                            message=f"On Demand library sync failed: {state.last_sync_error}",
                        )
                        raise
                    state.last_sync_at = datetime.utcnow()
                    state.last_sync_error = None
                    state.last_added, state.last_removed = added, removed
                    await session.commit()
                    from services.vod_library.fill import library_fill

                    library_fill.wake()
                    await backend_log_stream.emit(
                        source="vod", account_id=account.id, account_name=account.name,
                        message=f"On Demand library synced: {added} new, {changed} changed, {removed} removed.",
                    )
                    return added, changed, removed
            finally:
                self._running[int(account_id)] = False

    async def _sync(self, session: AsyncSession, account: XtreamAccount) -> Tuple[int, int, int]:
        client = await client_for(session, account)
        try:
            movie_cats = await client.get_vod_categories()
            series_cats = await client.get_series_categories()
            movies = await client.get_vod_streams(None)
            series = await client.get_series(None)
        finally:
            await client.close()

        await self._store_categories(session, account.id, "movie", movie_cats)
        await self._store_categories(session, account.id, "series", series_cats)
        totals = [0, 0, 0]
        for kind, entries in (("movie", movies), ("series", series)):
            added, changed, removed = await self._store_items(session, account.id, kind, entries or [])
            totals[0] += added
            totals[1] += changed
            totals[2] += removed
        await session.commit()
        return totals[0], totals[1], totals[2]

    @staticmethod
    async def _store_categories(session: AsyncSession, account_id: int, kind: str, categories: Any) -> None:
        await session.execute(
            delete(VodCategory).where(VodCategory.account_id == account_id, VodCategory.kind == kind)
        )
        rows = []
        seen = set()
        for position, cat in enumerate(categories or []):
            if not isinstance(cat, dict) or cat.get("category_id") in (None, ""):
                continue
            category_id = str(cat["category_id"])[:64]
            if category_id in seen:
                continue
            seen.add(category_id)
            rows.append({
                "account_id": account_id, "kind": kind, "category_id": category_id,
                "name": str(cat.get("category_name") or category_id)[:255], "position": position,
            })
        if rows:
            await session.execute(insert(VodCategory), rows)

    @staticmethod
    async def _store_items(session: AsyncSession, account_id: int, kind: str, entries: List[Any]) -> Tuple[int, int, int]:
        incoming: Dict[str, dict] = {}
        for position, entry in enumerate(entries):
            values = item_values(account_id, kind, position, entry)
            if values and values["item_id"] not in incoming:
                incoming[values["item_id"]] = values

        existing = {
            row.item_id: row
            for row in (
                await session.execute(
                    select(
                        VodItem.id, VodItem.item_id, VodItem.list_json, VodItem.position,
                        VodItem.title, VodItem.year, VodItem.provider_tmdb_id,
                    ).where(VodItem.account_id == account_id, VodItem.kind == kind)
                )
            ).all()
        }

        new_rows, changed_rows = [], []
        for item_id, values in incoming.items():
            old = existing.get(item_id)
            if old is None:
                new_rows.append(values)
                continue
            if old.list_json == values["list_json"] and old.position == values["position"]:
                continue
            row = {f"v_{k}": values[k] for k in _LIST_FIELDS}
            row["row_id"] = old.id
            # A different title or TMDB id means the old match may be wrong.
            rematch = (old.title, old.year, old.provider_tmdb_id) != (
                values["title"], values["year"], values["provider_tmdb_id"]
            )
            row["v_tmdb_status_reset"] = rematch
            changed_rows.append(row)

        for start in range(0, len(new_rows), 1000):
            await session.execute(insert(VodItem), new_rows[start:start + 1000])

        if changed_rows:
            table = VodItem.__table__
            stmt = (
                update(table)
                .where(table.c.id == bindparam("row_id"))
                .values({k: bindparam(f"v_{k}") for k in _LIST_FIELDS})
            )
            plain = [{k: v for k, v in r.items() if k != "v_tmdb_status_reset"} for r in changed_rows]
            for start in range(0, len(plain), 1000):
                await session.execute(stmt, plain[start:start + 1000])
            reset_ids = [r["row_id"] for r in changed_rows if r["v_tmdb_status_reset"]]
            for start in range(0, len(reset_ids), 900):
                await session.execute(
                    update(VodItem)
                    .where(VodItem.id.in_(reset_ids[start:start + 900]))
                    .values(tmdb_status="pending", tmdb_id=None, tmdb_poster_path=None, poster_cached=False)
                    .execution_options(synchronize_session=False)
                )

        gone = [row.id for item_id, row in existing.items() if item_id not in incoming]
        for start in range(0, len(gone), 900):
            await session.execute(
                delete(VodItem).where(VodItem.id.in_(gone[start:start + 900])).execution_options(synchronize_session=False)
            )
        return len(new_rows), len(changed_rows), len(gone)

    async def process_queue(self) -> None:
        """Background loop: sync each active account when its copy is older than the interval."""
        self._loop_running = True
        while self._loop_running:
            try:
                async with async_session_maker() as session:
                    settings = await get_library_settings(session)
                    if settings.enabled:
                        hours = max(1, int(settings.sync_interval_hours or 24))
                        accounts = (
                            await session.execute(select(XtreamAccount).where(XtreamAccount.is_active.is_(True)))
                        ).scalars().all()
                        states = {
                            s.account_id: s
                            for s in (await session.execute(select(VodSyncState))).scalars().all()
                        }
                        due = [
                            a.id for a in accounts
                            if a.vod_available is not False and (
                                a.id not in states or states[a.id].last_sync_at is None
                                or datetime.utcnow() - states[a.id].last_sync_at >= timedelta(hours=hours)
                            )
                        ]
                    else:
                        due = []
                for account_id in due:
                    await self._sync_logged(account_id)
            except asyncio.CancelledError:
                break
            except Exception:  # noqa: BLE001
                logger.exception("On Demand library sync loop error")
            await asyncio.sleep(300)


library_sync = LibrarySync()
