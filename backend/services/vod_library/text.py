"""Provider titles → display titles, sort keys and search keys."""
import re
import unicodedata
from typing import Optional, Tuple

# Provider list names carry tags in front: "EN - ", "|EN| ", "[4K] ", "NF - ".
_PREFIX_RE = re.compile(
    r"^\s*(?:\|[^|]{1,12}\||\[[^\]]{1,12}\]|\([A-Z0-9+]{1,6}\)|[A-Z0-9][A-Z0-9+&-]{0,5}\s+[-|]\s+)\s*"
)
_YEAR_TAIL_RE = re.compile(r"\s*[\(\[]\s*((?:19|20)\d{2})\s*[\)\]]\s*$|\s+-\s+((?:19|20)\d{2})\s*$")
_TRAILING_TAG_RE = re.compile(r"\s*[\[\(](?:multi[- ]?sub|multi|sub|dub|vostfr|4k|uhd|hd|fhd|sd)[\]\)]\s*$", re.I)
_ARTICLE_RE = re.compile(r"^(?:the|a|an)\s+")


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


def fold(text: Optional[str]) -> str:
    """Lowercase, accent-free, punctuation as spaces."""
    value = unicodedata.normalize("NFKD", text or "")
    value = "".join(ch for ch in value if not unicodedata.combining(ch)).lower()
    value = value.replace("&", " and ")
    return re.sub(r"[^a-z0-9]+", " ", value).strip()


def sort_key(title: Optional[str]) -> str:
    return _ARTICLE_RE.sub("", fold(title))


def same_title(a: Optional[str], b: Optional[str]) -> bool:
    return bool(a and b) and sort_key(a) == sort_key(b)
