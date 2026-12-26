"""株価サービス - キャッシュ付き株価データ取得"""

from datetime import date, datetime, timedelta
from math import sqrt

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.cache import (
    FOREX_TTL_SECONDS,
    PROVIDER_FAILURES,
    CacheWindow,
    allows_stale,
    cached_response,
    stale_fields,
    upsert_cache,
    upsert_cache_rows,
    write_provider_cache,
)
from app.clients.yfinance_client import YFinanceClient
from app.config import get_settings
from app.exceptions import SymbolNotFoundError
from app.market_indicators import BY_SYMBOL, USD_JPY_SYMBOL
from app.models.db_models import ProviderCache, StockPrice
from app.services import forex_service
from app.singleflight import coalesce, fetch
from app.stats import stats
from app.timeutil import utc_iso, utcnow
from app.validation import shift_years

_client = YFinanceClient()
# One download covers every chart period up to two years with indicator warm-up, and the risk periods.
HISTORY_DOWNLOAD_DAYS = 6 * 366
HISTORY_MISSING_TTL = timedelta(hours=1)


def _calculate_sma(closes: list[float], period: int) -> list[float | None]:
    """単純移動平均 (SMA) を計算"""
    sma = []
    for i in range(len(closes)):
        if i < period - 1:
            sma.append(None)
            continue
        window = closes[i - period + 1 : i + 1]
        sma.append(sum(window) / period)
    return sma


def _calculate_ema(values: list[float], period: int) -> list[float]:
    """最初の期間の単純平均を初期値とする EMA。未確定の先頭部分は返さない。"""
    if len(values) < period:
        return []
    weight = 2 / (period + 1)
    ema = [sum(values[:period]) / period]
    for value in values[period:]:
        ema.append(ema[-1] + weight * (value - ema[-1]))
    return ema


def _calculate_macd(closes: list[float]) -> dict[str, list[float | None]]:
    fast_period, slow_period, signal_period = 12, 26, 9
    fast = _calculate_ema(closes, fast_period)
    slow = _calculate_ema(closes, slow_period)
    macd = [short - long for short, long in zip(fast[slow_period - fast_period:], slow, strict=True)]
    signal = _calculate_ema(macd, signal_period)
    histogram = [value - average for value, average in zip(macd[signal_period - 1:], signal, strict=True)]
    return {
        "macd": [None] * (len(closes) - len(macd)) + macd,
        "macd_signal": [None] * (len(closes) - len(signal)) + signal,
        "macd_hist": [None] * (len(closes) - len(histogram)) + histogram,
    }


def _calculate_bollinger(closes: list[float], period: int = 20) -> dict[str, list[float | None]]:
    middle = _calculate_sma(closes, period)
    upper: list[float | None] = []
    lower: list[float | None] = []
    for index, mean in enumerate(middle):
        if mean is None:
            upper.append(None)
            lower.append(None)
            continue
        window = closes[index - period + 1:index + 1]
        deviation = 2 * sqrt(sum((value - mean) ** 2 for value in window) / period)
        upper.append(mean + deviation)
        lower.append(mean - deviation)
    return {"bb_upper": upper, "bb_middle": middle, "bb_lower": lower}


def _calculate_rsi(closes: list[float], period: int = 14) -> list[float | None]:
    """相対力指数 (RSI) を計算"""
    rsi = []
    gains = 0.0
    losses = 0.0

    for i in range(len(closes)):
        if i == 0:
            rsi.append(None)
            continue
        
        diff = closes[i] - closes[i - 1]
        if i <= period:
            if diff >= 0:
                gains += diff
            else:
                losses -= diff
            
            if i == period:
                # Wilder smoothing starts from average gains/losses, not sums.
                gains /= period
                losses /= period
                if losses == 0:
                    rsi.append(100.0)
                else:
                    rs = (gains / period) / (losses / period)
                    rsi.append(100.0 - (100.0 / (1.0 + rs)))
            else:
                rsi.append(None)
        else:
            current_gain = diff if diff >= 0 else 0.0
            current_loss = -diff if diff < 0 else 0.0
            gains = (gains * (period - 1) + current_gain) / period
            losses = (losses * (period - 1) + current_loss) / period
            
            if losses == 0:
                rsi.append(100.0)
            else:
                rs = (gains / period) / (losses / period)
                rsi.append(100.0 - (100.0 / (1.0 + rs)))
                
    return rsi


