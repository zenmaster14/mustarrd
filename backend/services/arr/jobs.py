"""Jobs behind the fake qBittorrent: turn a grabbed release into .strm or real files.

Layout, as Sonarr/Radarr see it through the qBittorrent API::

    save_path    = <completed>/<handoff subfolder>
    content_path = <completed>/<handoff subfolder>/<release name>/
                     <release name>.strm   (+ .nfo)          movie / episode
                     <Show>.S01E01....strm (+ .nfo) ...      season pack

``strm`` jobs finish in a second. ``file`` jobs queue ordinary Mustarrd VOD
downloads whose output path is ``<download>/<subfolder>/<release name>/...``;
the download manager moves finished files into the completed folder keeping
that relative path, which puts them exactly at ``content_path``.
"""
import asyncio
import json
import logging
import os
import re
import shutil
from datetime import datetime
from typing import Dict, List, Optional, Set

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from database import async_session_maker
from models import AppSettings, ArrJob, ArrSettings, Download, DownloadStatus
from services import vod_nfo
from services.arr import naming
from services.arr.catalog import catalog_service, client_for, get_arr_settings
from services.strm_writer import write_text_atomic
from services.vod_service import build_episode_download, build_movie_download

logger = logging.getLogger(__name__)

STATE_QUEUED = "queued"
STATE_DOWNLOADING = "downloading"
STATE_COMPLETED = "completed"
STATE_ERROR = "error"

_FILE_WORDS = {"file", "files", "download", "downloads", "dl", "real"}


def mode_for_category(category: Optional[str]) -> str:
    """Categories containing the word "file" (or "download") get real files.

    ``sonarr-file``, ``radarr_download`` → real files. Anything else → .strm.
    """
    words = set(re.split(r"[^a-z0-9]+", (category or "").lower()))
    return "file" if words & _FILE_WORDS else "strm"


def safe_name(name: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._ -]+", "", name or "").strip(" .")
    return cleaned[:200] or "mustarrd"


def safe_subfolder(value: Optional[str]) -> str:
    parts = [safe_name(p) for p in re.split(r"[\\/]+", value or "") if p.strip(" .")]
    return os.path.join(*parts) if parts else "arr"


def handoff_root(app_settings: Optional[AppSettings], arr: ArrSettings) -> str:
    from services.download_manager import download_manager

    return os.path.join(
        download_manager._resolve_completed_folder(app_settings), safe_subfolder(arr.handoff_subfolder)
    )


def working_root(app_settings: Optional[AppSettings], arr: ArrSettings) -> str:
    from services.download_manager import download_manager

    return os.path.join(
        download_manager._resolve_download_folder(app_settings), safe_subfolder(arr.handoff_subfolder)
    )


def _ext(value: Optional[str]) -> str:
    cleaned = (value or "").strip().lstrip(".").lower()
    return cleaned if re.fullmatch(r"[a-z0-9]{1,8}", cleaned) else "mp4"


