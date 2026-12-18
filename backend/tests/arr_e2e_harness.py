"""End-to-end harness for the ARR bridge (run by test_arr_bridge_e2e.py).

Starts a fake Xtream provider and a real Mustarrd server (uvicorn, temporary
data root), then talks to Mustarrd exactly the way Sonarr/Radarr do: Torznab
caps/search/RSS, then the qBittorrent v2 calls (login cookie, add magnet, poll
torrents/info, delete). Exits non-zero on the first failed check.

Must run in its own process: the data root comes from the environment and is
read when Mustarrd's config is imported.
"""
import asyncio
import http.cookiejar
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

DATA_ROOT = tempfile.mkdtemp(prefix="mustarrd-arr-e2e-")
os.environ["CATCHUP_DATA_ROOT"] = DATA_ROOT
os.environ.pop("CATCHUP_DOCKER", None)
os.environ.setdefault("CATCHUP_SESSION_SECRET", "e2e-secret")
BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))
os.chdir(BACKEND)

TORZNAB = "{http://torznab.com/schemas/2015/feed}attr"
CALLS = {}


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def check(condition, message):
    if not condition:
        print(f"FAIL: {message}", flush=True)
        sys.exit(1)
    print(f"ok   {message}", flush=True)


# ------------------------------------------------------------ fake provider

VIDEO = None
if shutil.which("ffmpeg"):
    video_path = os.path.join(DATA_ROOT, "tiny.mp4")
    subprocess.run(
        ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=size=160x120:rate=10", "-f", "lavfi",
         "-i", "sine", "-t", "3", "-c:v", "libx264", "-c:a", "aac", "-shortest", "-y", video_path],
        check=True,
    )
    VIDEO = Path(video_path).read_bytes()

MOVIES = [
    {"stream_id": 101, "name": "|EN| The Matrix (1999)", "tmdb": "603", "container_extension": "mkv", "added": "1700000000"},
    {"stream_id": 102, "name": "EN - Heat (1995)", "container_extension": "mp4", "added": "1600000000"},
]
SERIES = [{"series_id": "7", "name": "EN - Breaking Bad", "tmdb": "1396", "last_modified": "1700000100"}]
SERIES_INFO = {
    "info": {"name": "Breaking Bad", "plot": "A teacher turns.", "tmdb": "1396", "episode_run_time": "47"},
    "episodes": {
        "1": [
            {"id": "7001", "episode_num": 1, "season": 1, "title": "Pilot", "container_extension": "mkv",
             "added": "1700000001", "info": {"plot": "It begins.", "duration_secs": 3480}},
            {"id": "7002", "episode_num": 2, "season": 1, "title": "Cat's in the Bag", "container_extension": "mkv",
             "added": "1700000002", "info": {"duration_secs": 2880}},
        ],
        "2": [{"id": "7011", "episode_num": 1, "season": 2, "title": "Seven Thirty-Seven",
               "container_extension": "mkv", "added": "1700000003", "info": {}}],
    },
}


def start_provider(port: int):
    from aiohttp import web

    async def player_api(request):
        action = request.query.get("action", "")
        CALLS[action] = CALLS.get(action, 0) + 1
        if action == "get_vod_streams":
            return web.json_response(MOVIES)
        if action == "get_series":
            return web.json_response(SERIES)
        if action == "get_series_info":
            return web.json_response(SERIES_INFO)
        if action == "get_vod_info":
            return web.json_response({"info": {"name": "Heat", "plot": "Cops and robbers.", "releasedate": "1995-12-15"}})
        return web.json_response({"user_info": {"auth": 1}})

    async def media(request):
        body = VIDEO or (b"\x00" * 50000)
        return web.Response(body=body, content_type="video/mp4")

    app = web.Application()
    app.router.add_get("/player_api.php", player_api)
    app.router.add_get("/movie/{u}/{p}/{f}", media)
    app.router.add_get("/series/{u}/{p}/{f}", media)

    def run():
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        runner = web.AppRunner(app)
        loop.run_until_complete(runner.setup())
        loop.run_until_complete(web.TCPSite(runner, "127.0.0.1", port).start())
        loop.run_forever()

    threading.Thread(target=run, daemon=True).start()


