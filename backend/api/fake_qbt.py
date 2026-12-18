"""A qBittorrent Web API v2 subset, enough for Sonarr/Radarr's qBittorrent client.

Mounted at ``/qbt/api/v2`` — in Sonarr/Radarr set *URL Base* to ``/qbt``.
Sign-in: any username, the ARR bridge API key as password (or as Sonarr's
newer "API Key" field, sent as a bearer token).
"""
import base64
import hashlib
import hmac
import logging
import time
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse, PlainTextResponse, Response
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from database import get_session
from models import ArrJob, ArrSettings
from services.arr.catalog import get_arr_settings
from services.arr.jobs import (
    STATE_COMPLETED,
    STATE_DOWNLOADING,
    STATE_ERROR,
    arr_jobs,
)

logger = logging.getLogger(__name__)
router = APIRouter()

_API_VERSION = "2.9.3"
_APP_VERSION = "v4.6.7"
_SID_COOKIE = "SID"


def _sid_for(api_key: str) -> str:
    return hmac.new(api_key.encode(), b"mustarrd-qbt-sid", hashlib.sha256).hexdigest()


def _key_matches(given: Optional[str], api_key: str) -> bool:
    return bool(given) and bool(api_key) and hmac.compare_digest(str(given), api_key)


def _authorized(request: Request, settings: ArrSettings) -> bool:
    key = settings.api_key or ""
    auth = request.headers.get("authorization") or ""
    if auth.lower().startswith("bearer ") and _key_matches(auth[7:].strip(), key):
        return True
    if auth.lower().startswith("basic "):
        try:
            _user, _, password = base64.b64decode(auth[6:].strip()).decode("utf-8").partition(":")
        except (ValueError, UnicodeDecodeError):
            password = ""
        if _key_matches(password, key):
            return True
    return _key_matches(request.cookies.get(_SID_COOKIE), _sid_for(key))


async def require_qbt(request: Request, session: AsyncSession = Depends(get_session)) -> ArrSettings:
    settings = await get_arr_settings(session)
    if not settings.enabled or not _authorized(request, settings):
        raise HTTPException(status_code=403, detail="Forbidden")
    return settings


async def _form(request: Request) -> dict:
    try:
        form = await request.form()
    except Exception:  # noqa: BLE001
        return {}
    return {k: v for k, v in form.items()}


# --------------------------------------------------------------------- auth

@router.post("/auth/login")
async def login(request: Request, session: AsyncSession = Depends(get_session)):
    settings = await get_arr_settings(session)
    form = await _form(request)
    if not settings.enabled or not _key_matches(form.get("password"), settings.api_key or ""):
        return PlainTextResponse("Fails.")
    response = PlainTextResponse("Ok.")
    response.set_cookie(_SID_COOKIE, _sid_for(settings.api_key), httponly=True, path="/")
    return response


@router.post("/auth/logout")
async def logout():
    return PlainTextResponse("Ok.")


# ---------------------------------------------------------------------- app

@router.get("/app/webapiVersion")
async def webapi_version(_s: ArrSettings = Depends(require_qbt)):
    return PlainTextResponse(_API_VERSION)


@router.get("/app/version")
async def app_version(_s: ArrSettings = Depends(require_qbt)):
    return PlainTextResponse(_APP_VERSION)


@router.get("/app/buildInfo")
async def build_info(_s: ArrSettings = Depends(require_qbt)):
    return {"qt": "6.4.2", "libtorrent": "2.0.9", "boost": "1.83.0", "openssl": "3.0.13", "bitness": 64}


def _save_root(session_settings: ArrSettings, app_settings) -> str:
    from services.arr.jobs import handoff_root

    return handoff_root(app_settings, session_settings)


