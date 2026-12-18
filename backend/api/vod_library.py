"""v2 On Demand library API: answered from the local copy, never the provider."""
import json
import re
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy import and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from auth import AuthContext, require_admin, require_admin_or_download_user
from database import get_session
from models import (
    AppSettings,
    Download,
    DownloadStatus,
    VodCategory,
    VodItem,
    VodStrmRecord,
    VodSyncState,
    XtreamAccount,
)
from services.poster_art import tmdb_api_key_from
from services.vod_library.fill import library_fill, poster_source, poster_version, vod_poster_cache
from services.vod_library.sync import get_library_settings, library_sync
from services.vod_library.text import fold

router = APIRouter()

KINDS = ("movie", "series")
CHANNEL_NAMES = {"movie": "On Demand Movies", "series": "On Demand Shows"}
PAGE_MAX = 200


def _kind(value: str) -> str:
    if value not in KINDS:
        raise HTTPException(status_code=400, detail="kind must be movie or series")
    return value


async def _state(session: AsyncSession, account_id: int) -> Optional[VodSyncState]:
    return (
        await session.execute(select(VodSyncState).where(VodSyncState.account_id == account_id))
    ).scalars().first()


def _item_json(item: VodItem, downloaded: bool, strm: bool) -> dict:
    try:
        raw = json.loads(item.list_json or "{}")
    except ValueError:
        raw = {}
    poster = f"/api/vod/library/poster/{item.id}?v={poster_version(item)}" if poster_source(item) else None
    data = {
        # The provider's own fields first, so the movie/show popups work unchanged.
        **{k: v for k, v in raw.items() if isinstance(k, str)},
        "library_id": item.id,
        "kind": item.kind,
        "name": item.name,
        "title": item.title,
        "year": item.year,
        "rating": item.rating,
        "category_id": item.category_id,
        "container_extension": item.container_extension,
        "direct_source": item.direct_source,
        "added_at": item.added_at,
        "poster_url": poster,
        "downloaded": downloaded,
        "strm": strm,
    }
    if item.kind == "movie":
        data["stream_id"] = raw.get("stream_id", item.item_id)
        data["stream_icon"] = poster
    else:
        data["series_id"] = raw.get("series_id", item.item_id)
        data["cover"] = poster
    return data


@router.get("/status")
async def library_status(
    account_id: int,
    _auth: AuthContext = Depends(require_admin_or_download_user),
    session: AsyncSession = Depends(get_session),
):
    state = await _state(session, account_id)
    base = (VodItem.account_id == account_id)
    counts = {}
    for label, condition in (
        ("movies", and_(base, VodItem.kind == "movie")),
        ("shows", and_(base, VodItem.kind == "series")),
        ("shows_with_episodes", and_(base, VodItem.kind == "series", VodItem.info_fetched_at.is_not(None))),
        ("movies_with_details", and_(base, VodItem.kind == "movie", VodItem.info_fetched_at.is_not(None))),
        ("tmdb_pending", and_(base, VodItem.tmdb_status == "pending")),
        ("tmdb_matched", and_(base, VodItem.tmdb_status == "matched")),
        ("posters_cached", and_(base, VodItem.poster_cached.is_(True))),
    ):
        counts[label] = int((await session.execute(select(func.count()).where(condition))).scalar() or 0)
    settings = await get_library_settings(session)
    app_settings = (await session.execute(select(AppSettings))).scalars().first()
    return {
        "account_id": account_id,
        "synced": bool(state and state.last_sync_at and not state.last_sync_error) or counts["movies"] + counts["shows"] > 0,
        "syncing": library_sync.is_running(account_id),
        "last_sync_at": state.last_sync_at.isoformat() + "Z" if state and state.last_sync_at else None,
        "last_sync_error": state.last_sync_error if state else None,
        "last_added": state.last_added if state else 0,
        "last_removed": state.last_removed if state else 0,
        "enabled": settings.enabled,
        "tmdb_key_set": bool(tmdb_api_key_from(app_settings)),
        **counts,
    }


@router.post("/sync")
async def library_sync_now(
    account_id: int,
    _auth: AuthContext = Depends(require_admin),
    session: AsyncSession = Depends(get_session),
):
    if await session.get(XtreamAccount, account_id) is None:
        raise HTTPException(status_code=404, detail="Account not found")
    started = library_sync.start(account_id)
    return {"started": started, "syncing": True}


@router.get("/categories")
async def library_categories(
    account_id: int,
    kind: str,
    _auth: AuthContext = Depends(require_admin_or_download_user),
    session: AsyncSession = Depends(get_session),
):
    kind = _kind(kind)
    counts = dict(
        (await session.execute(
            select(VodItem.category_id, func.count())
            .where(VodItem.account_id == account_id, VodItem.kind == kind)
            .group_by(VodItem.category_id)
        )).all()
    )
    rows = (
        await session.execute(
            select(VodCategory)
            .where(VodCategory.account_id == account_id, VodCategory.kind == kind)
            .order_by(VodCategory.position)
        )
    ).scalars().all()
    return [
        {"category_id": c.category_id, "category_name": c.name, "count": int(counts.get(c.category_id, 0))}
        for c in rows
    ]


