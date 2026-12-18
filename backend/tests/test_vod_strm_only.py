"""
VOD ".strm only" mode: write a .strm file per movie/episode instead of downloading.

The .strm lands in the completed folder at the same relative path (and name) a
real download would end at, with a .strm extension, and holds the stream URL.
Nothing is queued, persisted, or disk-space checked.
"""
import os
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from services.strm_writer import strm_path_for, write_strm_file


def _download(output_path, url="http://iptv.example.com/series/u/p/123.mkv"):
    d = MagicMock()
    d.output_path = output_path
    d.source_url = url
    return d


def _auth():
    auth = MagicMock()
    auth.user_id = 1
    auth.provider = "admin_local"
    return auth


class StrmPathTests(unittest.TestCase):
    def test_episode_keeps_show_and_season_folders(self):
        d = _download("/app/downloads/Show/Season 01/S01E01 - Show - Pilot.mkv")
        self.assertEqual(
            strm_path_for(d, "/app/downloads", "/app/completed"),
            "/app/completed/Show/Season 01/S01E01 - Show - Pilot.strm",
        )

    def test_movie_outside_working_folder_uses_basename(self):
        d = _download("/elsewhere/The Matrix (1999).mp4")
        self.assertEqual(
            strm_path_for(d, "/app/downloads", "/app/completed"),
            "/app/completed/The Matrix (1999).strm",
        )

    def test_writes_url_and_overwrites(self):
        with tempfile.TemporaryDirectory() as root:
            work, done = os.path.join(root, "w"), os.path.join(root, "c")
            d = _download(os.path.join(work, "Show", "Season 02", "S02E03 - Show.mp4"))
            path = write_strm_file(d, work, done)
            d.source_url = "http://iptv.example.com/series/u/p/999.mp4"
            path2 = write_strm_file(d, work, done)
            self.assertEqual(path, path2)
            with open(path, encoding="utf-8") as fh:
                self.assertEqual(fh.read(), "http://iptv.example.com/series/u/p/999.mp4\n")
            self.assertEqual(sorted(os.listdir(os.path.dirname(path))), ["S02E03 - Show.strm"])

    def test_rejects_url_with_newline(self):
        with tempfile.TemporaryDirectory() as root:
            d = _download(os.path.join(root, "w", "x.mp4"), url="http://a/1.mp4\nhttp://b")
            with self.assertRaises(ValueError):
                write_strm_file(d, os.path.join(root, "w"), os.path.join(root, "c"))


class StrmEndpointTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.work = os.path.join(self._tmp.name, "downloads")
        self.done = os.path.join(self._tmp.name, "completed")
        self.session = AsyncMock()
        self.session.add = MagicMock()
        result = MagicMock()
        result.scalar_one_or_none.return_value = None
        self.session.execute = AsyncMock(return_value=result)
        self._patches = [
            patch("services.download_manager.download_manager._resolve_download_folder",
                  return_value=self.work),
            patch("services.download_manager.download_manager._resolve_completed_folder",
                  return_value=self.done),
        ]
        for p in self._patches:
            p.start()

    async def asyncTearDown(self):
        for p in self._patches:
            p.stop()
        self._tmp.cleanup()

    async def test_movie_strm_only_writes_file_and_queues_nothing(self):
        from api.vod import download_movie, MovieDownloadRequest

        data = MovieDownloadRequest(account_id=1, vod_id="42", name="Die Hard",
                                    container_extension="mkv", strm_only=True)
        fake = _download(os.path.join(self.work, "Die Hard (1988).mkv"),
                         url="http://iptv.example.com/movie/u/p/42.mkv")
        with patch("api.vod.build_movie_download", new=AsyncMock(return_value=fake)), \
             patch("api.vod.check_disk_space", new=AsyncMock()) as disk, \
             patch("api.vod.download_manager.queue_download", new=AsyncMock()) as queue:
            result = await download_movie(data=data, auth=_auth(), session=self.session)

        self.assertEqual(result, {"strm": True, "count": 1, "nfo_count": 0,
                                  "files": ["Die Hard (1988).strm"]})
        with open(os.path.join(self.done, "Die Hard (1988).strm"), encoding="utf-8") as fh:
            self.assertEqual(fh.read().strip(), "http://iptv.example.com/movie/u/p/42.mkv")
        queue.assert_not_called()
        disk.assert_not_called()

    async def test_series_strm_only_writes_each_episode(self):
        from api.vod import download_series, SeriesDownloadRequest, EpisodeItem

        data = SeriesDownloadRequest(
            account_id=1, series_id="s1", series_name="Show", strm_only=True,
            episodes=[EpisodeItem(id="e1", season=1, episode_num=1),
                      EpisodeItem(id="e2", season=1, episode_num=2)],
        )
        fakes = [
            _download(os.path.join(self.work, "Show", "Season 01", f"S01E0{n} - Show.mkv"),
                      url=f"http://iptv.example.com/series/u/p/e{n}.mkv")
            for n in (1, 2)
        ]
        with patch("api.vod.build_episode_download", new=AsyncMock(side_effect=fakes)), \
             patch("api.vod.check_disk_space", new=AsyncMock()), \
             patch("api.vod.download_manager.enqueue_persisted", new=AsyncMock()) as enqueue:
            result = await download_series(data=data, auth=_auth(), session=self.session)

        self.assertEqual(result["count"], 2)
        season = os.path.join(self.done, "Show", "Season 01")
        self.assertEqual(sorted(os.listdir(season)), ["S01E01 - Show.strm", "S01E02 - Show.strm"])
        self.session.add.assert_not_called()
        enqueue.assert_not_called()

    async def test_movie_strm_with_nfo(self):
        from api.vod import download_movie, MovieDownloadRequest

        data = MovieDownloadRequest(account_id=1, vod_id="42", name="Die Hard",
                                    container_extension="mkv", strm_only=True, write_nfo=True)
        fake = _download(os.path.join(self.work, "Die Hard (1988).mkv"))
        info = {"info": {"name": "Die Hard (1988)", "plot": "A cop & a tower.",
                         "genre": "Action, Thriller", "cast": "Bruce Willis, Alan Rickman",
                         "director": "John McTiernan", "releasedate": "1988-07-15",
                         "rating": "8.2", "tmdb_id": "562", "duration_secs": 7920}}
        with patch("api.vod.build_movie_download", new=AsyncMock(return_value=fake)), \
             patch("api.vod._provider_info", new=AsyncMock(return_value=info)):
            result = await download_movie(data=data, auth=_auth(), session=self.session)

        self.assertEqual(result["nfo_count"], 1)
        nfo = Path(self.done, "Die Hard (1988).nfo").read_text(encoding="utf-8")
        root = ET.fromstring(nfo.split("\n", 1)[1])
        self.assertEqual(root.tag, "movie")
        self.assertEqual(root.findtext("title"), "Die Hard")
        self.assertEqual(root.findtext("year"), "1988")
        self.assertEqual(root.findtext("runtime"), "132")
        self.assertEqual([g.text for g in root.findall("genre")], ["Action", "Thriller"])
        self.assertEqual(root.find("uniqueid").attrib, {"type": "tmdb", "default": "true"})
        self.assertEqual(root.findtext("uniqueid"), "562")
        self.assertEqual(len(root.findall("actor")), 2)

    async def test_series_strm_with_nfo_writes_tvshow_and_episodes(self):
        from api.vod import download_series, SeriesDownloadRequest, EpisodeItem

        data = SeriesDownloadRequest(
            account_id=1, series_id="s1", series_name="Show", strm_only=True, write_nfo=True,
            episodes=[EpisodeItem(id="e1", season=1, episode_num=1, title="Pilot")],
        )
        fake = _download(os.path.join(self.work, "Show", "Season 01", "S01E01 - Show - Pilot.mkv"))
        info = {"info": {"name": "Show", "plot": "Things happen.", "tmdb": "1396"},
                "episodes": {"1": [{"id": "e1", "episode_num": 1, "title": "Pilot",
                                    "info": {"plot": "It begins.", "releasedate": "2008-01-20"}}]}}
        with patch("api.vod.build_episode_download", new=AsyncMock(return_value=fake)), \
             patch("api.vod._provider_info", new=AsyncMock(return_value=info)):
            result = await download_series(data=data, auth=_auth(), session=self.session)

        self.assertEqual(result["nfo_count"], 2)
        show = ET.fromstring(Path(self.done, "Show", "tvshow.nfo").read_text().split("\n", 1)[1])
        self.assertEqual(show.tag, "tvshow")
        self.assertEqual(show.findtext("uniqueid"), "1396")
        ep = ET.fromstring(Path(self.done, "Show", "Season 01", "S01E01 - Show - Pilot.nfo")
                           .read_text().split("\n", 1)[1])
        self.assertEqual((ep.tag, ep.findtext("season"), ep.findtext("episode")),
                         ("episodedetails", "1", "1"))
        self.assertEqual(ep.findtext("plot"), "It begins.")
        self.assertEqual(ep.findtext("aired"), "2008-01-20")

    async def test_nfo_still_written_when_provider_details_fail(self):
        from api.vod import download_movie, MovieDownloadRequest

        data = MovieDownloadRequest(account_id=1, vod_id="42", name="Heat (1995)",
                                    strm_only=True, write_nfo=True)
        fake = _download(os.path.join(self.work, "Heat (1995).mp4"))
        with patch("api.vod.build_movie_download", new=AsyncMock(return_value=fake)), \
             patch("api.vod._provider_info", new=AsyncMock(return_value=None)):
            await download_movie(data=data, auth=_auth(), session=self.session)

        root = ET.fromstring(Path(self.done, "Heat (1995).nfo").read_text().split("\n", 1)[1])
        self.assertEqual((root.findtext("title"), root.findtext("year")), ("Heat", "1995"))


if __name__ == "__main__":
    unittest.main()
