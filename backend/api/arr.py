"""Admin API for the ARR bridge settings page."""
import asyncio
import secrets
from typing import Optional

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from auth import AuthContext, require_admin
from database import get_session
from models import AppSettings, ArrJob, VodCatalogItem
from services.arr.catalog import catalog_service, get_arr_settings
from services.arr.jobs import handoff_root, safe_subfolder

router = APIRouter()

QUALITY_LABELS = ("2160p", "1080p", "720p", "480p")
SOURCE_LABELS = ("WEB-DL", "WEBRip", "HDTV", "BluRay")


class ArrSettingsUpdate(BaseModel):
    enabled: Optional[bool] = None
    handoff_subfolder: Optional[str] = Field(default=None, max_length=255)
    quality_label: Optional[str] = None
    source_label: Optional[str] = None
    write_nfo: Optional[bool] = None
    catalog_refresh_hours: Optional[int] = Field(default=None, ge=1, le=168)


async def _payload(session: AsyncSession, request: Request) -> dict:
    settings = await get_arr_settings(session)
    app_settings = (await session.execute(select(AppSettings))).scalars().first()
    counts = dict(
        (kind, count)
        for kind, count in (
            await session.execute(select(VodCatalogItem.kind, func.count()).group_by(VodCatalogItem.kind))
        ).all()
    )
    jobs = (await session.execute(select(ArrJob).order_by(ArrJob.created_at.desc()).limit(25))).scalars().all()
    base = str(request.base_url).rstrip("/")
    data = settings.to_dict()
    data.update(
        {
            "handoff_path": handoff_root(app_settings, settings),
            "tmdb_key_set": bool(getattr(app_settings, "tmdb_api_key_encrypted", None)),
            "catalog_movies": int(counts.get("movie", 0)),
            "catalog_series": int(counts.get("series", 0)),
            "torznab_url": f"{base}/torznab",
            "qbt_host": request.url.hostname,
            "qbt_port": request.url.port or (443 if request.url.scheme == "https" else 80),
            "qbt_url_base": "/qbt",
            "quality_options": list(QUALITY_LABELS),
            "source_options": list(SOURCE_LABELS),
            "jobs": [
                {
                    "name": j.name,
                    "mode": j.mode,
                    "category": j.category,
                    "state": j.state,
                    "progress": j.progress,
                    "error": j.error,
                    "created_at": j.created_at.isoformat() + "Z" if j.created_at else None,
                }
                for j in jobs
            ],
        }
    )
    return data


@router.get("/settings")
async def get_settings(
    request: Request,
    _auth: AuthContext = Depends(require_admin),
    session: AsyncSession = Depends(get_session),
):
    return await _payload(session, request)


@router.put("/settings")
async def update_settings(
    data: ArrSettingsUpdate,
    request: Request,
    _auth: AuthContext = Depends(require_admin),
    session: AsyncSession = Depends(get_session),
):
    settings = await get_arr_settings(session)
    if data.enabled is not None:
        settings.enabled = data.enabled
    if data.handoff_subfolder is not None:
        settings.handoff_subfolder = safe_subfolder(data.handoff_subfolder)
    if data.quality_label in QUALITY_LABELS:
        settings.quality_label = data.quality_label
    if data.source_label in SOURCE_LABELS:
        settings.source_label = data.source_label
    if data.write_nfo is not None:
        settings.write_nfo = data.write_nfo
    if data.catalog_refresh_hours is not None:
        settings.catalog_refresh_hours = data.catalog_refresh_hours
    await session.commit()
    return await _payload(session, request)


@router.post("/regenerate-key")
async def regenerate_key(
    request: Request,
    _auth: AuthContext = Depends(require_admin),
    session: AsyncSession = Depends(get_session),
):
    settings = await get_arr_settings(session)
    settings.api_key = secrets.token_hex(16)
    await session.commit()
    return await _payload(session, request)


@router.post("/refresh-catalog")
async def refresh_catalog(_auth: AuthContext = Depends(require_admin)):
    asyncio.create_task(catalog_service.refresh_all())
    return {"started": True}
