"""Kodi-format ``.nfo`` files for On Demand movies and series, from provider details.

Catchup recordings get their NFO from the program guide (``nfo_writer``). On
Demand items have no guide entry, but the provider's ``get_vod_info`` and
``get_series_info`` answers carry plot, cast, genre, rating, artwork and often
a TMDB id, which is what Jellyfin, Emby, Kodi and Plex's NFO agents need to
match the right title.

Providers disagree on key names (``releasedate`` vs ``releaseDate`` vs
``release_date``, ``cast`` vs ``actors``, ``tmdb`` vs ``tmdb_id``), so every
read tries the known spellings. Pure functions: dicts in, XML text out.
"""
import re
import xml.etree.ElementTree as ET
from typing import Iterable, Optional

from services.file_namer import file_namer

_XML_HEADER = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'


def _text(value) -> Optional[str]:
    if value is None or isinstance(value, (dict, list)):
        return None
    cleaned = str(value).strip()
    return cleaned or None


def _first(info: Optional[dict], *keys) -> Optional[str]:
    if not isinstance(info, dict):
        return None
    for key in keys:
        value = _text(info.get(key))
        if value is not None:
            return value
    return None


def _split(value: Optional[str]) -> list[str]:
    if not value:
        return []
    parts = re.split(r"\s*[,/|]\s*", value)
    seen, out = set(), []
    for part in parts:
        part = part.strip()
        if part and part.lower() not in seen:
            seen.add(part.lower())
            out.append(part)
    return out


def _date(value: Optional[str]) -> Optional[str]:
    """``YYYY-MM-DD`` when the value starts with one, else None."""
    if not value:
        return None
    match = re.match(r"(\d{4}-\d{2}-\d{2})", value)
    return match.group(1) if match else None


def _year(*values: Optional[str]) -> Optional[str]:
    for value in values:
        year = file_namer.extract_year(value or "")
        if year:
            return str(year)
    return None


def _runtime_minutes(info: Optional[dict]) -> Optional[str]:
    if not isinstance(info, dict):
        return None
    for key in ("duration_secs", "duration_sec", "duration", "episode_run_time"):
        raw = info.get(key)
        if raw is None:
            continue
        text = str(raw).strip()
        seconds = None
        if ":" in text:
            try:
                seconds = 0.0
                for part in text.split(":"):
                    seconds = seconds * 60 + float(part)
            except ValueError:
                seconds = None
        else:
            try:
                number = float(text)
            except ValueError:
                number = None
            if number:
                # episode_run_time is minutes; the duration_* keys are seconds.
                seconds = number * 60 if key == "episode_run_time" else number
        if seconds and seconds > 0:
            return str(max(1, round(seconds / 60)))
    return None


def _rating(value: Optional[str]) -> Optional[str]:
    if not value:
        return None
    try:
        number = float(value)
    except ValueError:
        return None
    if number <= 0:
        return None
    # A few providers publish a 0-5 scale as "rating_5based"; "rating" is 0-10.
    return f"{min(number, 10.0):.1f}"


def _append(parent: ET.Element, tag: str, value, **attrs) -> None:
    text = _text(value)
    if text is None:
        return
    element = ET.SubElement(parent, tag, {k: v for k, v in attrs.items() if v})
    element.text = text


def _append_all(parent: ET.Element, tag: str, values: Iterable[str]) -> None:
    for value in values:
        _append(parent, tag, value)


def _append_actors(parent: ET.Element, cast: Optional[str]) -> None:
    for order, name in enumerate(_split(cast)[:25]):
        actor = ET.SubElement(parent, "actor")
        ET.SubElement(actor, "name").text = name
        ET.SubElement(actor, "order").text = str(order)


def _append_tmdb(parent: ET.Element, info: Optional[dict]) -> None:
    tmdb = _first(info, "tmdb_id", "tmdb")
    if tmdb and tmdb.isdigit() and tmdb != "0":
        _append(parent, "uniqueid", tmdb, type="tmdb", default="true")


def _poster(info: Optional[dict]) -> Optional[str]:
    url = _first(info, "movie_image", "cover_big", "cover", "stream_icon")
    if url and url.lower().startswith(("http://", "https://")):
        return url
    return None


def _fanart(info: Optional[dict]) -> Optional[str]:
    if not isinstance(info, dict):
        return None
    backdrop = info.get("backdrop_path")
    if isinstance(backdrop, list):
        backdrop = backdrop[0] if backdrop else None
    url = _text(backdrop)
    if url and url.lower().startswith(("http://", "https://")):
        return url
    return None