class ArrJobService:
    def __init__(self) -> None:
        self._active: Set[int] = set()

    # ------------------------------------------------------------- creation

    async def add(self, session: AsyncSession, magnet: str, category: str) -> Optional[ArrJob]:
        decoded = naming.decode_magnet(magnet)
        if not decoded:
            return None
        info_hash, payload = decoded
        existing = (await session.execute(select(ArrJob).where(ArrJob.hash == info_hash))).scalars().first()
        if existing is not None:
            if existing.state == STATE_ERROR:
                existing.state, existing.error, existing.progress = STATE_QUEUED, None, 0.0
                existing.category = category or existing.category
                existing.mode = mode_for_category(existing.category)
                await session.commit()
                self.start(existing.id)
            return existing

        arr = await get_arr_settings(session)
        app_settings = (await session.execute(select(AppSettings))).scalars().first()
        root = handoff_root(app_settings, arr)
        name = safe_name(payload.get("rn") or info_hash)
        job = ArrJob(
            hash=info_hash,
            name=name,
            category=category or "",
            mode=mode_for_category(category),
            payload_json=json.dumps(payload),
            save_path=root,
            content_path=os.path.join(root, name),
            state=STATE_QUEUED,
            size=0,
        )
        session.add(job)
        await session.commit()
        await session.refresh(job)
        self.start(job.id)
        return job

    def start(self, job_id: int) -> None:
        if job_id in self._active:
            return
        self._active.add(job_id)
        asyncio.create_task(self._run(job_id))

    async def _run(self, job_id: int) -> None:
        try:
            async with async_session_maker() as session:
                job = await session.get(ArrJob, job_id)
                if job is None or job.state not in (STATE_QUEUED,):
                    return
                try:
                    await self._process(session, job)
                except Exception as exc:  # noqa: BLE001 - surface to Sonarr as an error state
                    logger.exception("ARR job %s failed", job.name)
                    job.state = STATE_ERROR
                    job.error = (str(getattr(exc, "detail", "") or exc) or exc.__class__.__name__)[:1000]
                    await session.commit()
        finally:
            self._active.discard(job_id)

    # ----------------------------------------------------------- processing

    async def _process(self, session: AsyncSession, job: ArrJob) -> None:
        payload = json.loads(job.payload_json)
        arr = await get_arr_settings(session)
        items = await self._build_items(session, payload, job)
        if not items:
            raise ValueError("The provider no longer lists this title")
        if job.mode == "file":
            await self._queue_files(session, job, arr, items)
        else:
            await self._write_strms(session, job, arr, payload, items)

    async def _build_items(self, session: AsyncSession, payload: dict, job: ArrJob) -> List[dict]:
        """[{download: Download (unsaved), file_base: str, nfo: callable-args}]"""
        kind = payload.get("k")
        account_id = int(payload["a"])
        title = payload.get("t") or job.name
        if kind == "movie":
            download = await build_movie_download(
                session, account_id=account_id, vod_id=str(payload["id"]), title=title,
                container_extension=payload.get("x"),
                release_date=str(payload["y"]) if payload.get("y") else None,
                request_source="arr",
            )
            return [{"download": download, "base": job.name, "ext": _ext(payload.get("x")),
                     "nfo": ("movie", payload)}]

        if kind == "episode":
            download = await build_episode_download(
                session, account_id=account_id, series_id=str(payload["sid"]), show_name=title,
                episode_id=str(payload["id"]), season=int(payload["s"]), episode_num=int(payload["e"]),
                episode_title=payload.get("et"), container_extension=payload.get("x"),
                request_source="arr",
            )
            return [{"download": download, "base": job.name, "ext": _ext(payload.get("x")),
                     "nfo": ("episode", payload)}]

        if kind == "season":
            details = await catalog_service.series_details(session, account_id, str(payload["sid"]), fresh=True)
            if not details:
                return []
            arr = await get_arr_settings(session)
            items = []
            for ep in details.season(int(payload["s"])):
                download = await build_episode_download(
                    session, account_id=account_id, series_id=str(payload["sid"]), show_name=title,
                    episode_id=ep.id, season=ep.season, episode_num=ep.episode,
                    episode_title=ep.title or None, container_extension=ep.container_extension,
                    direct_source=ep.direct_source,
                    duration_minutes=int(ep.minutes) if ep.minutes else None,
                    request_source="arr",
                )
                base = naming.episode_release_name(
                    title, ep.season, ep.episode, arr.quality_label or "1080p", arr.source_label or "WEB-DL"
                )
                ep_payload = {"a": account_id, "sid": payload["sid"], "id": ep.id, "s": ep.season,
                              "e": ep.episode, "t": title, "et": ep.title}
                items.append({"download": download, "base": safe_name(base),
                              "ext": _ext(ep.container_extension), "nfo": ("episode", ep_payload)})
            return items
        raise ValueError(f"Unknown release kind: {kind}")

    async def _nfo_text(self, session: AsyncSession, kind: str, payload: dict) -> Optional[str]:
        try:
            if kind == "movie":
                from models import XtreamAccount

                account = await session.get(XtreamAccount, int(payload["a"]))
                info = None
                if account is not None:
                    client = await client_for(session, account)
                    try:
                        info = await client.get_vod_info(str(payload["id"]))
                    finally:
                        await client.close()
                year = str(payload["y"]) if payload.get("y") else None
                return vod_nfo.movie_nfo(info, payload.get("t") or "", year)
            details = await catalog_service.series_details(session, int(payload["a"]), str(payload["sid"]))
            return vod_nfo.episode_nfo(
                details.raw if details else None, str(payload["id"]), payload.get("t") or "",
                int(payload["s"]), int(payload["e"]), payload.get("et"),
            )
        except Exception:  # noqa: BLE001 - an NFO is a nicety
            logger.warning("ARR NFO failed for %s", payload, exc_info=True)
            return None

    async def _write_strms(self, session, job, arr: ArrSettings, payload: dict, items: List[dict]) -> None:
        folder = job.content_path
        writes = []
        for item in items:
            url = (item["download"].source_url or "").strip()
            if not url or "\n" in url:
                raise ValueError("No usable stream URL")
            nfo = await self._nfo_text(session, *item["nfo"]) if arr.write_nfo else None
            writes.append((os.path.join(folder, item["base"] + ".strm"), url + "\n", nfo))

        def _write() -> int:
            total = 0
            for path, text, nfo in writes:
                write_text_atomic(path, text)
                total += len(text)
                if nfo:
                    write_text_atomic(os.path.splitext(path)[0] + ".nfo", nfo)
            return total

        job.size = await asyncio.to_thread(_write)
        job.state = STATE_COMPLETED
        job.progress = 1.0
        job.completed_at = datetime.utcnow()
        await session.commit()

    async def _queue_files(self, session, job, arr: ArrSettings, items: List[dict]) -> None:
        from services.disk_space import check_disk_space
        from services.download_manager import download_manager

        app_settings = (await session.execute(select(AppSettings))).scalars().first()
        work = os.path.join(working_root(app_settings, arr), job.name)
        downloads: List[Download] = []
        for item in items:
            download = item["download"]
            download.output_path = os.path.join(work, f"{item['base']}.{item['ext']}")
            downloads.append(download)
        await check_disk_space(session)
        conflicts = await download_manager.find_active_output_conflicts(session, [d.output_path for d in downloads])
        if conflicts:
            raise ValueError("Mustarrd is already downloading this release")
        for download in downloads:
            session.add(download)
        job.state = STATE_DOWNLOADING
        await session.commit()
        job.download_ids_json = json.dumps([d.id for d in downloads])
        await session.commit()
        for download in downloads:
            await download_manager.enqueue_persisted(download)

    # --------------------------------------------------------------- status

    async def refresh(self, session: AsyncSession, jobs: List[ArrJob]) -> None:
        """Bring file-mode jobs up to date with their Mustarrd downloads."""
        changed = False
        for job in jobs:
            if job.state == STATE_QUEUED and job.id not in self._active:
                self.start(job.id)
            if job.mode != "file" or job.state != STATE_DOWNLOADING or not job.download_ids_json:
                continue
            ids = json.loads(job.download_ids_json)
            rows = (await session.execute(select(Download).where(Download.id.in_(ids)))).scalars().all()
            if not rows:
                job.state, job.error = STATE_ERROR, "Mustarrd download records are gone"
                changed = True
                continue
            statuses = [r.status for r in rows]
            done = {DownloadStatus.COMPLETED.value, DownloadStatus.INTERRUPTED.value}
            if any(s in (DownloadStatus.FAILED.value, DownloadStatus.CANCELLED.value) for s in statuses):
                bad = next(r for r in rows if r.status in (DownloadStatus.FAILED.value, DownloadStatus.CANCELLED.value))
                job.state, job.error = STATE_ERROR, (bad.error_message or bad.status)[:1000]
            elif all(s in done for s in statuses):
                job.state, job.progress, job.completed_at = STATE_COMPLETED, 1.0, datetime.utcnow()
                job.size = sum(int(r.file_size or r.downloaded_bytes or 0) for r in rows)
            else:
                job.progress = sum(min(100.0, float(r.progress or 0)) for r in rows) / (100.0 * len(rows))
                job.size = sum(int(r.file_size or 0) for r in rows) or job.size
            changed = True
        if changed:
            await session.commit()

    async def delete(self, session: AsyncSession, info_hash: str, delete_files: bool) -> None:
        job = (await session.execute(select(ArrJob).where(ArrJob.hash == info_hash.lower()))).scalars().first()
        if job is None:
            return
        if job.mode == "file" and job.state in (STATE_QUEUED, STATE_DOWNLOADING) and job.download_ids_json:
            from services.download_manager import download_manager

            for download_id in json.loads(job.download_ids_json):
                try:
                    await download_manager.cancel_download(int(download_id))
                except Exception:  # noqa: BLE001
                    logger.warning("Could not cancel download %s", download_id, exc_info=True)
        if delete_files:
            target = os.path.abspath(job.content_path)
            root = os.path.abspath(job.save_path)
            if target != root and os.path.commonpath([target, root]) == root and os.path.isdir(target):
                await asyncio.to_thread(shutil.rmtree, target, True)
        await session.delete(job)
        await session.commit()


arr_jobs = ArrJobService()
