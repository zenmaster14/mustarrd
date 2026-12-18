"""v2 On Demand library: a local copy of each provider's movie and show catalog.

Browsing On Demand used to ask the provider on every click and load posters
straight from its image hosts. These tables hold the catalog locally so the
pages are answered from SQLite, with posters served from a disk cache.
"""
from datetime import datetime

from sqlalchemy import Boolean, DateTime, Float, Index, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from database import Base


class VodLibrarySettings(Base):
    """Single row. The TMDB key itself lives in app_settings (Poster Art)."""

    __tablename__ = "vod_library_settings"

    id: Mapped[int] = mapped_column(primary_key=True)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    # Full movie/show list sync.
    sync_interval_hours: Mapped[int] = mapped_column(Integer, default=24)
    # Background fill of episode lists: one provider request per this many seconds.
    provider_request_seconds: Mapped[int] = mapped_column(Integer, default=15)
    fetch_episodes: Mapped[bool] = mapped_column(Boolean, default=True)
    match_tmdb: Mapped[bool] = mapped_column(Boolean, default=True)
    prefetch_posters: Mapped[bool] = mapped_column(Boolean, default=True)


class VodCategory(Base):
    __tablename__ = "vod_categories"
    __table_args__ = (Index("ix_vod_categories_key", "account_id", "kind", "category_id", unique=True),)

    id: Mapped[int] = mapped_column(primary_key=True)
    account_id: Mapped[int] = mapped_column(Integer, index=True)
    kind: Mapped[str] = mapped_column(String(8))  # "movie" | "series"
    category_id: Mapped[str] = mapped_column(String(64))
    name: Mapped[str] = mapped_column(String(255))
    position: Mapped[int] = mapped_column(Integer, default=0)


class VodItem(Base):
    __tablename__ = "vod_items"
    __table_args__ = (
        Index("ix_vod_items_key", "account_id", "kind", "item_id", unique=True),
        Index("ix_vod_items_browse", "account_id", "kind", "category_id", "position"),
        Index("ix_vod_items_title", "account_id", "kind", "sort_title"),
        Index("ix_vod_items_tmdb_status", "tmdb_status"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    account_id: Mapped[int] = mapped_column(Integer)
    kind: Mapped[str] = mapped_column(String(8))
    item_id: Mapped[str] = mapped_column(String(64))
    category_id: Mapped[str | None] = mapped_column(String(64), nullable=True)

    # From the provider's list (refreshed every sync).
    name: Mapped[str] = mapped_column(String(500))          # as the provider lists it
    title: Mapped[str] = mapped_column(String(500))         # tags and year removed
    sort_title: Mapped[str] = mapped_column(String(500))    # lowercase, no leading article
    search_text: Mapped[str] = mapped_column(String(1000))  # accent-free, for LIKE search
    year: Mapped[int | None] = mapped_column(Integer, nullable=True)
    rating: Mapped[float | None] = mapped_column(Float, nullable=True)
    provider_image: Mapped[str | None] = mapped_column(Text, nullable=True)
    container_extension: Mapped[str | None] = mapped_column(String(16), nullable=True)
    direct_source: Mapped[str | None] = mapped_column(Text, nullable=True)
    provider_tmdb_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    position: Mapped[int] = mapped_column(Integer, default=0)        # order in the provider's list
    added_at: Mapped[int] = mapped_column(Integer, default=0)        # provider epoch seconds
    modified_at: Mapped[int] = mapped_column(Integer, default=0)     # series last_modified
    first_seen_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    list_json: Mapped[str | None] = mapped_column(Text, nullable=True)  # the provider's list entry

    # TMDB match (filled in the background). status: pending | matched | none
    tmdb_status: Mapped[str] = mapped_column(String(8), default="pending")
    tmdb_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    tmdb_poster_path: Mapped[str | None] = mapped_column(String(255), nullable=True)
    poster_cached: Mapped[bool] = mapped_column(Boolean, default=False)

    # Details (filled in the background for shows, on first open for movies).
    info_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    info_fetched_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    info_modified_at: Mapped[int | None] = mapped_column(Integer, nullable=True)


class VodSyncState(Base):
    """Per-account sync bookkeeping."""

    __tablename__ = "vod_sync_state"

    id: Mapped[int] = mapped_column(primary_key=True)
    account_id: Mapped[int] = mapped_column(Integer, unique=True)
    last_sync_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_sync_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    last_added: Mapped[int] = mapped_column(Integer, default=0)
    last_removed: Mapped[int] = mapped_column(Integer, default=0)


class VodStrmRecord(Base):
    """A title someone made .strm files for, for the badge in the grid."""

    __tablename__ = "vod_strm_records"
    __table_args__ = (Index("ix_vod_strm_key", "account_id", "kind", "item_id", unique=True),)

    id: Mapped[int] = mapped_column(primary_key=True)
    account_id: Mapped[int] = mapped_column(Integer)
    kind: Mapped[str] = mapped_column(String(8))
    item_id: Mapped[str] = mapped_column(String(64))
    files: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
