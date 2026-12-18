"""ARR bridge: naming, catalog matching and TMDB resolution."""
import os
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from services.arr import naming
from services.arr.catalog import catalog_row, parse_series_info
from services.arr.jobs import mode_for_category, safe_subfolder
from services.arr.search import ArrSearch, imdb_digits, split_query
from services.arr.tmdb import TmdbResolver, clear_cache
from services.poster_lookup import FakeJsonClient, TMDB_API_BASE


class NamingTests(unittest.TestCase):
    def test_provider_names(self):
        cases = {
            "|EN| The Matrix (1999)": ("The Matrix", 1999),
            "EN - Breaking Bad": ("Breaking Bad", None),
            "4K-EN - Dune: Part Two (2024)": ("Dune: Part Two", 2024),
            "X-Men: Apocalypse": ("X-Men: Apocalypse", None),
            "NF - Stranger Things [MULTI-SUB]": ("Stranger Things", None),
            "Se7en - 1995": ("Se7en", 1995),
            "24": ("24", None),
        }
        for raw, expected in cases.items():
            self.assertEqual(naming.split_provider_name(raw), expected, raw)

    def test_clean_title(self):
        self.assertEqual(naming.clean_title("The Lord of the Rings & Friends"), "lord of the rings and friends")
        self.assertEqual(naming.clean_title("Amélie"), "amelie")

    def test_release_names_parse_cleanly(self):
        self.assertEqual(
            naming.episode_release_name("Grey's Anatomy", 3, 7, "720p", "WEB-DL"),
            "Grey.s.Anatomy.S03E07.720p.WEB-DL.x264-MUSTARRD",
        )
        self.assertEqual(
            naming.movie_release_name("Dune: Part Two", 2024, "2160p", "WEB-DL"),
            "Dune.Part.Two.2024.2160p.WEB-DL.x264-MUSTARRD",
        )
        self.assertEqual(naming.season_release_name("Show", 1, "1080p", "HDTV"), "Show.S01.1080p.HDTV.x264-MUSTARRD")

    def test_magnet_round_trip(self):
        payload = {"k": "movie", "a": 1, "id": "42", "rn": "Heat.1995"}
        info_hash, magnet = naming.encode_payload(payload)
        self.assertEqual(len(info_hash), 40)
        self.assertIn("&tr=", magnet)
        self.assertEqual(naming.decode_magnet(magnet), (info_hash, payload))
        self.assertIsNone(naming.decode_magnet("magnet:?xt=urn:btih:" + "a" * 40))

    def test_sizes_scale_with_quality_and_runtime(self):
        self.assertGreater(naming.fake_size("2160p", 60), naming.fake_size("1080p", 60))
        self.assertGreater(naming.fake_size("1080p", 120), naming.fake_size("1080p", 60))

    def test_query_year(self):
        self.assertEqual(split_query("Heat 1995"), ("Heat", 1995))
        self.assertEqual(split_query("Blade Runner 2049"), ("Blade Runner", 2049))
        self.assertEqual(split_query("2012"), ("2012", None))
        self.assertEqual(imdb_digits("tt0133093"), "133093")


class CategoryTests(unittest.TestCase):
    def test_file_categories(self):
        for category in ("sonarr-file", "radarr_download", "tv-files", "DL"):
            self.assertEqual(mode_for_category(category), "file", category)
        for category in ("tv-sonarr", "radarr", "", "profile"):
            self.assertEqual(mode_for_category(category), "strm", category)

    def test_subfolder_cannot_escape(self):
        self.assertEqual(safe_subfolder("../../etc"), "etc")
        self.assertEqual(safe_subfolder(""), "arr")
        self.assertEqual(safe_subfolder("arr/tv"), os.path.join("arr", "tv"))


