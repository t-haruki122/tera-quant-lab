"""Historical simulation at today's portfolio weights, in JPY."""

import asyncio
from bisect import bisect_right
from collections import OrderedDict
from dataclasses import dataclass
from datetime import date, timedelta
from math import isfinite, sqrt

import numpy as np
from sqlalchemy.ext.asyncio import AsyncSession

from app.cache import PROVIDER_FAILURES
from app.config import get_settings
from app.exceptions import SymbolNotFoundError
from app.market_indicators import USD_JPY_SYMBOL
from app.services import fund_service, portfolio_snapshot_service, stock_service, watchlist_service
from app.services.investment_quotes import Bind
from app.services.price_history_quality import PriceHistoryQuality, Prices, filter_price_history
from app.singleflight import SingleFlight
from app.timeutil import JST, utcnow
from app.validation import RiskPeriod, fund_code, shift_years

MIN_OBSERVATIONS = 60
MATRIX_LIMIT = 15
MAX_FILL_DAYS = 3
ANNUAL_DAYS = 252
SHORT_HISTORY_RATIO = 0.1
MAX_EXCLUDED_RATIO = 0.5
BENCHMARKS = {"^N225": "JPY", "ACWI": "USD"}
PROXIES = {
    "0331418A": ("ACWI", "USD"),
    "03311187": ("SPY", "USD"),
    "03317172": ("1306.T", "JPY"),
}
# US equity, Japanese equity, all equity, and foreign FX fractions.
FUND_EXPOSURES = {
    "0331418A": (0.65, 0.05, 1.0, 0.95),
    "03311187": (1.0, 0.0, 1.0, 1.0),
    "03317172": (0.0, 1.0, 1.0, 0.0),
}
SCENARIOS = (
    ("yen_up", "円高10%", 3, -0.10, 0.0),
    ("us_equities", "米国株−20%", 0, 0.0, -0.20),
    ("jp_equities", "日本株−20%", 1, 0.0, -0.20),
    ("global_equities", "全世界株−20%", 2, 0.0, -0.20),
    ("us_equities_yen_up", "米国株−20% かつ 円高10%", 0, -0.10, -0.20),
)
flight = SingleFlight()
type CacheKey = tuple[Bind, int, int, RiskPeriod, date]
_cache: OrderedDict[CacheKey, tuple[portfolio_snapshot_service.PortfolioState, dict]] = OrderedDict()


@dataclass(frozen=True)
class Position:
    symbol: str
    name: str
    currency: str | None
    value: float | None


@dataclass(frozen=True)
class PriceSource:
    symbol: str
    currency: str | None
    label: str


class PortfolioChanged(Exception):
    pass


def clean_prices(rows: list[dict], day_key: str, price_key: str) -> Prices:
    prices = {}
    for row in rows:
        price = row[price_key]
        if price is not None and isfinite(price) and price > 0:
            day = row[day_key]
            prices[date.fromisoformat(day) if isinstance(day, str) else day] = float(price)
    return prices


def price_quality_notes(symbol: str, quality: PriceHistoryQuality, start: date, end: date) -> tuple[int, list[str]]:
    excluded = sum(start <= day <= end for day in quality.excluded)
    moves = [day for day in quality.large_moves if start <= day <= end]
    notes = []
    if excluded:
        notes.append(f"{symbol}：異常値を{excluded}件除外しました（株価・基準価額・為替データの不整合の可能性）。")
    if moves:
        notes.append(f"{symbol}：元の水準への反転を確認できない40%超の価格変動が{len(moves)}件ありました"
                     f"（初回 {moves[0]}、分割やデータの不整合の可能性）。価格はそのまま使用しています。")
    return excluded, notes


def choose_source(position: Position, nav: Prices, start: date, end: date) -> PriceSource:
    code = fund_code(position.symbol)
    if code is None:
        return PriceSource(position.symbol, position.currency, "実データ")
    weekdays = sum((start + timedelta(days=offset)).weekday() < 5 for offset in range((end - start).days + 1))
    if (nav and len(nav) >= weekdays * 0.75
            and min(nav) <= start + timedelta(days=7) and max(nav) >= end - timedelta(days=7)):
        return PriceSource(position.symbol, "JPY", "実データ")
    if code in PROXIES:
        symbol, currency = PROXIES[code]
        return PriceSource(symbol, currency, f"代替指標: {symbol}")
    return PriceSource(position.symbol, "JPY", "実データ")


