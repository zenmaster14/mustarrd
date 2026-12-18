"""Tables for the ARR bridge: Mustarrd as a Torznab indexer + qBittorrent client.

Kept apart from ``app_settings`` on purpose: the bridge is a fork feature, and
its own tables mean upstream changes to the settings row merge cleanly.
"""
from datetime import datetime

from sqlalchemy import Boolean, DateTime, Index, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from database import Base


class ArrSettings(Base):
    """Single-row settings for the ARR bridge."""

    __tablename__ = "arr_settings"

    id: Mapped[int] = mapped_column(primary_key=True)
    enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    # Shared secret for the Torznab ``apikey`` and the qBittorrent login/API key.
    api_key: Mapped[str] = mapped_column(String(128), default="")
    # Subfolder of Mustarrd's completed folder that Sonarr/Radarr import from.
    # Real downloads are moved into the completed folder keeping their relative
    # path, so both .strm and real files land under <completed>/<subfolder>.
    handoff_subfolder: Mapped[str] = mapped_column(String(255), default="arr")
    # What the release names claim, e.g. "1080p" + "WEB-DL". Sonarr/Radarr
    # cannot probe a .strm, so this decides the quality they record.
    quality_label: Mapped[str] = mapped_column(String(16), default="1080p")
    source_label: Mapped[str] = mapped_column(String(16), default="WEB-DL")
    write_nfo: Mapped[bool] = mapped_column(Boolean, default=True)
    catalog_refresh_hours: Mapped[int] = mapped_column(Integer, default=12)
    last_catalog_refresh: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_catalog_error: Mapped[str | None] = mapped_column(Text, nullable=True)

    def to_dict(self, include_key: bool = True) -> dict:
        return {
            "enabled": bool(self.enabled),
            "api_key": self.api_key if include_key else None,
            "handoff_subfolder": self.handoff_subfolder or "arr",
            "quality_label": self.quality_label or "1080p",
            "source_label": self.source_label or "WEB-DL",
            "write_nfo": bool(self.write_nfo),
            "catalog_refresh_hours": int(self.catalog_refresh_hours or 12),
            "last_catalog_refresh": (
                self.last_catalog_refresh.isoformat() + "Z" if self.last_catalog_refresh else None
            ),
            "last_catalog_error": self.last_catalog_error,
        }


class VodCatalogItem(Base):
    """One movie or series in a provider's On Demand catalog, cached locally.

    Sonarr checks RSS every ~15 minutes and searches whenever a show is added;
    answering from this table instead of the provider keeps the IPTV account
    from looking like a scraper.
    """

    __tablename__ = "vod_catalog"
    __table_args__ = (
        Index("ix_vod_catalog_lookup", "account_id", "kind", "item_id", unique=True),
        Index("ix_vod_catalog_tmdb", "kind", "tmdb_id"),
        Index("ix_vod_catalog_title", "kind", "clean_title"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    account_id: Mapped[int] = mapped_column(Integer, index=True)
    kind: Mapped[str] = mapped_column(String(8))  # "movie" | "series"
    item_id: Mapped[str] = mapped_column(String(64))
    name: Mapped[str] = mapped_column(String(500))
    clean_title: Mapped[str] = mapped_column(String(500))
    year: Mapped[int | None] = mapped_column(Integer, nullable=True)
    tmdb_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    container_extension: Mapped[str | None] = mapped_column(String(16), nullable=True)
    added_at: Mapped[int] = mapped_column(Integer, default=0)  # provider epoch seconds
    seen_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class ArrJob(Base):
    """One "torrent" Sonarr/Radarr handed to Mustarrd's fake qBittorrent."""

    __tablename__ = "arr_jobs"

    id: Mapped[int] = mapped_column(primary_key=True)
    hash: Mapped[str] = mapped_column(String(40), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(500))
    category: Mapped[str] = mapped_column(String(128), default="")
    mode: Mapped[str] = mapped_column(String(8), default="strm")  # "strm" | "file"
    payload_json: Mapped[str] = mapped_column(Text)
    save_path: Mapped[str] = mapped_column(String(1000))
    content_path: Mapped[str] = mapped_column(String(1000))
    # queued | downloading | completed | error
    state: Mapped[str] = mapped_column(String(16), default="queued")
    progress: Mapped[float] = mapped_column(default=0.0)
    size: Mapped[int] = mapped_column(Integer, default=0)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    download_ids_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
