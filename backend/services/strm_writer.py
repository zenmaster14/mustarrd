"""Write ``.strm`` files for On Demand movies and episodes instead of downloading them.

A ``.strm`` file is a one-line text file holding a stream URL. Jellyfin, Emby,
Kodi (and Plex via plugins) treat it as a playable library item, so a whole
series can be added to a library in seconds without storing any video.

The path is the one a normal download would end in, inside the completed
folder, with the media extension swapped for ``.strm``. So a ``.strm`` and a
later real download of the same item sit side by side under the same name.
"""
import asyncio
import logging
import os
import tempfile
from typing import Optional

from models import Download, AppSettings

logger = logging.getLogger(__name__)


def strm_path_for(download: Download, download_folder: str, completed_folder: str) -> str:
    """Completed-folder path for this item, with a ``.strm`` extension.

    ``download.output_path`` is built under the working (download) folder.
    Keep its relative layout (``Show/Season 01/...``) under the completed
    folder, the same way the download manager moves finished files.
    """
    source = os.path.abspath(download.output_path)
    working = os.path.abspath(download_folder)
    try:
        inside = os.path.commonpath([source, working]) == working
    except ValueError:
        inside = False
    rel = os.path.relpath(source, working) if inside else os.path.basename(source)
    base, _ext = os.path.splitext(rel)
    dest = os.path.abspath(os.path.join(completed_folder, base + ".strm"))
    root = os.path.abspath(completed_folder)
    if os.path.commonpath([dest, root]) != root:
        raise ValueError("Refusing to write .strm outside the completed folder")
    return dest


def write_text_atomic(path: str, content: str) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".strm-", dir=os.path.dirname(path))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(content)
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def write_strm_file(download: Download, download_folder: str, completed_folder: str) -> str:
    """Write one ``.strm`` file and return its path. Overwrites an existing one."""
    url = (download.source_url or "").strip()
    if not url or "\n" in url or "\r" in url:
        raise ValueError("No usable stream URL for .strm file")
    path = strm_path_for(download, download_folder, completed_folder)
    write_text_atomic(path, url + "\n")
    return path


async def write_strm_files(
    downloads: list[Download],
    settings: Optional[AppSettings],
    nfo_texts: Optional[list[Optional[str]]] = None,
    show_nfo: Optional[str] = None,
) -> dict:
    """Write a ``.strm`` for each built (unsaved) download, off the event loop.

    ``nfo_texts`` lines up with ``downloads``: each non-empty entry is written
    as a ``.nfo`` beside that item's ``.strm``. ``show_nfo`` becomes
    ``tvshow.nfo`` in the show folder (the parent of the ``Season NN`` folder).
    NFO files are best-effort; a failure there does not undo the ``.strm``.
    """
    # Imported here so this module stays importable without the manager's deps.
    from services.download_manager import download_manager

    download_folder = download_manager._resolve_download_folder(settings)
    completed_folder = download_manager._resolve_completed_folder(settings)
    nfo_texts = list(nfo_texts or [])

    def _write_all() -> dict:
        # Resolve every path first so one bad item writes nothing.
        for d in downloads:
            strm_path_for(d, download_folder, completed_folder)
        paths = [write_strm_file(d, download_folder, completed_folder) for d in downloads]
        nfo_count = 0
        for path, text in zip(paths, nfo_texts):
            if not text:
                continue
            try:
                write_text_atomic(os.path.splitext(path)[0] + ".nfo", text)
                nfo_count += 1
            except OSError:
                logger.warning("Could not write NFO beside %s", path, exc_info=True)
        if show_nfo and paths:
            season_dir = os.path.dirname(paths[0])
            show_dir = os.path.dirname(season_dir)
            root = os.path.abspath(completed_folder)
            if os.path.basename(season_dir).startswith("Season ") and os.path.abspath(show_dir) != root:
                try:
                    write_text_atomic(os.path.join(show_dir, "tvshow.nfo"), show_nfo)
                    nfo_count += 1
                except OSError:
                    logger.warning("Could not write tvshow.nfo in %s", show_dir, exc_info=True)
        return {"paths": paths, "nfo_count": nfo_count}

    return await asyncio.to_thread(_write_all)


# Backwards-compatible private name.
_write_atomic = write_text_atomic
