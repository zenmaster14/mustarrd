"""Torznab indexer endpoint for Prowlarr / Sonarr / Radarr.

Mounted at ``/torznab/api`` (outside ``/api`` so the browser-session CSRF and
setup lockdown middleware leave it alone). Authenticated by ``apikey``.
"""
import hmac
import logging
from email.utils import formatdate
from typing import List, Optional
from xml.sax.saxutils import escape, quoteattr

from fastapi import APIRouter, Depends, Request
from fastapi.responses import Response
from sqlalchemy.ext.asyncio import AsyncSession

from database import get_session
from models import AppSettings
from services.arr.catalog import catalog_service, get_arr_settings
from services.arr.search import CAT_MOVIE, CAT_TV, ArrSearch, Release
from services.arr.tmdb import TmdbResolver
from services.poster_art import tmdb_api_key_from
from sqlalchemy import select

logger = logging.getLogger(__name__)
router = APIRouter()

_TITLE = "Mustarrd"
_XML = "application/rss+xml; charset=utf-8"


def _error(code: int, description: str) -> Response:
    body = f'<?xml version="1.0" encoding="UTF-8"?>\n<error code="{code}" description={quoteattr(description)}/>'
    return Response(body, media_type="application/xml", status_code=200)


def _caps() -> str:
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<caps>
  <server title="{_TITLE}"/>
  <limits max="200" default="100"/>
  <searching>
    <search available="yes" supportedParams="q"/>
    <tv-search available="yes" supportedParams="q,season,ep,tvdbid,tmdbid,imdbid"/>
    <movie-search available="yes" supportedParams="q,imdbid,tmdbid"/>
  </searching>
  <categories>
    <category id="{CAT_MOVIE}" name="Movies">
      <subcat id="{CAT_MOVIE + 30}" name="Movies/SD"/>
      <subcat id="{CAT_MOVIE + 40}" name="Movies/HD"/>
      <subcat id="{CAT_MOVIE + 45}" name="Movies/UHD"/>
    </category>
    <category id="{CAT_TV}" name="TV">
      <subcat id="{CAT_TV + 30}" name="TV/SD"/>
      <subcat id="{CAT_TV + 40}" name="TV/HD"/>
      <subcat id="{CAT_TV + 45}" name="TV/UHD"/>
    </category>
  </categories>
</caps>
"""


def render_feed(releases: List[Release], base_url: str) -> str:
    items = []
    for r in releases:
        attrs = [
            ("category", str(r.category // 1000 * 1000)),
            ("category", str(r.category)),
            ("size", str(r.size)),
            ("seeders", "100"),
            ("peers", "100"),
            ("infohash", r.info_hash),
            ("magneturl", r.magnet),
            ("downloadvolumefactor", "0"),
            ("uploadvolumefactor", "1"),
        ] + [(k, v) for k, v in r.ids.items() if v]
        attr_xml = "\n".join(f'      <torznab:attr name="{k}" value={quoteattr(v)}/>' for k, v in attrs)
        items.append(
            f"""    <item>
      <title>{escape(r.title)}</title>
      <guid isPermaLink="false">{r.info_hash}</guid>
      <link>{escape(r.magnet)}</link>
      <comments>{escape(base_url)}</comments>
      <pubDate>{formatdate(r.published, usegmt=True)}</pubDate>
      <size>{r.size}</size>
      <category>{r.category}</category>
      <enclosure url={quoteattr(r.magnet)} length="{r.size}" type="application/x-bittorrent"/>
{attr_xml}
    </item>"""
        )
    body = "\n".join(items)
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:atom="http://www.w3.org/2005/Atom" xmlns:torznab="http://torznab.com/schemas/2015/feed">
  <channel>
    <title>{_TITLE}</title>
    <description>Provider On Demand catalog</description>
    <link>{escape(base_url)}</link>
{body}
  </channel>
</rss>
"""


def _wants(cat: Optional[str], base: int) -> bool:
    """True unless a ``cat`` filter is present and excludes this family."""
    if not cat:
        return True
    for part in cat.split(","):
        part = part.strip()
        if part.isdigit() and int(part) // 1000 * 1000 == base:
            return True
    return False


@router.get("/api")
async def torznab_api(request: Request, session: AsyncSession = Depends(get_session)):
    params = request.query_params
    settings = await get_arr_settings(session)
    if not settings.enabled:
        return _error(900, "The ARR bridge is turned off in Mustarrd's settings")
    t = (params.get("t") or "").lower()
    if t == "caps":
        return Response(_caps(), media_type="application/xml")
    if not hmac.compare_digest(str(params.get("apikey") or ""), str(settings.api_key or "")):
        return _error(100, "Incorrect API key")

    if await catalog_service.is_empty(session):
        # First use: fill the catalog now so Prowlarr's test gets an answer.
        await catalog_service.refresh_all()

    app_settings = (await session.execute(select(AppSettings))).scalars().first()
    search = ArrSearch(session, settings, TmdbResolver(tmdb_api_key_from(app_settings)))
    q = (params.get("q") or "").strip() or None
    cat = params.get("cat")
    releases: List[Release] = []
    try:
        if t == "movie":
            if params.get("imdbid") or params.get("tmdbid") or q:
                releases = await search.movies(params.get("imdbid"), params.get("tmdbid"), q)
            else:
                releases = await search.rss_movies()
        elif t == "tvsearch":
            if any(params.get(k) for k in ("tvdbid", "tmdbid", "imdbid")) or q:
                releases = await search.tv(
                    params.get("tvdbid"), params.get("tmdbid"), params.get("imdbid"),
                    q, params.get("season"), params.get("ep"),
                )
            else:
                releases = await search.rss_tv()
        elif t == "search":
            if q:
                if _wants(cat, CAT_MOVIE):
                    releases += await search.movies(q=q)
                if _wants(cat, CAT_TV):
                    releases += await search.tv(q=q)
            else:
                if _wants(cat, CAT_MOVIE):
                    releases += await search.rss_movies()
                if _wants(cat, CAT_TV):
                    releases += await search.rss_tv()
        else:
            return _error(202, f"No such function ({t or 'none'})")
    except Exception:  # noqa: BLE001 - report, don't 500, so the ARR shows a clean error
        logger.exception("Torznab search failed: %s", dict(params))
        return _error(900, "Search failed; see Mustarrd's logs")

    limit = min(200, int(params.get("limit") or 100)) if str(params.get("limit") or "").isdigit() else 100
    offset = int(params.get("offset") or 0) if str(params.get("offset") or "").isdigit() else 0
    releases = releases[offset: offset + limit]
    base_url = str(request.base_url).rstrip("/")
    return Response(render_feed(releases, base_url), media_type=_XML)