# ------------------------------------------------------------- mustarrd

def seed_database(provider_url: str) -> str:
    from database import engine, init_db, async_session_maker
    from models import ArrSettings, XtreamAccount

    async def go():
        await init_db()
        async with async_session_maker() as session:
            session.add(XtreamAccount(name="Test IPTV", server_url=provider_url, username="user",
                                      password="pass", is_active=True))
            session.add(ArrSettings(enabled=True, api_key="testkey123", write_nfo=True))
            await session.commit()
        await engine.dispose()

    asyncio.run(go())
    return "testkey123"


def start_mustarrd(port: int):
    import uvicorn

    import main

    config = uvicorn.Config(main.app, host="127.0.0.1", port=port, log_level="warning", lifespan="on")
    server = uvicorn.Server(config)
    threading.Thread(target=server.run, daemon=True).start()
    for _ in range(100):
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=1)
            return
        except Exception:  # noqa: BLE001
            time.sleep(0.2)
    check(False, "Mustarrd started")


class Client:
    def __init__(self, base: str):
        self.base = base
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))

    def get(self, path, **params):
        url = self.base + path + ("?" + urllib.parse.urlencode(params) if params else "")
        try:
            with self.opener.open(url, timeout=30) as r:
                return r.status, r.read().decode()
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode()

    def post(self, path, **form):
        data = urllib.parse.urlencode(form).encode()
        try:
            with self.opener.open(self.base + path, data=data, timeout=30) as r:
                return r.status, r.read().decode()
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode()


def items(xml_text):
    root = ET.fromstring(xml_text)
    out = []
    for item in root.iter("item"):
        attrs = {}
        for a in item.findall(TORZNAB):
            attrs.setdefault(a.get("name"), a.get("value"))
        out.append({"title": item.findtext("title"), "attrs": attrs,
                    "magnet": item.find("enclosure").get("url")})
    return out


def wait_for(client, info_hash, category, want="pausedUP", seconds=60):
    import json

    deadline = time.time() + seconds
    torrent = None
    while time.time() < deadline:
        status, body = client.get("/qbt/api/v2/torrents/info", category=category)
        torrents = [t for t in json.loads(body) if t["hash"] == info_hash]
        torrent = torrents[0] if torrents else None
        if torrent and torrent["state"] in (want, "error"):
            return torrent
        time.sleep(0.3)
    return torrent