def filled(prices: Prices, days: list[date]) -> np.ndarray:
    known = sorted(prices)
    values = []
    for day in days:
        index = bisect_right(known, day) - 1
        previous = known[index] if index >= 0 else None
        values.append(prices[previous] if previous is not None and (day - previous).days <= MAX_FILL_DAYS else np.nan)
    return np.asarray(values, dtype=float)


def jpy_prices(source: PriceSource, prices: dict[str, Prices], days: list[date], fx: np.ndarray) -> np.ndarray:
    local = filled(prices.get(source.symbol, {}), days)
    if source.currency == "JPY":
        return local
    return local * fx if source.currency == "USD" else np.full(len(days), np.nan)


def daily_returns(levels: np.ndarray, days: list[date]) -> np.ndarray:
    with np.errstate(invalid="ignore", divide="ignore", over="ignore"):
        changes = levels[1:] / levels[:-1] - 1
    # Do not turn a multi-day price gap into a daily return.
    close_dates = np.asarray([(end - start).days <= MAX_FILL_DAYS + 1
                              for start, end in zip(days, days[1:], strict=False)], dtype=bool)
    return np.where(close_dates & np.isfinite(changes), changes, np.nan)


def exposure(position: Position) -> tuple[str, tuple[float, float, float, float]]:
    if (code := fund_code(position.symbol)) is not None:
        return "投資信託", FUND_EXPOSURES.get(code, (0.0, 0.0, 0.0, 0.0))
    if position.currency == "USD":
        return "個別株", (1.0, 0.0, 1.0, 1.0)
    if position.currency == "JPY":
        return "個別株", (0.0, 1.0, 1.0, 0.0)
    return "個別株", (0.0, 0.0, 0.0, 0.0)


def stress_results(positions: list[Position], total: float) -> list[dict]:
    exposures = [(pos.value or 0.0, *exposure(pos)) for pos in positions]
    output = []
    for key, label, region, fx_shock, stock_shock in SCENARIOS:
        effects: dict[str, float] = {"個別株": 0.0, "投資信託": 0.0, "現金": 0.0}
        for amount, asset, fractions in exposures:
            share = fractions[region]
            # In the combined scenario, the entire US equity slice is also subject to FX.
            impact = stock_shock * share + fx_shock * fractions[3] + stock_shock * fx_shock * share
            effects[asset] += amount * impact
        change = sum(effects.values())
        output.append({
            "key": key, "label": label, "change_jpy": change,
            "change_pct": change / total * 100 if total > 0 else None,
            "by_asset_class": [{"label": asset, "change_jpy": value, "change_pct": value / total * 100 if total > 0 else None}
                               for asset, value in effects.items()],
        })
    return output


def correlation(left: np.ndarray, right: np.ndarray) -> float | None:
    scale = np.linalg.norm(left) * np.linalg.norm(right)
    return float(np.clip(left @ right / scale, -1, 1)) if scale > 0 else None


def benchmark_stats(symbol: str, portfolio: np.ndarray, benchmark: np.ndarray) -> dict:
    available = np.isfinite(benchmark)
    count = int(available.sum())
    result: dict = {"symbol": symbol, "beta": None, "correlation": None, "observation_count": count}
    if count >= MIN_OBSERVATIONS:
        left, right = portfolio[available], benchmark[available]
        left, right = left - left.mean(), right - right.mean()
        variance = right @ right
        result.update(beta=float(left @ right / variance) if variance > 0 else None,
                      correlation=correlation(left, right))
    return result


def path_metrics(returns: np.ndarray, days: list[date], first_day: date, total: float) -> dict:
    curve = np.r_[1.0, np.cumprod(1 + returns)]
    drawdowns = curve / np.maximum.accumulate(curve) - 1
    trough = int(drawdowns.argmin())
    peak = int(curve[:trough + 1].argmax())
    curve_days = [first_day, *days]
    worst = int(returns.argmin())
    # A month is 21 aligned trading returns.
    monthly = curve[21:] / curve[:-21] - 1
    worst_month = int(monthly.argmin())
    loss = max(0.0, -float(np.quantile(returns, 0.05)))
    return {
        "max_drawdown": {"pct": float(drawdowns[trough] * 100), "peak_date": curve_days[peak],
                         "trough_date": curve_days[trough]},
        "worst_day": {"pct": float(returns[worst] * 100), "date": days[worst]},
        "worst_month": {"pct": float(monthly[worst_month] * 100), "start_date": curve_days[worst_month],
                        "end_date": curve_days[worst_month + 21]},
        "var_95_1d": {"loss_pct": loss * 100, "loss_jpy": loss * total},
    }