@router.get("/app/preferences")
async def preferences(
    settings: ArrSettings = Depends(require_qbt), session: AsyncSession = Depends(get_session)
):
    from models import AppSettings

    app_settings = (await session.execute(select(AppSettings))).scalars().first()
    return {
        "save_path": _save_root(settings, app_settings),
        "temp_path_enabled": False,
        "temp_path": "",
        "create_subfolder_enabled": True,
        "max_ratio_enabled": False,
        "max_ratio": -1,
        "max_seeding_time_enabled": False,
        "max_seeding_time": -1,
        "max_inactive_seeding_time_enabled": False,
        "max_inactive_seeding_time": -1,
        "max_ratio_act": 0,
        "queueing_enabled": False,
        "dht": True,
        "pex": True,
        "lsd": True,
        "web_ui_username": "mustarrd",
    }


@router.post("/app/setPreferences")
async def set_preferences(_s: ArrSettings = Depends(require_qbt)):
    return Response(status_code=200)


# ----------------------------------------------------------------- torrents

def _state(job: ArrJob) -> str:
    if job.state == STATE_COMPLETED:
        return "pausedUP"
    if job.state == STATE_ERROR:
        return "error"
    if job.state == STATE_DOWNLOADING:
        return "downloading"
    return "queuedDL"


def _torrent(job: ArrJob) -> dict:
    added = int(job.created_at.timestamp()) if job.created_at else int(time.time())
    done = int(job.completed_at.timestamp()) if job.completed_at else -1
    progress = 1.0 if job.state == STATE_COMPLETED else max(0.0, min(0.999, float(job.progress or 0)))
    size = int(job.size or 0) or 1
    return {
        "hash": job.hash,
        "name": job.name,
        "size": size,
        "total_size": size,
        "progress": progress,
        "dlspeed": 0,
        "upspeed": 0,
        "eta": 0 if job.state == STATE_COMPLETED else 8640000,
        "state": _state(job),
        "category": job.category,
        "tags": "",
        "save_path": job.save_path,
        "content_path": job.content_path,
        "ratio": 0.0,
        # A ratio limit of 0, already reached, lets Sonarr/Radarr remove the
        # item once imported (when "Remove Completed" is on in the ARR).
        "ratio_limit": 0,
        "seeding_time": 0,
        "seeding_time_limit": -2,
        "inactive_seeding_time_limit": -2,
        "added_on": added,
        "completion_on": done,
        "last_activity": done if done > 0 else added,
        "num_seeds": 0,
        "num_leechs": 0,
        "priority": 0,
        "auto_tmm": False,
        "force_start": False,
        "super_seeding": False,
        "amount_left": 0 if job.state == STATE_COMPLETED else size,
        "downloaded": size if job.state == STATE_COMPLETED else int(size * progress),
        "uploaded": 0,
        "magnet_uri": "",
        "tracker": "",
    }


@router.post("/torrents/add")
async def torrents_add(
    request: Request,
    _s: ArrSettings = Depends(require_qbt),
    session: AsyncSession = Depends(get_session),
):
    form = await _form(request)
    urls = str(form.get("urls") or "")
    category = str(form.get("category") or "")
    added = 0
    for line in urls.replace("\r", "\n").split("\n"):
        line = line.strip()
        if not line:
            continue
        job = await arr_jobs.add(session, line, category)
        if job is None:
            logger.warning("qBittorrent add: not a Mustarrd magnet: %s", line[:120])
            continue
        logger.info("ARR grab: %s (%s, category %s)", job.name, job.mode, category or "-")
        added += 1
    return PlainTextResponse("Ok." if added else "Fails.")


async def _jobs(session: AsyncSession, category: Optional[str] = None, hashes: Optional[str] = None):
    stmt = select(ArrJob).order_by(ArrJob.created_at)
    if category:
        stmt = stmt.where(ArrJob.category == category)
    if hashes and hashes != "all":
        wanted = [h.strip().lower() for h in hashes.split("|") if h.strip()]
        stmt = stmt.where(ArrJob.hash.in_(wanted))
    jobs = list((await session.execute(stmt)).scalars().all())
    await arr_jobs.refresh(session, jobs)
    return jobs


