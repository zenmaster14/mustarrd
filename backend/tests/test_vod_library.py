"""v2 On Demand library: title parsing, list sync values, TMDB matching, end to end."""
import subprocess
import sys
import unittest
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from services.poster_lookup import FakeJsonClient, TMDB_API_BASE
from services.vod_library.fill import VodTmdb, poster_source, poster_version
from services.vod_library.sync import item_values
from services.vod_library.text import fold, same_title, sort_key, split_provider_name


class TextTests(unittest.TestCase):
    def test_provider_names(self):
        self.assertEqual(split_provider_name("|EN| The Matrix (1999)"), ("The Matrix", 1999))
        self.assertEqual(split_provider_name("4K-EN - Dune: Part Two (2024)"), ("Dune: Part Two", 2024))
        self.assertEqual(split_provider_name("X-Men: Apocalypse"), ("X-Men: Apocalypse", None))
        self.assertEqual(split_provider_name("24"), ("24", None))

    def test_keys(self):
        self.assertEqual(sort_key("The Office"), "office")
        self.assertEqual(fold("Amélie & Co."), "amelie and co")
        self.assertTrue(same_title("Amélie", "amelie"))
        self.assertFalse(same_title("Heat", "Heat 2"))


class ItemValueTests(unittest.TestCase):
    def test_movie_entry(self):
        v = item_values(1, "movie", 4, {
            "stream_id": 7, "name": "EN - Heat (1995)", "stream_icon": "http://img/heat.jpg", "rating": "7.8",
            "category_id": 11, "tmdb_id": "949", "added": "1600000000", "container_extension": "mkv",
        })
        self.assertEqual((v["item_id"], v["title"], v["year"], v["category_id"], v["position"]), ("7", "Heat", 1995, "11", 4))
        self.assertEqual((v["provider_tmdb_id"], v["rating"], v["provider_image"]), (949, 7.8, "http://img/heat.jpg"))
        self.assertIn("heat", v["search_text"])

    def test_series_entry_and_bad_values(self):
        v = item_values(1, "series", 0, {"series_id": 3, "name": 24, "cover": "not a url", "rating": "",
                                         "category_ids": [5, 6], "last_modified": "1700000000", "releaseDate": "2001-11-06"})
        self.assertEqual((v["title"], v["year"], v["category_id"], v["provider_image"], v["rating"]),
                         ("24", 2001, "5", None, None))
        self.assertEqual(v["modified_at"], 1700000000)
        self.assertIsNone(item_values(1, "movie", 0, {"name": "no id"}))
        self.assertIsNone(item_values(1, "movie", 0, "garbage"))


class PosterTests(unittest.TestCase):
    def test_source_and_version(self):
        class Item:
            tmdb_poster_path = None
            provider_image = "http://p/x.jpg"

        item = Item()
        self.assertEqual(poster_source(item), "http://p/x.jpg")
        before = poster_version(item)
        item.tmdb_poster_path = "/abc.jpg"
        self.assertTrue(poster_source(item).endswith("/w342/abc.jpg"))
        self.assertNotEqual(poster_version(item), before, "a new source busts the browser cache")
        self.assertEqual(poster_version(item), poster_version(item), "stable across calls and restarts")


class TmdbMatchTests(unittest.IsolatedAsyncioTestCase):
    async def test_provider_id_first(self):
        http = FakeJsonClient({f"{TMDB_API_BASE}/movie/603": (200, {"id": 603, "poster_path": "/m.jpg"})})
        self.assertEqual(await VodTmdb("k", http).match("movie", "The Matrix", 1999, 603), (603, "/m.jpg"))

    async def test_search_respects_title_and_year(self):
        http = FakeJsonClient({
            (f"{TMDB_API_BASE}/search/movie", (("api_key", "k"), ("query", "Heat"), ("year", "1995"))): (200, {"results": [
                {"id": 1, "title": "Heat Wave", "release_date": "1995-01-01", "poster_path": "/no.jpg"},
                {"id": 2, "title": "Heat", "release_date": "1986-01-01", "poster_path": "/old.jpg"},
                {"id": 949, "title": "Heat", "release_date": "1995-12-15", "poster_path": "/heat.jpg"},
            ]}),
        })
        self.assertEqual(await VodTmdb("k", http).match("movie", "Heat", 1995, None), (949, "/heat.jpg"))

    async def test_no_confident_match_is_none(self):
        http = FakeJsonClient({
            (f"{TMDB_API_BASE}/search/tv", (("api_key", "k"), ("query", "Obscure Show"))): (200, {"results": [
                {"id": 5, "name": "A Different Show", "first_air_date": "2001-01-01"}]}),
        })
        self.assertIsNone(await VodTmdb("k", http).match("series", "Obscure Show", None, None))

    async def test_outage_raises_so_item_is_retried(self):
        http = FakeJsonClient({})  # everything 404s except: make search fail with 503
        http.routes[(f"{TMDB_API_BASE}/search/movie", (("api_key", "k"), ("query", "X")))] = (503, None)
        with self.assertRaises(RuntimeError):
            await VodTmdb("k", http).match("movie", "X", None, None)


class LibraryEndToEndTests(unittest.TestCase):
    """Real Mustarrd server + fake provider + fake TMDB, driven through the HTTP API."""

    def test_library_flow(self):
        harness = BACKEND_ROOT / "tests" / "library_e2e_harness.py"
        result = subprocess.run([sys.executable, str(harness)], cwd=str(BACKEND_ROOT),
                                capture_output=True, text=True, timeout=300)
        checks = [line for line in result.stdout.splitlines() if line.startswith(("ok", "FAIL", "ALL"))]
        self.assertIn("ALL CHECKS PASSED", result.stdout, "\n".join(checks) + "\n" + result.stderr[-3000:])


if __name__ == "__main__":
    unittest.main()