def analyze(
    positions: list[Position], sources: dict[str, PriceSource], prices: dict[str, Prices],
    total: float, start: date, end: date,
) -> dict:
    active = [pos for pos in positions if pos.value is None or pos.value > 0]
    # Keep dates whose closes are filtered out below, so that the fill and return
    # alignment handle those gaps. Benchmarks do not set the calendar.
    observed_prices = prices
    quality = {symbol: filter_price_history(history) for symbol, history in prices.items()}
    prices = {symbol: result.prices for symbol, result in quality.items()}
    reports = {symbol: price_quality_notes(symbol, result, start, end) for symbol, result in quality.items()}
    # One recent purchase must not shorten the window for every other holding.
    tolerance = (end - start).days * SHORT_HISTORY_RATIO
    first_dates = {}
    for pos in active:
        source = sources[pos.symbol]
        usable = [day for day in prices.get(source.symbol, {}) if start <= day <= end]
        if usable:
            first_dates[pos.symbol] = min(usable)
    short = [pos for pos in active if pos.symbol in first_dates
             and (first_dates[pos.symbol] - start).days > tolerance]
    invested = sum(pos.value or 0.0 for pos in positions)
    short_value = sum(pos.value or 0.0 for pos in short)
    remaining = [pos for pos in active if pos not in short]
    # Without most of the portfolio the metrics would describe something else.
    fallback = bool(short) and (not remaining or short_value > invested * MAX_EXCLUDED_RATIO)
    excluded_positions = [] if fallback else short
    included = [pos for pos in active if pos not in excluded_positions]
    excluded_value = sum(pos.value or 0.0 for pos in excluded_positions)
    metric_total = total - excluded_value
    days = sorted({day for pos in included for day in observed_prices.get(sources[pos.symbol].symbol, {})
                   if start <= day <= end})
    fx_notes = reports.get(USD_JPY_SYMBOL, (0, []))[1]
    fx = filled(prices.get(USD_JPY_SYMBOL, {}), days)
    returns = [daily_returns(jpy_prices(sources[pos.symbol], prices, days, fx), days) for pos in included]
    valid = np.all(np.isfinite(returns), axis=0) if returns else np.zeros(max(len(days) - 1, 0), dtype=bool)
    indices = np.flatnonzero(valid)
    count = len(indices)
    covered = [days[index + 1] for index in indices]
    complete = all(pos.value is not None for pos in positions)
    hhi = sum(((pos.value or 0.0) / invested)**2 for pos in positions) if complete and invested > 0 else None
    metrics: dict = dict.fromkeys(("volatility_pct", "max_drawdown", "worst_day", "worst_month", "var_95_1d"))
    metrics.update(hhi=hhi, effective_holdings=1 / hhi if hhi else None,
                   benchmarks=[benchmark_stats(symbol, np.asarray([]), np.asarray([])) for symbol in BENCHMARKS])
    holdings = {}
    for pos in positions:
        source = sources[pos.symbol]
        excluded, data_notes = reports.get(source.symbol, (0, []))
        holdings[pos.symbol] = {
            "symbol": pos.symbol, "name": pos.name, "value_jpy": pos.value,
            "weight_pct": pos.value / total * 100 if pos.value is not None and total > 0 else None,
            "volatility_pct": None, "risk_contribution_pct": None,
            "data_source": source.label, "excluded_price_points": excluded,
            "data_notes": data_notes + fx_notes if source.currency == "USD" else data_notes,
        }
    top = included[:MATRIX_LIMIT]
    matrix = {"symbols": [pos.symbol for pos in top], "values": [], "omitted_count": max(0, len(included) - len(top))}
    holding_sources = {source.symbol for source in sources.values()}
    if any(source.currency == "USD" for source in sources.values()):
        holding_sources.add(USD_JPY_SYMBOL)
    notes = [note for symbol in (*BENCHMARKS, USD_JPY_SYMBOL) if symbol not in holding_sources
             for note in reports.get(symbol, (0, []))[1]]
    if not complete:
        notes.append("評価額を取得できない保有銘柄があります。比率と感応度は取得できた評価額と現金に基づきます。")
    if count < MIN_OBSERVATIONS:
        notes.append(f"共通の観測値が{MIN_OBSERVATIONS}件未満のため、時系列のリスク指標を表示できません。")
    if matrix["omitted_count"]:
        notes.append(f"相関行列は評価額上位{MATRIX_LIMIT}銘柄までです。")
    if any(fund_code(pos.symbol) and fund_code(pos.symbol) not in FUND_EXPOSURES for pos in positions):
        notes.append("地域・通貨配分の仮定がない投資信託は感応度に反映していません。")
    if count >= MIN_OBSERVATIONS:
        aligned = np.asarray(returns)[:, valid]
        centered = aligned - aligned.mean(axis=1, keepdims=True)
        scale = sqrt(ANNUAL_DAYS / (count - 1)) * 100
        for pos, row in zip(included, centered, strict=True):
            holdings[pos.symbol]["volatility_pct"] = float(np.linalg.norm(row) * scale)
        matrix["values"] = [[correlation(left, right) for right in centered[:MATRIX_LIMIT]]
                            for left in centered[:MATRIX_LIMIT]]
        if complete and metric_total > 0:
            weights = np.asarray([(pos.value or 0.0) / metric_total for pos in included])
            portfolio = weights @ aligned
            deviations = weights @ centered
            variance = deviations @ deviations
            metrics["volatility_pct"] = float(sqrt(variance) * scale)
            metrics.update(path_metrics(portfolio, covered, days[indices[0]], metric_total))
            for pos, weight, row in zip(included, weights, centered, strict=True):
                holdings[pos.symbol]["risk_contribution_pct"] = (
                    float(weight * (row @ deviations) / variance * 100) if variance > 0 else None
                )
            metrics["benchmarks"] = [
                benchmark_stats(symbol, portfolio, daily_returns(
                    jpy_prices(PriceSource(symbol, currency, ""), prices, days, fx), days,
                )[valid])
                for symbol, currency in BENCHMARKS.items()
            ]
    excluded_holdings = [{"symbol": pos.symbol, "name": pos.name,
                          "weight_pct": pos.value / total * 100 if pos.value is not None and total > 0 else None,
                          "first_date": first_dates[pos.symbol]} for pos in excluded_positions]
    excluded_holdings.sort(key=lambda item: (item["weight_pct"] is None, -(item["weight_pct"] or 0)))
    coverage_notes = []
    if fallback:
        limiting = "、".join(f"{pos.symbol}（{first_dates[pos.symbol]}）" for pos in short)
        coverage_notes.append(f"選択期間より計算期間が短くなっています。価格データの開始日が遅い銘柄: {limiting}。")
    else:
        for item in excluded_holdings:
            weight = f"{item['weight_pct']:.1f}%" if item["weight_pct"] is not None else "比率不明"
            coverage_notes.append(f"{item['symbol']}（{weight}）は価格データが {item['first_date']} からのため、"
                                  "過去の値動きを使う指標から除いています。")
    if not fallback and covered and (covered[0] - start).days > tolerance:
        coverage_notes.append("選択期間より計算期間が短くなっています。")
    return {
        "total_value_jpy": total, "observation_count": count,
        "requested_from_date": start, "excluded_holdings": excluded_holdings, "coverage_notes": coverage_notes,
        "from_date": covered[0] if covered else None, "to_date": covered[-1] if covered else None,
        "metrics": metrics, "holdings": list(holdings.values()),
        "stress": stress_results(positions, total),
        "stress_method": "単純感応度（瞬時の価格・為替変動。相関は使用しません）",
        "correlation": matrix, "notes": notes,
    }