def _render(root: ET.Element) -> str:
    ET.indent(root, space="    ")
    return _XML_HEADER + ET.tostring(root, encoding="unicode") + "\n"


def movie_nfo(vod_info: Optional[dict], fallback_title: str, release_date: Optional[str] = None) -> str:
    """``<movie>`` NFO from a ``get_vod_info`` answer (``{"info": {...}, "movie_data": {...}}``)."""
    vod_info = vod_info if isinstance(vod_info, dict) else {}
    info = vod_info.get("info") if isinstance(vod_info.get("info"), dict) else {}
    data = vod_info.get("movie_data") if isinstance(vod_info.get("movie_data"), dict) else {}

    title = _first(info, "name", "title") or _first(data, "name") or fallback_title or "Unknown"
    # Providers often bake the year (and a language tag) into the name.
    clean_title = re.sub(r"\s*\(\d{4}\)\s*$", "", title).strip() or title
    released = _first(info, "releasedate", "releaseDate", "release_date") or release_date

    root = ET.Element("movie")
    _append(root, "title", clean_title)
    _append(root, "originaltitle", _first(info, "o_name", "original_name"))
    _append(root, "plot", _first(info, "plot", "description"))
    _append(root, "year", _year(released, title, fallback_title))
    _append(root, "premiered", _date(released))
    _append(root, "runtime", _runtime_minutes(info))
    _append(root, "rating", _rating(_first(info, "rating")))
    _append(root, "mpaa", _first(info, "mpaa", "age", "certification"))
    _append(root, "country", _first(info, "country"))
    _append_all(root, "genre", _split(_first(info, "genre")))
    _append_all(root, "director", _split(_first(info, "director")))
    _append(root, "thumb", _poster(info), aspect="poster")
    fanart = _fanart(info)
    if fanart:
        _append(ET.SubElement(root, "fanart"), "thumb", fanart)
    _append_actors(root, _first(info, "cast", "actors"))
    _append_tmdb(root, info)
    return _render(root)


def tvshow_nfo(series_info: Optional[dict], fallback_name: str) -> str:
    """``<tvshow>`` NFO from a ``get_series_info`` answer."""
    series_info = series_info if isinstance(series_info, dict) else {}
    info = series_info.get("info") if isinstance(series_info.get("info"), dict) else {}
    released = _first(info, "releaseDate", "releasedate", "release_date")

    root = ET.Element("tvshow")
    _append(root, "title", _first(info, "name", "title") or fallback_name or "Unknown")
    _append(root, "plot", _first(info, "plot", "description"))
    _append(root, "year", _year(released))
    _append(root, "premiered", _date(released))
    _append(root, "rating", _rating(_first(info, "rating")))
    _append_all(root, "genre", _split(_first(info, "genre")))
    _append_all(root, "director", _split(_first(info, "director")))
    _append(root, "thumb", _poster(info), aspect="poster")
    fanart = _fanart(info)
    if fanart:
        _append(ET.SubElement(root, "fanart"), "thumb", fanart)
    _append_actors(root, _first(info, "cast", "actors"))
    _append_tmdb(root, info)
    return _render(root)


def _find_episode(series_info: Optional[dict], episode_id: str) -> dict:
    seasons = (series_info or {}).get("episodes") if isinstance(series_info, dict) else None
    if isinstance(seasons, dict):
        seasons = seasons.values()
    for episodes in seasons or []:
        for episode in episodes or []:
            if isinstance(episode, dict) and str(episode.get("id")) == str(episode_id):
                return episode
    return {}


def episode_nfo(
    series_info: Optional[dict],
    episode_id: str,
    show_name: str,
    season: int,
    episode_num: int,
    fallback_title: Optional[str] = None,
) -> str:
    """``<episodedetails>`` NFO for one episode of a ``get_series_info`` answer."""
    episode = _find_episode(series_info, episode_id)
    info = episode.get("info") if isinstance(episode.get("info"), dict) else {}

    root = ET.Element("episodedetails")
    _append(root, "title", _first(episode, "title") or fallback_title or f"Episode {episode_num}")
    _append(root, "showtitle", show_name)
    _append(root, "season", int(season or 0))
    _append(root, "episode", int(episode_num or 0))
    _append(root, "plot", _first(info, "plot", "description"))
    _append(root, "aired", _date(_first(info, "releasedate", "air_date", "releaseDate")))
    _append(root, "runtime", _runtime_minutes(info))
    _append(root, "rating", _rating(_first(info, "rating")))
    _append(root, "thumb", _poster(info))
    _append_tmdb(root, info)
    return _render(root)
