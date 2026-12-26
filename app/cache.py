"""SQLite cache upserts and bounded, cache-only retention cleanup."""

import logging
import time
from collections.abc import Awaitable, Callable
from copy import deepcopy
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import delete
from sqlalchemy.dialects.sqlite import insert

from app.config import get_settings
from app.exceptions import ExternalAPIError, RateLimitError, SymbolNotFoundError
from app.market_hours import closed_since
from app.models.db_models import CompanyProfile, Financial, Indicator, News, ProviderCache, StockPrice
from app.stats import stats
from app.timeutil import to_db, utc_iso

logger = logging.getLogger(__name__)
PROVIDER_FAILURES = (ExternalAPIError, RateLimitError)
FOREX_TTL_SECONDS = 3600
PROVIDER_TTL_SECONDS = 7 * 86400
MISSING_TTL_SECONDS = 86400

CACHE_KEYS = {
    StockPrice: ("symbol", "timestamp", "interval"),
    Financial: ("symbol",),
    News: ("symbol", "url"),
    CompanyProfile: ("symbol",),
    Indicator: ("symbol",),
}
_last_purge: dict[str, float] = {}


class CacheWindow:
    """Freshness of cached rows. A symbol keeps its quotes fresh while its market is closed."""

    def __init__(self, ttl_seconds: int, symbol: str | None = None):
        self.symbol = symbol
        self.now = to_db()
        self.fresh_since = self.now - timedelta(seconds=ttl_seconds)
        self.stale_since = self.fresh_since - timedelta(days=get_settings().cache_stale_max_days)
        # Rows from before a weekend can still be fresh when stale data is disabled.
        self.usable_since = min(self.stale_since, self.now - timedelta(days=4)) if symbol else self.stale_since

    def is_fresh(self, cached_at: datetime) -> bool:
        return cached_at >= self.fresh_since or (
            self.symbol is not None and closed_since(self.symbol, cached_at, self.now)
        )

    def metadata(self, cached_at: datetime) -> dict:
        return {"stale": not self.is_fresh(cached_at), "cached_at": utc_iso(cached_at)}


def stale_fields(key: str, cached_at: datetime, error: Exception) -> dict[str, Any]:
    logger.warning("Serving stale cache for %s (cached_at=%s): %s", key, utc_iso(cached_at), error)
    stats.log_cache_hit()
    return {"stale": True, "cached_at": utc_iso(cached_at)}


def allows_stale(error: ExternalAPIError | RateLimitError) -> bool:
    return isinstance(error, RateLimitError) or error.allow_stale


async def cached_response(
    key: str,
    window: CacheWindow,
    cached: tuple[datetime, dict] | None,
    refresh: Callable[[], Awaitable[dict]],
) -> dict:
    if cached is not None and window.is_fresh(cached[0]):
        stats.log_cache_hit()
        return cached[1]
    try:
        return await refresh()
    except PROVIDER_FAILURES as error:
        if not allows_stale(error) or cached is None or cached[0] < window.stale_since:
            raise
        return {**cached[1], **stale_fields(key, cached[0], error)}


async def purge_cache(db, *, force=False):
    key = str(db.bind.url)
    now = time.monotonic()
    if not force and now - _last_purge.get(key, float("-inf")) < 3600:
        return
    # Reserve before yielding so concurrent writers cannot all run the purge.
    previous = _last_purge.get(key)
    _last_purge[key] = now
    try:
        settings = get_settings()
        cached_at = to_db()
        retention = timedelta(days=settings.cache_retention_days)
        stale_window = timedelta(days=settings.cache_stale_max_days)
        ttls = {
            StockPrice: max(settings.cache_ttl_current_price, settings.cache_ttl_history, FOREX_TTL_SECONDS),
            Financial: settings.cache_ttl_financials,
            News: settings.cache_ttl_news,
            CompanyProfile: settings.cache_ttl_history,
            Indicator: settings.cache_ttl_history,
            ProviderCache: PROVIDER_TTL_SECONDS,
        }
        for model, ttl in ttls.items():
            cutoff = cached_at - max(retention, timedelta(seconds=ttl) + stale_window)
            await db.execute(delete(model).where(model.cached_at < cutoff))
    except BaseException:
        if previous is None:
            _last_purge.pop(key, None)
        else:
            _last_purge[key] = previous
        raise


async def upsert_cache(db, model, values):
    await upsert_cache_rows(db, model, [values])


async def upsert_cache_rows(db, model, rows):
    if not rows:
        return None
    await purge_cache(db)
    cached_at = to_db()
    values = []
    for row in rows:
        normalized = {**row, "symbol": row["symbol"].upper(), "cached_at": cached_at}
        if "timestamp" in normalized:
            normalized["timestamp"] = to_db(normalized["timestamp"])
        values.append(normalized)
    stmt = insert(model.__table__)
    updates = {key: getattr(stmt.excluded, key) for key in values[0] if key != "id"}
    await db.execute(stmt.on_conflict_do_update(index_elements=CACHE_KEYS[model], set_=updates), values)
    return cached_at


async def write_provider_cache(db, kind: str, key: str, payload: dict | None, cached_at: datetime | None = None) -> None:
    """A null payload records that the provider has no data for the key."""
    stmt = insert(ProviderCache).values(kind=kind, key=key, payload=payload, cached_at=cached_at or to_db())
    await db.execute(stmt.on_conflict_do_update(
        index_elements=["kind", "key"],
        set_={"payload": stmt.excluded.payload, "cached_at": stmt.excluded.cached_at},
    ))


async def provider_cached(db, kind: str, symbol: str, load: Callable[[], Awaitable[dict]]) -> dict:
    """Keep slow-changing provider data for a week and a missing symbol for a day."""
    row = await db.get(ProviderCache, (kind, symbol))
    payload, cached_at = (deepcopy(row.payload), row.cached_at) if row is not None else (None, None)
    window = CacheWindow(PROVIDER_TTL_SECONDS if payload is not None else MISSING_TTL_SECONDS)
    if cached_at is not None and window.is_fresh(cached_at):
        stats.log_cache_hit()
        if payload is None:
            raise SymbolNotFoundError(symbol)
        return payload
    # Do not hold a read transaction during the provider call.
    await db.rollback()
    stats.log_api_call()
    try:
        data = await load()
    except SymbolNotFoundError:
        await write_provider_cache(db, kind, symbol, None)
        await db.commit()
        raise
    except PROVIDER_FAILURES as error:
        if payload is None or cached_at is None or not allows_stale(error) or cached_at < window.stale_since:
            raise
        return {**payload, **stale_fields(f"{kind}:{symbol}", cached_at, error)}
    await write_provider_cache(db, kind, symbol, data)
    await db.commit()
    return data