def _aggregate_history(records: list[dict], interval: str) -> list[dict]:
    """日次OHLCVを週次/月次OHLCVへ集計する"""
    if interval not in {"1wk", "1mo"}:
        return records
    if not records:
        return []

    sorted_records = sorted(records, key=lambda x: x["date"])
    grouped: dict[str, list[dict]] = {}

    for rec in sorted_records:
        dt = datetime.strptime(rec["date"], "%Y-%m-%d")
        if interval == "1wk":
            # 週次は週の開始日(月曜)単位でグルーピング
            week_start = dt - timedelta(days=dt.weekday())
            key = week_start.strftime("%Y-%m-%d")
        else:
            key = dt.strftime("%Y-%m")

        grouped.setdefault(key, []).append(rec)

    aggregated: list[dict] = []
    for key in sorted(grouped.keys()):
        bucket = grouped[key]
        first = bucket[0]
        last = bucket[-1]

        highs = [r["high"] for r in bucket if r.get("high") is not None]
        lows = [r["low"] for r in bucket if r.get("low") is not None]
        volumes = [r["volume"] for r in bucket if r.get("volume") is not None]

        aggregated.append(
            {
                "date": last["date"],
                "open": first.get("open"),
                "high": max(highs) if highs else None,
                "low": min(lows) if lows else None,
                "close": last["close"],
                "volume": int(sum(volumes)) if volumes else None,
            }
        )

    return aggregated


def quote_query(symbol):
    return (
        select(StockPrice).where(StockPrice.symbol == symbol)
        .where(StockPrice.interval == "quote")
        .order_by(StockPrice.cached_at.desc(), StockPrice.id.desc())
        .limit(1)
    )


def cached_quote(record: StockPrice) -> dict:
    indicator = BY_SYMBOL.get(record.symbol)
    metadata = {
        "name": record.quote_name, "currency": indicator.currency if indicator else record.quote_currency,
        "day_change": record.quote_day_change, "day_change_pct": record.quote_day_change_pct,
        "market_time": record.quote_market_time, "market_date": record.quote_market_date,
    }
    return {
        "symbol": record.symbol, "price": record.close, "timestamp": utc_iso(record.timestamp),
        **{key: value for key, value in metadata.items() if value is not None},
    }


def _usd_jpy_quote(rate: dict) -> dict:
    return {**rate, "symbol": USD_JPY_SYMBOL, "price": rate["rate"], "currency": "JPY"}


async def read_cached_usd_jpy_quote(db: AsyncSession) -> dict | None:
    record = await forex_service.read_cached_rate(forex_service.USD_JPY, db)
    if record is None:
        return None
    return {
        **_usd_jpy_quote(forex_service.cached_rate(record)),
        **CacheWindow(FOREX_TTL_SECONDS, forex_service.USD_JPY).metadata(record.cached_at),
    }


@coalesce
async def get_current_price(symbol: str, db: AsyncSession) -> dict:
    """現在の株価を取得（キャッシュ優先）"""
    if symbol == USD_JPY_SYMBOL:
        return _usd_jpy_quote(await forex_service.get_exchange_rate(forex_service.USD_JPY, db))
    window = CacheWindow(get_settings().cache_ttl_current_price, symbol)
    record = await db.scalar(quote_query(symbol).where(StockPrice.cached_at >= window.usable_since))
    cached = (record.cached_at, cached_quote(record)) if record is not None else None
    # Release the read session before the shared refresh opens its write session.
    await db.rollback()
    return await cached_response(f"quote:{symbol}", window, cached, lambda: refresh_quote(symbol, db))


