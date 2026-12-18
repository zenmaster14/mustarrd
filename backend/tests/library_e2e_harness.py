"""End-to-end harness for the v2 On Demand library (run by test_vod_library.py).

Real Mustarrd server (uvicorn, temporary data root) + fake Xtream provider +
fake TMDB (API and image CDN). Signs in as admin through the normal setup
flow, then drives the library through its HTTP API the way the browser does.
"""
import asyncio
import http.cookiejar
import json
import os
import shutil
import socket
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

DATA_ROOT = tempfile.mkdtemp(prefix="mustarrd-library-e2e-")
os.environ["CATCHUP_DATA_ROOT"] = DATA_ROOT
os.environ.pop("CATCHUP_DOCKER", None)
os.environ.setdefault("CATCHUP_SESSION_SECRET", "e2e-secret")
BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))
os.chdir(BACKEND)

CALLS = {}
TMDB_CALLS = []
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def check(condition, message):
    if not condition:
        print(f"FAIL: {message}", flush=True)
        sys.exit(1)
    print(f"ok   {message}", flush=True)


def wait_until(predicate, seconds=60, every=0.3):
    deadline = time.time() + seconds
    while time.time() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(every)
    return predicate()


MOVIES = [
    {"stream_id": 101, "name": "|EN| The Matrix (1999)", "tmdb": "603", "category_id": "10",
     "container_extension": "mkv", "added": "1700000000", "stream_icon": "PROVIDER/matrix.jpg", "rating": "8.7"},
    {"stream_id": 102, "name": "EN - Heat (1995)", "category_id": "11", "container_extension": "mp4",
     "added": "1600000000", "stream_icon": "PROVIDER/heat.jpg"},
    {"stream_id": 103, "name": "EN - 1917 (2019)", "category_id": "11", "container_extension": "mkv",
     "added": "1650000000"},
]
SERIES = [
    {"series_id": "7", "name": "EN - Breaking Bad", "tmdb": "1396", "category_id": "20",
     "last_modified": "1700000100", "cover": "PROVIDER/bb.jpg"},
    {"series_id": "8", "name": "EN - 24", "category_id": "20", "last_modified": "1700000200"},
]


def start_provider(port, provider):
    from aiohttp import web

    def series_info(sid):
        return {"info": {"name": f"Show {sid}", "plot": "Plot."},
                "episodes": {"1": [{"id": f"{sid}01", "episode_num": 1, "season": 1, "title": "One",
                                    "container_extension": "mkv"}]}}

    async def player_api(request):
        action = request.query.get("action", "")
        CALLS[action] = CALLS.get(action, 0) + 1
        fix = lambda items: json.loads(json.dumps(items).replace("PROVIDER", provider))  # noqa: E731
        if action == "get_vod_categories":
            return web.json_response([{"category_id": "10", "category_name": "Action"},
                                      {"category_id": "11", "category_name": "Drama"}])
        if action == "get_series_categories":
            return web.json_response([{"category_id": "20", "category_name": "TV"}])
        if action == "get_vod_streams":
            return web.json_response(fix(MOVIES))
        if action == "get_series":
            return web.json_response(fix(SERIES))
        if action == "get_series_info":
            return web.json_response(series_info(request.query.get("series_id")))
        if action == "get_vod_info":
            return web.json_response({"info": {"plot": f"Movie {request.query.get('vod_id')}"}})
        return web.json_response({"user_info": {"auth": 1}})

    async def image(request):
        CALLS["image"] = CALLS.get("image", 0) + 1
        return web.Response(body=PNG, content_type="image/png")

    # Fake TMDB
    async def tmdb(request):
        path = request.match_info["path"]
        TMDB_CALLS.append((path, dict(request.query)))
        if request.query.get("api_key") != "tmdbkey":
            return web.json_response({"status_message": "Invalid API key"}, status=401)
        if path == "movie/603":
            return web.json_response({"id": 603, "title": "The Matrix", "poster_path": "/matrix.jpg"})
        if path == "tv/1396":
            return web.json_response({"id": 1396, "name": "Breaking Bad", "poster_path": "/bb.jpg"})
        if path == "search/movie":
            q = request.query.get("query")
            if q == "Heat":
                return web.json_response({"results": [
                    {"id": 1, "title": "Heat", "release_date": "1986-01-01", "poster_path": "/wrong.jpg"},
                    {"id": 949, "title": "Heat", "release_date": "1995-12-15", "poster_path": "/heat.jpg"}]})
            if q == "1917":
                return web.json_response({"results": [{"id": 530915, "title": "1917", "release_date": "2019-12-25",
                                                       "poster_path": "/1917.jpg"}]})
            return web.json_response({"results": []})
        if path == "search/tv":
            if request.query.get("query") == "24":
                return web.json_response({"results": [{"id": 1973, "name": "24", "first_air_date": "2001-11-06",
                                                       "poster_path": "/24.jpg"}]})
            return web.json_response({"results": []})
        return web.json_response({}, status=404)

    async def tmdb_image(request):
        CALLS["tmdb_image"] = CALLS.get("tmdb_image", 0) + 1
        return web.Response(body=PNG, content_type="image/png")

    app = web.Application()
    app.router.add_get("/player_api.php", player_api)
    app.router.add_get("/img/{name}", image)
    app.router.add_get("/3/{path:.*}", tmdb)
    app.router.add_get("/t/p/w342/{name}", tmdb_image)

    def run():
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        runner = web.AppRunner(app)
        loop.run_until_complete(runner.setup())
        loop.run_until_complete(web.TCPSite(runner, "127.0.0.1", port).start())
        loop.run_forever()

    threading.Thread(target=run, daemon=True).start()


