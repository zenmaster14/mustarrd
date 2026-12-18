"""Names, sizes and magnet links for releases Mustarrd offers to Sonarr/Radarr.

Everything here is pure: strings and numbers in, strings and numbers out.
"""
import base64
import binascii
import hashlib
import json
import re
import unicodedata
from typing import Optional, Tuple
from urllib.parse import parse_qs, quote, urlparse

RELEASE_GROUP = "MUSTARRD"
MAGNET_SCHEME = "mustarrd:"
# A tracker keeps Sonarr's "magnet without trackers needs DHT" check quiet.
# Nothing ever connects to it: the magnet never leaves Mustarrd.
_FAKE_TRACKER = "http://mustarrd.invalid/announce"

# Provider list names carry tags in front: "EN - ", "|EN| ", "[4K] ", "NF - ".
_PREFIX_RE = re.compile(
    r"^\s*(?:\|[^|]{1,12}\||\[[^\]]{1,12}\]|\([A-Z0-9+]{1,6}\)|[A-Z0-9][A-Z0-9+&-]{0,5}\s+[-|]\s+)\s*"
)
_YEAR_TAIL_RE = re.compile(r"\s*[\(\[]\s*((?:19|20)\d{2})\s*[\)\]]\s*$|\s+-\s+((?:19|20)\d{2})\s*$")
_TRAILING_TAG_RE = re.compile(r"\s*[\[\(](?:multi[- ]?sub|multi|sub|dub|vostfr|4k|uhd|hd|fhd|sd)[\]\)]\s*$", re.I)
_ARTICLE_RE = re.compile(r"^(?:the|a|an)\s+")

_MB_PER_MINUTE = {"2160p": 60, "1080p": 25, "720p": 12}
DEFAULT_EPISODE_MINUTES = 45
DEFAULT_MOVIE_MINUTES = 110


def split_provider_name(name: Optional[str]) -> Tuple[str, Optional[int]]:
    """``"|EN| The Matrix (1999)"`` → ``("The Matrix", 1999)``."""
    title = (name or "").strip()
    for _ in range(3):
        stripped = _PREFIX_RE.sub("", title, count=1)
        if stripped == title or not stripped.strip():
            break
        title = stripped
    year = None
    for _ in range(2):
        title = _TRAILING_TAG_RE.sub("", title)
        match = _YEAR_TAIL_RE.search(title)
        if match and year is None:
            year = int(match.group(1) or match.group(2))
            title = title[: match.start()]
    return title.strip(" -|") or (name or "").strip(), year


def clean_title(title: Optional[str]) -> str:
    """Comparable form: no accents, punctuation, case or leading article."""
    text = unicodedata.normalize("NFKD", title or "")
    text = "".join(ch for ch in text if not unicodedata.combining(ch)).lower()
    text = text.replace("&", " and ")
    text = re.sub(r"[^a-z0-9]+", " ", text).strip()
    return _ARTICLE_RE.sub("", text)


def _dotted(title: str) -> str:
    text = unicodedata.normalize("NFKD", title or "")
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    text = text.replace("&", "and")
    text = re.sub(r"[^A-Za-z0-9]+", ".", text).strip(".")
    return text or "Unknown"


def _tail(quality: str, source: str) -> str:
    parts = [p for p in (quality, source) if p]
    return ".".join(parts + ["x264"]) + f"-{RELEASE_GROUP}"


def movie_release_name(title: str, year: Optional[int], quality: str, source: str) -> str:
    head = _dotted(title)
    if year:
        head += f".{year}"
    return f"{head}.{_tail(quality, source)}"


def episode_release_name(title: str, season: int, episode: int, quality: str, source: str) -> str:
    return f"{_dotted(title)}.S{int(season):02d}E{int(episode):02d}.{_tail(quality, source)}"


def season_release_name(title: str, season: int, quality: str, source: str) -> str:
    return f"{_dotted(title)}.S{int(season):02d}.{_tail(quality, source)}"


def fake_size(quality: str, minutes: Optional[float]) -> int:
    """A size Sonarr/Radarr quality limits accept for this runtime.

    The real thing is a few hundred bytes of text, but profiles reject
    releases whose size per minute is out of range for their quality.
    """
    per_minute = _MB_PER_MINUTE.get((quality or "").lower(), 6)
    minutes = minutes if minutes and minutes > 0 else DEFAULT_EPISODE_MINUTES
    return int(per_minute * minutes * 1024 * 1024)


def encode_payload(payload: dict) -> Tuple[str, str]:
    """Payload → (info-hash, magnet link). Same payload, same hash."""
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    token = base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")
    info_hash = hashlib.sha1(raw).hexdigest()
    name = payload.get("rn") or "mustarrd"
    magnet = (
        f"magnet:?xt=urn:btih:{info_hash}&dn={quote(name)}"
        f"&tr={quote(_FAKE_TRACKER, safe='')}&xs={quote(MAGNET_SCHEME + token, safe='')}"
    )
    return info_hash, magnet


def decode_magnet(magnet: str) -> Optional[Tuple[str, dict]]:
    """Magnet → (info-hash, payload), or None if it is not one of ours."""
    if not magnet or not magnet.startswith("magnet:?"):
        return None
    query = parse_qs(urlparse(magnet).query)
    xs = (query.get("xs") or [""])[0]
    if not xs.startswith(MAGNET_SCHEME):
        return None
    token = xs[len(MAGNET_SCHEME):]
    try:
        raw = base64.urlsafe_b64decode(token + "=" * (-len(token) % 4))
        payload = json.loads(raw)
    except (binascii.Error, ValueError):
        return None
    if not isinstance(payload, dict):
        return None
    info_hash = hashlib.sha1(
        json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    return info_hash, payload