@coalesce
async def refresh_quote(symbol: str, db: AsyncSession) -> dict:
    """Refresh the cache for both foreground requests and the warmer."""
    if symbol == USD_JPY_SYMBOL:
        return _usd_jpy_quote(await forex_service.refresh_exchange_rate(forex_service.USD_JPY, db))
    stats.log_api_call()
    data = await fetch(_client.get_current_price, symbol)

    # キャッシュに保存
    values = dict(
        symbol=symbol,
        interval="quote",
        timestamp=datetime.fromisoformat(data["timestamp"].replace("Z", "+00:00")),
        close=data["price"],
        quote_name=data.get("name"),
        quote_currency=data.get("currency"),
        quote_day_change=data.get("day_change"),
        quote_day_change_pct=data.get("day_change_pct"),
        quote_market_time=data.get("market_time"),
        quote_market_date=data.get("market_date"),
    )
    await upsert_cache(db, StockPrice, values)
    await db.commit()

    return data


def _has_cached_history(rows: list[StockPrice], start: str | None, min_cached_bars: int) -> bool:
    return bool(rows) and (
        (min_cached_bars > 0 and len(rows) >= min_cached_bars)
        or start is None
        or (rows[0].timestamp - datetime.fromisoformat(start)).days <= 7
    )


def _history_rows(rows: list[StockPrice]) -> list[dict]:
    return [
        {
            "date": row.timestamp.date().isoformat(),
            "open": row.open,
            "high": row.high,
            "low": row.low,
            "close": row.close,
            "volume": row.volume,
        }
        for row in rows
    ]