def main():
    import json

    provider_port, app_port = free_port(), free_port()
    start_provider(provider_port)
    provider = f"http://127.0.0.1:{provider_port}"
    key = seed_database(provider)
    start_mustarrd(app_port)
    base = f"http://127.0.0.1:{app_port}"
    api = Client(base)

    # ---- Prowlarr / Sonarr indexer test
    status, body = api.get("/torznab/api", t="caps")
    caps = ET.fromstring(body)
    tv = caps.find("searching/tv-search")
    check(status == 200 and "tvdbid" in tv.get("supportedParams") and "tmdbid" in tv.get("supportedParams"),
          "caps advertise TV search by tvdbid and tmdbid")
    status, body = api.get("/torznab/api", t="tvsearch", apikey="wrong")
    check('code="100"' in body, "wrong apikey is rejected with Torznab error 100")

    # ---- RSS (Sonarr's every-15-minutes call): served from the local catalog
    status, body = api.get("/torznab/api", t="tvsearch", apikey=key, cat="5000,5040")
    rss = items(body)
    check(any(i["title"] == "Breaking.Bad.S02E01.1080p.WEB-DL.x264-MUSTARRD" for i in rss),
          "TV RSS lists newest episodes with Sonarr-parseable names")
    before = dict(CALLS)
    api.get("/torznab/api", t="tvsearch", apikey=key)
    api.get("/torznab/api", t="movie", apikey=key)
    api.get("/torznab/api", t="search", apikey=key)
    check(CALLS.get("get_series") == before.get("get_series")
          and CALLS.get("get_vod_streams") == before.get("get_vod_streams")
          and CALLS.get("get_series_info") == before.get("get_series_info"),
          "repeat RSS polls do not re-download the provider's catalog")

    # ---- Sonarr episode search (ids as Sonarr v4 sends them)
    status, body = api.get("/torznab/api", t="tvsearch", apikey=key, cat="5000",
                           tvdbid="81189", tmdbid="1396", season="1", ep="1")
    found = items(body)
    check(len(found) == 1 and found[0]["title"] == "Breaking.Bad.S01E01.1080p.WEB-DL.x264-MUSTARRD",
          "episode search by tvdbid+tmdbid finds S01E01")
    attrs = found[0]["attrs"]
    check(attrs.get("tvdbid") == "81189" and attrs.get("tmdbid") == "1396" and attrs.get("seeders") == "100",
          "results echo Sonarr's ids and report seeders")
    check(int(attrs["size"]) > 500 * 1024 * 1024, "results report a believable size for the quality")
    episode_magnet = found[0]["magnet"]

    status, body = api.get("/torznab/api", t="tvsearch", apikey=key, tmdbid="1396", season="1")
    season = items(body)
    titles = sorted(i["title"] for i in season)
    check(titles == ["Breaking.Bad.S01.1080p.WEB-DL.x264-MUSTARRD",
                     "Breaking.Bad.S01E01.1080p.WEB-DL.x264-MUSTARRD",
                     "Breaking.Bad.S01E02.1080p.WEB-DL.x264-MUSTARRD"],
          "season search offers a season pack plus each episode")
    pack_magnet = next(i["magnet"] for i in season if i["title"].endswith("S01.1080p.WEB-DL.x264-MUSTARRD"))

    status, body = api.get("/torznab/api", t="tvsearch", apikey=key, tvdbid="999999", season="1", ep="1")
    check(items(body) == [], "an unknown show returns no results, not a wrong one")

    # ---- Radarr movie search
    status, body = api.get("/torznab/api", t="movie", apikey=key, tmdbid="603", imdbid="0133093")
    movies = items(body)
    check([m["title"] for m in movies] == ["The.Matrix.1999.1080p.WEB-DL.x264-MUSTARRD"]
          and movies[0]["attrs"].get("imdb") == "133093",
          "movie search by tmdbid finds The Matrix with Radarr's ids")
    matrix_magnet = movies[0]["magnet"]
    status, body = api.get("/torznab/api", t="movie", apikey=key, q="Heat 1995")
    heat = items(body)
    check([m["title"] for m in heat] == ["Heat.1995.1080p.WEB-DL.x264-MUSTARRD"], "movie text search by title and year")
    heat_magnet = heat[0]["magnet"]

    # ---- qBittorrent client: auth
    qbt = Client(base)
    status, _ = qbt.get("/qbt/api/v2/app/webapiVersion")
    check(status == 403, "qBittorrent API refuses requests before login")
    status, body = qbt.post("/qbt/api/v2/auth/login", username="sonarr", password="nope")
    check(body == "Fails.", "wrong password gets qBittorrent's 'Fails.'")
    status, body = qbt.post("/qbt/api/v2/auth/login", username="sonarr", password=key)
    check(body == "Ok.", "API key as password logs in")
    status, version = qbt.get("/qbt/api/v2/app/webapiVersion")
    check(status == 200 and version == "2.9.3", "webapiVersion after login (cookie session)")
    status, body = qbt.get("/qbt/api/v2/app/preferences")
    prefs = json.loads(body)
    check(prefs["save_path"].endswith(os.path.join("completed", "arr")) and prefs["dht"] is True,
          "preferences report the handoff folder")

    # ---- Sonarr grabs one episode (.strm)
    status, body = qbt.post("/qbt/api/v2/torrents/add", urls=episode_magnet, category="tv-sonarr")
    check(body == "Ok.", "torrents/add accepts the magnet")
    ep_hash = urllib.parse.parse_qs(urllib.parse.urlparse(episode_magnet).query)["xt"][0].split(":")[-1]
    torrent = wait_for(qbt, ep_hash, "tv-sonarr")
    check(torrent and torrent["state"] == "pausedUP" and torrent["progress"] == 1.0,
          "episode job completes as pausedUP")
    check(torrent["content_path"] != torrent["save_path"], "content_path is the release folder, not save_path")
    strm = Path(torrent["content_path"]) / "Breaking.Bad.S01E01.1080p.WEB-DL.x264-MUSTARRD.strm"
    check(strm.read_text().strip() == f"{provider}/series/user/pass/7001.mkv", ".strm holds the episode's stream URL")
    nfo = strm.with_suffix(".nfo").read_text()
    check("<episodedetails>" in nfo and "It begins." in nfo, "episode .nfo written beside it")
    status, body = qbt.get("/qbt/api/v2/torrents/files", hash=ep_hash)
    check(any(f["name"].endswith(".strm") for f in json.loads(body)), "torrents/files lists the .strm")

    # ---- season pack
    qbt.post("/qbt/api/v2/torrents/add", urls=pack_magnet, category="tv-sonarr")
    pack_hash = urllib.parse.parse_qs(urllib.parse.urlparse(pack_magnet).query)["xt"][0].split(":")[-1]
    torrent = wait_for(qbt, pack_hash, "tv-sonarr")
    files = sorted(p.name for p in Path(torrent["content_path"]).glob("*.strm"))
    check(files == ["Breaking.Bad.S01E01.1080p.WEB-DL.x264-MUSTARRD.strm",
                    "Breaking.Bad.S01E02.1080p.WEB-DL.x264-MUSTARRD.strm"],
          "season pack writes one .strm per episode, named per episode")

    # ---- Radarr grabs a movie (.strm)
    qbt.post("/qbt/api/v2/torrents/add", urls=matrix_magnet, category="radarr")
    m_hash = urllib.parse.parse_qs(urllib.parse.urlparse(matrix_magnet).query)["xt"][0].split(":")[-1]
    torrent = wait_for(qbt, m_hash, "radarr")
    strm = Path(torrent["content_path"]) / "The.Matrix.1999.1080p.WEB-DL.x264-MUSTARRD.strm"
    check(strm.read_text().strip() == f"{provider}/movie/user/pass/101.mkv", "movie .strm holds the movie URL")

    # ---- Radarr real download via a "-file" category
    qbt.post("/qbt/api/v2/torrents/add", urls=heat_magnet, category="radarr-file")
    h_hash = urllib.parse.parse_qs(urllib.parse.urlparse(heat_magnet).query)["xt"][0].split(":")[-1]
    torrent = wait_for(qbt, h_hash, "radarr-file", seconds=120)
    if VIDEO:
        check(torrent and torrent["state"] == "pausedUP", f"real download finishes (state {torrent and torrent['state']})")
        media = Path(torrent["content_path"]) / "Heat.1995.1080p.WEB-DL.x264-MUSTARRD.mp4"
        check(media.exists() and media.stat().st_size == len(VIDEO),
              "real file lands at content_path with the release name")
    else:
        check(torrent is not None and torrent["state"] in ("pausedUP", "error", "downloading"),
              "real download job runs (no ffmpeg here to verify the file)")

    # ---- Sonarr removes after import
    status, _ = qbt.post("/qbt/api/v2/torrents/delete", hashes=ep_hash, deleteFiles="true")
    status, body = qbt.get("/qbt/api/v2/torrents/info", category="tv-sonarr")
    check(all(t["hash"] != ep_hash for t in json.loads(body)), "deleted job disappears")
    check(not strm.parent.parent.joinpath("Breaking.Bad.S01E01.1080p.WEB-DL.x264-MUSTARRD").exists(),
          "deleteFiles removes the release folder")

    # ---- the bridge switch
    from sqlalchemy import create_engine, text

    engine = create_engine(f"sqlite:///{DATA_ROOT}/catchup_dvr.db")
    with engine.begin() as conn:
        conn.execute(text("UPDATE arr_settings SET enabled = 0"))
    status, body = api.get("/torznab/api", t="movie", apikey=key, tmdbid="603")
    check('code="900"' in body, "turning the bridge off stops the indexer")
    status, _ = qbt.get("/qbt/api/v2/torrents/info")
    check(status == 403, "turning the bridge off stops the download client")
    print("ALL CHECKS PASSED", flush=True)


if __name__ == "__main__":
    try:
        main()
    finally:
        shutil.rmtree(DATA_ROOT, ignore_errors=True)
    os._exit(0)
