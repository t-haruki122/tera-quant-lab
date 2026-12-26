"""Quote helpers for watchlist valuation and market summaries."""

import logging
from math import isfinite

from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, AsyncSession

from app.cache import FOREX_TTL_SECONDS, PROVIDER_FAILURES, CacheWindow
from app.exceptions import SymbolNotFoundError
from app.services import forex_service

logger = logging.getLogger(__name__)
type Bind = AsyncEngine | AsyncConnection | None


def finite(value: float | None) -> float | None:
    return value if value is not None and isfinite(value) else None


async def fetch_usd_jpy(bind: Bind) -> dict:
    try:
        async with AsyncSession(bind=bind) as db:
            return await forex_service.get_exchange_rate(forex_service.USD_JPY, db)
    except (*PROVIDER_FAILURES, SymbolNotFoundError):
        return {}
    except Exception:
        logger.exception("USD/JPY lookup failed")
        return {}


async def cached_usd_jpy(db: AsyncSession) -> dict:
    row = await forex_service.read_cached_rate(forex_service.USD_JPY, db)
    if row is None:
        return {}
    return {"rate": row.close, **CacheWindow(FOREX_TTL_SECONDS, forex_service.USD_JPY).metadata(row.cached_at)}