def seed(provider_url):
    from database import async_session_maker, engine, init_db
    from models import VodLibrarySettings, XtreamAccount

    async def go():
        await init_db()
        async with async_session_maker() as session:
            session.add(XtreamAccount(name="Test IPTV", server_url=provider_url, username="user",
                                      password="pass", is_active=True))
            session.add(VodLibrarySettings(provider_request_seconds=2))
            await session.commit()
        await engine.dispose()

    asyncio.run(go())


class Client:
    def __init__(self, base):
        self.base = base
        self.csrf = None
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))

    def _open(self, method, path, body=None):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.base + path, data=data, method=method)
        req.add_header("Content-Type", "application/json")
        if method != "GET":
            if self.csrf is None:
                self.csrf = self.get("/api/auth/csrf")[1]["csrf_token"]
            req.add_header("X-CSRF-Token", self.csrf)
        try:
            with self.opener.open(req, timeout=30) as r:
                raw = r.read()
                ctype = r.headers.get("Content-Type", "")
                return r.status, (json.loads(raw) if "json" in ctype else raw), {k.lower(): v for k, v in r.headers.items()}
        except urllib.error.HTTPError as e:
            raw = e.read()
            try:
                return e.code, json.loads(raw), dict(e.headers)
            except ValueError:
                return e.code, raw, dict(e.headers)

    def get(self, path, **params):
        status, body, _ = self._open("GET", path + ("?" + urllib.parse.urlencode(params) if params else ""))
        return status, body

    def get_raw(self, path):
        return self._open("GET", path)

    def post(self, path, body=None, **params):
        status, body, _ = self._open("POST", path + ("?" + urllib.parse.urlencode(params) if params else ""), body or {})
        return status, body

    def put(self, path, body):
        status, body, _ = self._open("PUT", path, body)
        return status, body