async def load_prices(
    positions: list[Position], bind: Bind, start: date, end: date,
) -> tuple[dict[str, PriceSource], dict[str, Prices], list[str]]:
    if not positions:
        return {}, {}, []
    prices: dict[str, Prices] = {}
    sources = {}
    async with AsyncSession(bind=bind) as db:
        for pos in positions:
            code = fund_code(pos.symbol)
            nav: Prices = {}
            if code is not None:
                nav = {day: price for day, price in clean_prices(
                    await fund_service.history(code, db), "base_date", "nav",
                ).items() if start <= day <= end}
            sources[pos.symbol] = choose_source(pos, nav, start, end)
            if code is not None and sources[pos.symbol].symbol == pos.symbol:
                prices[pos.symbol] = nav

    symbols = dict(BENCHMARKS) | {
        source.symbol: source.currency for source in sources.values() if source.symbol not in prices
    }
    symbols[USD_JPY_SYMBOL] = "JPY"
    limit = asyncio.Semaphore(min(4, get_settings().watchlist_summary_concurrency))

    async def load(symbol: str) -> tuple[str, Prices, bool]:
        async with limit, AsyncSession(bind=bind) as db:
            try:
                result = await stock_service.get_history(
                    symbol, db, (start - timedelta(days=MAX_FILL_DAYS)).isoformat(), end.isoformat(),
                    include_technicals=False,
                )
            except (*PROVIDER_FAILURES, SymbolNotFoundError):
                return symbol, {}, False
            return symbol, clean_prices(result["history"], "date", "close"), bool(result.get("stale"))

    notes = []
    for symbol, history, stale in await asyncio.gather(*(load(symbol) for symbol in symbols)):
        prices[symbol] = history
        if not history:
            notes.append(f"{symbol} の価格履歴を取得できませんでした。")
        elif stale:
            notes.append(f"{symbol} の価格履歴には保存済みのデータを使用しています。")
    return sources, prices, notes