class CatalogParsingTests(unittest.TestCase):
    def test_catalog_row(self):
        row = catalog_row(1, "movie", {"stream_id": 5, "name": "EN - Heat (1995)", "tmdb_id": "949",
                                       "container_extension": "mkv", "added": "1600000000"})
        self.assertEqual((row["clean_title"], row["year"], row["tmdb_id"], row["item_id"]), ("heat", 1995, 949, "5"))
        self.assertIsNone(catalog_row(1, "movie", {"name": "No id"}))
        self.assertIsNone(catalog_row(1, "series", {"series_id": 3, "name": "X", "tmdb": "0"})["tmdb_id"])

    def test_series_info_variants(self):
        details = parse_series_info(1, "9", {
            "info": {"episode_run_time": "42"},
            "episodes": {
                "1": [{"id": 1, "episode_num": "1", "title": "A", "info": {"duration": "00:44:00"}}],
                "2": [{"id": 2, "episode_num": 3, "season": 2}, {"id": 3, "episode_num": 0}],
            },
        })
        self.assertEqual([(e.season, e.episode) for e in details.episodes], [(1, 1), (2, 3)])
        self.assertEqual(details.find(1, 1).minutes, 44)
        self.assertEqual(details.runtime_minutes, 42)


class TmdbResolutionTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        clear_cache()

    async def test_tvdb_to_tmdb_then_title_match(self):
        """Sonarr sends only a TVDB id and the provider has no TMDB ids: resolve the
        TVDB id through TMDB, then match the catalog by TMDB's title."""
        http = FakeJsonClient({
            (f"{TMDB_API_BASE}/find/81189", (("api_key", "k"), ("external_source", "tvdb_id"))):
                (200, {"tv_results": [{"id": 1396, "name": "Breaking Bad", "first_air_date": "2008-01-20"}]}),
        })
        resolver = TmdbResolver("k", http)
        catalog = MagicMock()
        row = MagicMock(account_id=1, item_id="7", tmdb_id=None, added_at=0)
        row.name = "EN - Breaking Bad"
        catalog.find = AsyncMock(return_value=[row])
        details = parse_series_info(1, "7", {"episodes": {"1": [{"id": "70", "episode_num": 1}]}})
        catalog.series_details = AsyncMock(return_value=details)
        settings = MagicMock(quality_label="1080p", source_label="WEB-DL")

        search = ArrSearch(MagicMock(), settings, resolver, catalog)
        releases = await search.tv(tvdbid="81189", season="1", ep="1")

        catalog.find.assert_awaited_once()
        _session, kind, ids, titles = catalog.find.await_args.args[:4]
        self.assertEqual((kind, ids, titles[0]), ("series", [1396], "Breaking Bad"))
        self.assertEqual([r.title for r in releases], ["Breaking.Bad.S01E01.1080p.WEB-DL.x264-MUSTARRD"])
        self.assertEqual(releases[0].ids, {"tvdbid": "81189", "tmdbid": "1396"})

    async def test_unresolvable_id_without_key_returns_nothing(self):
        catalog = MagicMock()
        catalog.find = AsyncMock(return_value=[])
        search = ArrSearch(MagicMock(), MagicMock(quality_label="1080p", source_label="WEB-DL"),
                           TmdbResolver(None), catalog)
        self.assertEqual(await search.tv(tvdbid="81189", season="1", ep="1"), [])
        self.assertEqual(await search.movies(imdbid="tt0133093"), [])
        catalog.find.assert_not_awaited()

    async def test_bearer_token_keys(self):
        http = FakeJsonClient({f"{TMDB_API_BASE}/movie/603": (200, {"id": 603, "title": "The Matrix",
                                                                     "release_date": "1999-03-30"})})
        title = await TmdbResolver("eyJ" + "x" * 80, http).details(603, "movie")
        self.assertEqual((title.title, title.year), ("The Matrix", 1999))
        self.assertTrue(http.calls[0][2]["Authorization"].startswith("Bearer "))


class EndToEndTests(unittest.TestCase):
    """Runs a real Mustarrd server against a fake provider, speaking to it the way
    Sonarr/Radarr do (Torznab + qBittorrent v2). Separate process: the data root
    is read from the environment at import time."""

    def test_sonarr_radarr_flow(self):
        harness = BACKEND_ROOT / "tests" / "arr_e2e_harness.py"
        result = subprocess.run(
            [sys.executable, str(harness)], cwd=str(BACKEND_ROOT),
            capture_output=True, text=True, timeout=300,
        )
        checks = [line for line in result.stdout.splitlines() if line.startswith(("ok", "FAIL", "ALL"))]
        self.assertIn("ALL CHECKS PASSED", result.stdout, "\n".join(checks) + "\n" + result.stderr[-3000:])


if __name__ == "__main__":
    unittest.main()