@router.get("/torrents/info")
async def torrents_info(
    category: Optional[str] = None,
    hashes: Optional[str] = None,
    filter: Optional[str] = None,  # noqa: A002 - qBittorrent's parameter name
    _s: ArrSettings = Depends(require_qbt),
    session: AsyncSession = Depends(get_session),
):
    jobs = await _jobs(session, category, hashes)
    if filter == "completed":
        jobs = [j for j in jobs if j.state == STATE_COMPLETED]
    elif filter == "downloading":
        jobs = [j for j in jobs if j.state != STATE_COMPLETED]
    return JSONResponse([_torrent(j) for j in jobs])


@router.get("/torrents/properties")
async def torrents_properties(
    hash: str,  # noqa: A002
    _s: ArrSettings = Depends(require_qbt),
    session: AsyncSession = Depends(get_session),
):
    jobs = await _jobs(session, hashes=hash)
    if not jobs:
        raise HTTPException(status_code=404, detail="Not Found")
    job = jobs[0]
    t = _torrent(job)
    return {
        "hash": job.hash,
        "save_path": job.save_path,
        "seeding_time": 0,
        "share_ratio": 0.0,
        "addition_date": t["added_on"],
        "completion_date": t["completion_on"],
        "creation_date": t["added_on"],
        "total_size": t["size"],
        "total_downloaded": t["downloaded"],
        "total_uploaded": 0,
        "piece_size": 16384,
        "comment": job.error or "",
        "created_by": "Mustarrd",
    }


@router.get("/torrents/files")
async def torrents_files(
    hash: str,  # noqa: A002
    _s: ArrSettings = Depends(require_qbt),
    session: AsyncSession = Depends(get_session),
):
    import os

    jobs = await _jobs(session, hashes=hash)
    if not jobs:
        raise HTTPException(status_code=404, detail="Not Found")
    job = jobs[0]
    files = []
    if os.path.isdir(job.content_path):
        for index, name in enumerate(sorted(os.listdir(job.content_path))):
            path = os.path.join(job.content_path, name)
            files.append({
                "index": index,
                "name": os.path.join(job.name, name),
                "size": os.path.getsize(path) if os.path.isfile(path) else 0,
                "progress": 1.0 if job.state == STATE_COMPLETED else float(job.progress or 0),
                "priority": 1,
                "is_seed": False,
                "piece_range": [0, 0],
                "availability": 1.0,
            })
    return files


@router.post("/torrents/delete")
async def torrents_delete(
    request: Request,
    _s: ArrSettings = Depends(require_qbt),
    session: AsyncSession = Depends(get_session),
):
    form = await _form(request)
    delete_files = str(form.get("deleteFiles") or "false").lower() == "true"
    for info_hash in str(form.get("hashes") or "").split("|"):
        if info_hash.strip():
            await arr_jobs.delete(session, info_hash.strip(), delete_files)
    return Response(status_code=200)


@router.get("/torrents/categories")
async def torrents_categories(
    _s: ArrSettings = Depends(require_qbt), session: AsyncSession = Depends(get_session)
):
    rows = (await session.execute(select(ArrJob.category).distinct())).scalars().all()
    return {c: {"name": c, "savePath": ""} for c in rows if c}


@router.post("/torrents/createCategory")
@router.post("/torrents/setCategory")
@router.post("/torrents/setShareLimits")
@router.post("/torrents/topPrio")
@router.post("/torrents/bottomPrio")
@router.post("/torrents/setForceStart")
@router.post("/torrents/addTags")
@router.post("/torrents/pause")
@router.post("/torrents/resume")
@router.post("/torrents/stop")
@router.post("/torrents/start")
async def torrents_noop(_s: ArrSettings = Depends(require_qbt)):
    return Response(status_code=200)