@coalesce
async def get_history(
    symbol: str,
    db: AsyncSession,
    start_date: str | None = None,
    end_date: str | None = None,
    interval: str = "1d",
    *,
    include_technicals: bool = True,
    min_cached_bars: int = 0,
) -> dict:
    """
    過去の株価データを取得（キャッシュ優先・指標計算付き）
    """
    symbol = symbol.upper()
    requested_interval = interval.lower()
    source_interval = "1d" if requested_interval in {"1wk", "1mo"} else requested_interval

    # 指標計算用に取得期間を過去へ拡張する
    fetch_start_date = start_date
    if start_date and include_technicals:
        start_dt_req = datetime.strptime(start_date, "%Y-%m-%d")
        # Requested bar frequency determines the SMA_200 warmup, even though
        # weekly/monthly prices are fetched and cached as daily bars.
        # Bound the extension to 18 years; actual provider coverage can be shorter.
        lookback_days = {"1d": 365, "1wk": 365 * 5, "1mo": 366 * 18}.get(requested_interval, 365 * 3)
        available_days = (start_dt_req - min(start_dt_req, datetime(1900, 1, 1))).days
        fetch_start_dt = start_dt_req - timedelta(days=min(available_days, lookback_days))
        fetch_start_date = fetch_start_dt.date().isoformat()

    records: list[dict] = []
    metadata = {}
    window = CacheWindow(get_settings().cache_ttl_history, symbol)
    end_day = min(date.fromisoformat(end_date), utcnow().date()) if end_date and source_interval == "1d" else None
    fetch_end_date = end_day.isoformat() if end_day is not None else end_date
    cached_records: list[StockPrice] = []
    # The start and time of the last download through today, or a null payload when there was no data.
    tracked = source_interval == "1d" and fetch_start_date is not None
    download = await db.get(ProviderCache, ("history", symbol)) if tracked else None
    downloaded_at = download.cached_at if download is not None else None
    covered_start: str | None = download.payload["start"] if download is not None and download.payload else None
    if downloaded_at is not None and covered_start is None and window.now - downloaded_at < HISTORY_MISSING_TTL:
        raise SymbolNotFoundError(symbol)

    if source_interval == "1d":
        stmt = (
            select(StockPrice)
            .where(StockPrice.symbol == symbol, StockPrice.interval == "1d", StockPrice.cached_at >= window.usable_since)
            .order_by(StockPrice.timestamp.asc())
        )
        if fetch_start_date:
            stmt = stmt.where(StockPrice.timestamp >= datetime.fromisoformat(fetch_start_date))
        else:
            # A cache warmed by longer requests can contain more data than the provider default.
            anchor = end_day or utcnow().date()
            years = get_settings().history_max_span_years
            earliest = shift_years(anchor, -years)
            if shift_years(earliest, years) < anchor:
                earliest += timedelta(days=1)
            stmt = stmt.where(StockPrice.timestamp >= datetime.combine(earliest, datetime.min.time()))
        if end_day is not None:
            stmt = stmt.where(StockPrice.timestamp <= datetime.combine(end_day, datetime.min.time()))

        cached_records = list((await db.scalars(stmt)).all())
        fresh_times = {value for value in {row.cached_at for row in cached_records} if window.is_fresh(value)}
        fresh = [row for row in cached_records if row.cached_at in fresh_times]
        # A download from an earlier start also proves that no older bars exist, e.g. before a listing.
        covered = (downloaded_at is not None and window.is_fresh(downloaded_at)
                   and covered_start is not None and fetch_start_date is not None and covered_start <= fetch_start_date)
        if (covered and (fresh or not cached_records)) or _has_cached_history(fresh, fetch_start_date, min_cached_bars):
            stats.log_cache_hit()
            records = _history_rows(fresh)
            if not records:
                raise SymbolNotFoundError(symbol)

    if not records:
        # Yahoo needs one request for any length, so ask once for everything other views will need.
        download_start, download_end = fetch_start_date, fetch_end_date
        if tracked and fetch_start_date is not None:
            floor = (utcnow().date() - timedelta(days=HISTORY_DOWNLOAD_DAYS)).isoformat()
            download_start, download_end = min(fetch_start_date, covered_start or fetch_start_date, floor), None
        stats.log_api_call()
        try:
            records = await fetch(_client.get_history, symbol, download_start, download_end, source_interval)
        except SymbolNotFoundError:
            if tracked:
                await write_provider_cache(db, "history", symbol, None)
                await db.commit()
            raise
        except PROVIDER_FAILURES as error:
            # An older cache can cover the requested dates with fewer bars for warming up indicators.
            usable = _has_cached_history(cached_records, start_date, min_cached_bars) or (
                bool(cached_records) and covered_start is not None and start_date is not None and covered_start <= start_date
            )
            if not allows_stale(error) or not usable:
                raise
            cached_at = min(row.cached_at for row in cached_records)
            if window.is_fresh(cached_at) or cached_at < window.stale_since:
                raise
            records = _history_rows(cached_records)
            metadata = stale_fields(f"history:{symbol}", cached_at, error)
        else:
            if source_interval == "1d":
                cached_at = await upsert_cache_rows(db, StockPrice, [
                    {
                        "symbol": symbol,
                        "interval": "1d",
                        "timestamp": datetime.fromisoformat(row["date"]),
                        "open": row.get("open"),
                        "high": row.get("high"),
                        "low": row.get("low"),
                        "close": row["close"],
                        "volume": row.get("volume"),
                    }
                    for row in records
                ])
                if tracked and records:
                    await write_provider_cache(db, "history", symbol, {"start": download_start}, cached_at)
                await db.commit()
            if tracked and fetch_start_date is not None:
                records = [row for row in records if fetch_start_date <= row["date"] <= (fetch_end_date or row["date"])]
                if not records:
                    raise SymbolNotFoundError(symbol)

    # 1wk/1moは日次データから再集計する
    if requested_interval in {"1wk", "1mo"}:
        records = _aggregate_history(records, requested_interval)

    # 指標の計算
    if records and include_technicals:
        closes = [r["close"] for r in records]
        sma_25 = _calculate_sma(closes, 25)
        sma_50 = _calculate_sma(closes, 50)
        sma_75 = _calculate_sma(closes, 75)
        sma_200 = _calculate_sma(closes, 200)
        rsi_14 = _calculate_rsi(closes, 14)

        for key, values in (
            ("sma_25", sma_25), ("sma_50", sma_50), ("sma_75", sma_75), ("sma_200", sma_200), ("rsi_14", rsi_14),
        ):
            for record, value in zip(records, values, strict=True):
                record[key] = round(value, 2) if value is not None else None
        for key, values in (_calculate_macd(closes) | _calculate_bollinger(closes)).items():
            for record, value in zip(records, values, strict=True):
                record[key] = round(value, 4) if value is not None else None

    # 要求されたオリジナル期間でフィルタリング
    if start_date:
        records = [r for r in records if r["date"] >= start_date]
    if end_date:
        records = [r for r in records if r["date"] <= end_date]

    return {"symbol": symbol, "history": records, **metadata}