@router.get("/items")
async def library_items(
    account_id: int,
    kind: str,
    category_id: Optional[str] = None,
    q: Optional[str] = Query(default=None, max_length=200),
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=120, ge=1, le=PAGE_MAX),
    _auth: AuthContext = Depends(require_admin_or_download_user),
    session: AsyncSession = Depends(get_session),
):
    kind = _kind(kind)
    state = await _state(session, account_id)
    if state is None or state.last_sync_at is None:
        # First visit: build the library now; the page polls until it is ready.
        any_rows = (await session.execute(
            select(VodItem.id).where(VodItem.account_id == account_id).limit(1)
        )).first()
        if any_rows is None:
            if await session.get(XtreamAccount, account_id) is None:
                raise HTTPException(status_code=404, detail="Account not found")
            library_sync.start(account_id)
            return {"items": [], "total": 0, "syncing": True, "ready": False}

    conditions = [VodItem.account_id == account_id, VodItem.kind == kind]
    words = fold(q).split() if q else []
    if words:
        # Search everything in this tab: every category.
        conditions += [VodItem.search_text.like(f"%{w}%") for w in words[:8]]
    elif category_id:
        conditions.append(VodItem.category_id == str(category_id))

    total = int((await session.execute(select(func.count()).where(*conditions))).scalar() or 0)
    order = (VodItem.sort_title, VodItem.year) if words else (VodItem.position,)
    items = (
        await session.execute(select(VodItem).where(*conditions).order_by(*order).offset(offset).limit(limit))
    ).scalars().all()

    ids = [i.item_id for i in items]
    downloaded = set()
    strm = set()
    if ids:
        downloaded = set(
            (await session.execute(
                select(Download.channel_id).where(
                    Download.account_id == account_id,
                    Download.is_vod.is_(True),
                    Download.channel_name == CHANNEL_NAMES[kind],
                    Download.channel_id.in_(ids),
                    Download.status.in_([DownloadStatus.COMPLETED.value, DownloadStatus.INTERRUPTED.value]),
                )
            )).scalars().all()
        )
        strm = set(
            (await session.execute(
                select(VodStrmRecord.item_id).where(
                    VodStrmRecord.account_id == account_id, VodStrmRecord.kind == kind,
                    VodStrmRecord.item_id.in_(ids),
                )
            )).scalars().all()
        )
    # What is on screen gets matched and detailed first.
    library_fill.prioritize_tmdb(i.id for i in items if i.tmdb_status == "pending")

    return {
        "items": [_item_json(i, i.item_id in downloaded, i.item_id in strm) for i in items],
        "total": total,
        "offset": offset,
        "syncing": library_sync.is_running(account_id),
        "ready": True,
    }


@router.get("/poster/{row_id}")
async def library_poster(
    row_id: int,
    _auth: AuthContext = Depends(require_admin_or_download_user),
    session: AsyncSession = Depends(get_session),
):
    item = await session.get(VodItem, row_id)
    url = poster_source(item) if item else None
    if not url:
        raise HTTPException(status_code=404, detail="No poster")
    result = await vod_poster_cache.get_image(url)
    if result is None:
        raise HTTPException(status_code=404, detail="Poster unavailable")
    content, content_type = result
    if not item.poster_cached:
        item.poster_cached = True
        await session.commit()
    return Response(
        content=content,
        media_type=content_type,
        # The URL carries a version, so the browser may keep it for a long time.
        headers={"Cache-Control": "private, max-age=2592000, immutable"},
    )


async def record_strm(session: AsyncSession, account_id: int, kind: str, item_id: str, files: int) -> None:
    """Remember that .strm files exist for a title (for the grid badge)."""
    row = (
        await session.execute(
            select(VodStrmRecord).where(
                VodStrmRecord.account_id == account_id, VodStrmRecord.kind == kind,
                VodStrmRecord.item_id == str(item_id),
            )
        )
    ).scalars().first()
    if row is None:
        session.add(VodStrmRecord(account_id=account_id, kind=kind, item_id=str(item_id), files=files))
    else:
        row.files = max(row.files or 0, files)
    await session.commit()


async def library_item(session: AsyncSession, account_id: int, kind: str, item_id: str) -> Optional[VodItem]:
    return (
        await session.execute(
            select(VodItem).where(
                VodItem.account_id == account_id, VodItem.kind == kind, VodItem.item_id == str(item_id)
            )
        )
    ).scalars().first()


# ------------------------------------------------------------------ settings

class LibrarySettingsUpdate(BaseModel):
    enabled: Optional[bool] = None
    sync_interval_hours: Optional[int] = Field(default=None, ge=1, le=168)
    provider_request_seconds: Optional[int] = Field(default=None, ge=2, le=600)
    fetch_episodes: Optional[bool] = None
    match_tmdb: Optional[bool] = None
    prefetch_posters: Optional[bool] = None


def _settings_dict(s) -> dict:
    return {
        "enabled": s.enabled,
        "sync_interval_hours": s.sync_interval_hours,
        "provider_request_seconds": s.provider_request_seconds,
        "fetch_episodes": s.fetch_episodes,
        "match_tmdb": s.match_tmdb,
        "prefetch_posters": s.prefetch_posters,
    }


@router.get("/settings")
async def get_library_settings_api(
    _auth: AuthContext = Depends(require_admin), session: AsyncSession = Depends(get_session)
):
    return _settings_dict(await get_library_settings(session))


@router.put("/settings")
async def update_library_settings_api(
    data: LibrarySettingsUpdate,
    _auth: AuthContext = Depends(require_admin),
    session: AsyncSession = Depends(get_session),
):
    settings = await get_library_settings(session)
    for field, value in data.model_dump(exclude_none=True).items():
        setattr(settings, field, value)
    await session.commit()
    library_fill.wake()
    return _settings_dict(settings)