async def compute(key: CacheKey, expected: portfolio_snapshot_service.PortfolioState) -> dict:
    bind, user_id, list_id, period, today = key
    concurrency = min(4, get_settings().watchlist_summary_concurrency)
    async with AsyncSession(bind=bind) as db:
        summary = await watchlist_service.get_list_summary(user_id, list_id, db, concurrency, cached=True, holdings_only=True)
        valuation = summary["portfolio"] or {}
        if (valuation.get("excluded") or (valuation.get("usd_jpy") or {}).get("stale")
                or any(item.get("stale") for item in summary["items"])):
            summary = await watchlist_service.get_list_summary(
                user_id, list_id, db, concurrency, cached=False, holdings_only=True,
            )
    if portfolio_snapshot_service.summary_state(summary) != expected:
        raise PortfolioChanged
    portfolio = summary["portfolio"] or {}
    positions = sorted([
        Position(item["symbol"], item.get("name") or item["symbol"], item.get("currency"), item.get("value_jpy"))
        for item in summary["items"]
    ], key=lambda pos: (pos.value is None, -(pos.value or 0.0), pos.symbol))
    start, end = shift_years(today, -int(period[0])), today - timedelta(days=1)
    sources, prices, notes = await load_prices(positions, bind, start, end)
    result = analyze(positions, sources, prices, portfolio.get("total_value_jpy", 0), start, end)
    notes.extend(f"{item['symbol']} · {item['reason']}" for item in portfolio.get("excluded", []))
    if any(item.get("stale") for item in summary["items"]) or (portfolio.get("usd_jpy") or {}).get("stale"):
        notes.append("現在の評価額の一部に保存済みの価格や為替を使用しています。")
    result["notes"].extend(notes)
    return {"list_id": list_id, "period": period, "as_of": today, **result}


async def get_risk(user_id: int, list_id: int, period: RiskPeriod, db: AsyncSession) -> dict:
    today = utcnow().astimezone(JST).date()
    key = (db.bind, user_id, list_id, period, today)
    for _ in range(3):
        expected = await portfolio_snapshot_service.read_state(user_id, list_id, db)
        cached = _cache.get(key)
        if cached is not None and cached[0] == expected:
            _cache.move_to_end(key)
            return cached[1]
        await db.rollback()
        try:
            result = await flight.run((key, expected), lambda state=expected: compute(key, state))
        except PortfolioChanged:
            continue
        # A write may have committed while the prices were being loaded.
        if await portfolio_snapshot_service.read_state(user_id, list_id, db) != expected:
            await db.rollback()
            continue
        _cache[key] = (expected, result)
        _cache.move_to_end(key)
        if len(_cache) > 256:
            _cache.popitem(last=False)
        return result
    raise PortfolioChanged