def main():
    port, app_port = free_port(), free_port()
    provider = f"http://127.0.0.1:{port}"
    start_provider(port, f"{provider}/img")
    seed(provider)

    # The image fetcher refuses private addresses (SSRF guard); the fakes live on 127.0.0.1.
    import services.logo_cache as logo_cache

    async def _public(host):
        return True

    logo_cache._host_is_public = _public
    import services.vod_library.fill as fill

    fill.TMDB_API_BASE = f"{provider}/3"
    fill.TMDB_IMAGE_BASE = f"{provider}/t/p/w342"

    import uvicorn

    import main as app_main

    server = uvicorn.Server(uvicorn.Config(app_main.app, host="127.0.0.1", port=app_port, log_level="warning"))
    threading.Thread(target=server.run, daemon=True).start()
    base = f"http://127.0.0.1:{app_port}"
    wait_until(lambda: _alive(base), 30)

    api = Client(base)
    status, body = api.post("/api/auth/setup", {"username": "admin", "password": "password123"})
    check(status == 200, f"admin setup ({status} {body})")

    # ---- TMDB key: saved through the normal settings API
    status, body = api.put("/api/settings", {"tmdb_api_key": "tmdbkey"})
    check(status == 200 and body.get("tmdb_api_key_set") is True, "TMDB key saves through Settings")

    # ---- first visit builds the library
    status, page = api.get("/api/vod/library/items", account_id=1, kind="movie")
    check(status == 200 and (page["ready"] or page["syncing"]),
          "first visit is either ready or building the library")
    page = wait_until(lambda: (lambda p: p if p["ready"] and p["total"] else None)(
        api.get("/api/vod/library/items", account_id=1, kind="movie")[1]), 30)
    check(page and page["total"] == 3, "library has the provider's 3 movies")
    check([i["title"] for i in page["items"]] == ["The Matrix", "Heat", "1917"], "provider order kept, titles cleaned")
    matrix = page["items"][0]
    check(matrix["stream_id"] == 101 and matrix["container_extension"] == "mkv" and matrix["poster_url"],
          "items keep the fields the movie popup needs, plus a local poster URL")
    lists_after_sync = (CALLS.get("get_vod_streams"), CALLS.get("get_series"))

    # ---- categories and browsing are local
    status, cats = api.get("/api/vod/library/categories", account_id=1, kind="movie")
    check([(c["category_name"], c["count"]) for c in cats] == [("Action", 1), ("Drama", 2)], "categories with counts")
    status, drama = api.get("/api/vod/library/items", account_id=1, kind="movie", category_id="11")
    check([i["title"] for i in drama["items"]] == ["Heat", "1917"], "category filter")
    for _ in range(5):
        api.get("/api/vod/library/items", account_id=1, kind="movie", category_id="10")
        api.get("/api/vod/library/categories", account_id=1, kind="series")
    check((CALLS.get("get_vod_streams"), CALLS.get("get_series")) == lists_after_sync,
          "browsing again does not ask the provider")

    # ---- search everything (ignores the category)
    status, found = api.get("/api/vod/library/items", account_id=1, kind="movie", q="matrix", category_id="11")
    check([i["title"] for i in found["items"]] == ["The Matrix"], "search covers every category")
    status, found = api.get("/api/vod/library/items", account_id=1, kind="series", q="24")
    check([i["title"] for i in found["items"]] == ["24"], "numeric titles are searchable")

    # ---- TMDB matching and posters
    def matched():
        _, p = api.get("/api/vod/library/status", account_id=1)
        return p if p["tmdb_pending"] == 0 else None

    status_body = wait_until(matched, 60)
    check(status_body and status_body["tmdb_matched"] == 5, f"all 5 titles matched on TMDB ({status_body})")
    check(any(p == "search/movie" and q.get("year") == "1995" for p, q in TMDB_CALLS),
          "title search uses the year")
    _, page = api.get("/api/vod/library/items", account_id=1, kind="movie")
    heat = page["items"][1]
    status, content, headers = api.get_raw(heat["poster_url"])
    check(status == 200 and content == PNG and "immutable" in headers.get("cache-control", ""),
          f"poster served from Mustarrd with long cache headers ({status} {headers.get('cache-control')} {content[:80]!r})")
    tmdb_images = CALLS.get("tmdb_image", 0)
    api.get_raw(heat["poster_url"])
    check(CALLS.get("tmdb_image", 0) == tmdb_images, "second poster view comes from the disk cache")
    check(wait_until(lambda: api.get("/api/vod/library/status", account_id=1)[1]["posters_cached"] == 5, 30),
          "background caches every poster")

    # ---- background details: shows first, then movies
    check(wait_until(lambda: api.get("/api/vod/library/status", account_id=1)[1]["shows_with_episodes"] == 2, 30),
          "background fetches every show's episodes")
    info_calls = CALLS.get("get_series_info", 0)
    status, info = api.get("/api/vod/series/7", account_id=1)
    check(status == 200 and info["episodes"]["1"][0]["id"] == "701", "show popup data comes back")
    check(CALLS.get("get_series_info", 0) == info_calls, "opening a show uses the saved episodes (no provider call)")
    check(wait_until(lambda: api.get("/api/vod/library/status", account_id=1)[1]["movies_with_details"] == 3, 40),
          "then movie details, gently")

    # ---- .strm badge
    status, result = api.post("/api/vod/movies/download", {"account_id": 1, "vod_id": "102", "name": "Heat",
                                                           "strm_only": True, "release_date": 1995})
    check(status == 200 and result["strm"], "Create .strm still works (numeric year accepted)")
    _, page = api.get("/api/vod/library/items", account_id=1, kind="movie")
    check([i["strm"] for i in page["items"]] == [False, True, False], "grid marks titles with .strm files")

    # ---- the next daily sync: one new, one gone, one renamed
    MOVIES.append({"stream_id": 104, "name": "EN - Dune (2021)", "category_id": "10", "added": "1710000000"})
    MOVIES[:] = [m for m in MOVIES if m["stream_id"] != 103]
    MOVIES[0]["rating"] = "9.0"
    status, _ = api.post("/api/vod/library/sync", account_id=1)
    status_body = wait_until(lambda: (lambda s: s if not s["syncing"] and s["last_added"] == 1 else None)(
        api.get("/api/vod/library/status", account_id=1)[1]), 30)
    check(status_body and status_body["last_added"] == 1 and status_body["last_removed"] == 1,
          "re-sync adds the new title and drops the removed one")
    _, page = api.get("/api/vod/library/items", account_id=1, kind="movie")
    titles = {i["title"]: i for i in page["items"]}
    check(set(titles) == {"The Matrix", "Heat", "Dune"} and titles["The Matrix"]["rating"] == 9.0,
          "changed titles are updated")
    check(titles["Heat"]["strm"] is True, "badges survive a re-sync")
    _, s = api.get("/api/vod/library/status", account_id=1)
    check(s["tmdb_matched"] >= 4, "existing TMDB matches are kept, not redone")

    # ---- library settings
    status, settings = api.put("/api/vod/library/settings", {"provider_request_seconds": 30})
    check(status == 200 and settings["provider_request_seconds"] == 30, "library settings save")
    print("ALL CHECKS PASSED", flush=True)


def _alive(base):
    try:
        urllib.request.urlopen(f"{base}/api/health", timeout=1)
        return True
    except Exception:  # noqa: BLE001
        return False


if __name__ == "__main__":
    try:
        main()
    finally:
        shutil.rmtree(DATA_ROOT, ignore_errors=True)
    os._exit(0)
