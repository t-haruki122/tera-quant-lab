import asyncio
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import Mock

import pandas as pd
import pytest
from sqlalchemy import select

from app import database
from app.clients import yfinance_client
from app.models.db_models import CompanyProfile, Financial, StockPrice
from app.schemas.stock import FinancialHistoryResponse
from app.services import stock_service
from app.timeutil import to_db, utcnow


@pytest.mark.parametrize("interval,lookback", [("1wk", 365 * 5), ("1mo", 366 * 18)])
def test_aggregated_indicators_warmup_trimming_and_cache(monkeypatch, async_db, interval, lookback):
    engine, sessions = async_db
    start, end = "2024-01-01", "2024-02-29"
    fetched = []

    def external(symbol, from_date, to_date, source):
        assert source == "1d"
        assert from_date == (datetime(2024, 1, 1) - timedelta(days=lookback)).strftime("%Y-%m-%d")
        # Daily records with a trend and varying week/month lengths distinguish
        # SMA of aggregated closes from an SMA calculated on the daily source.
        to_date = to_date or utcnow().date().isoformat()
        rows = [dict(date=date.strftime("%Y-%m-%d"), open=i + 10, high=i + 12, low=i + 9,
                     close=i + 11, volume=100) for i, date in enumerate(pd.date_range(from_date, to_date, freq="B"))]
        fetched.extend(rows)
        return rows

    fake = Mock(side_effect=external)
    monkeypatch.setattr(stock_service._client, "get_history", fake)

    async def scenario():
        await database.init_db()

        async def request(symbol="x", requested_interval=interval, until=end):
            async with sessions() as session:
                return await stock_service.get_history(symbol, session, start, until, requested_interval)

        # Normalised symbol/interval and distinct sessions still share one flight.
        results = await asyncio.gather(*(request("x" if i % 2 else "X", interval.upper()) for i in range(3)))
        assert all(result == results[0] for result in results)
        fake.assert_called_once()
        result = results[0]
        aggregated = stock_service._aggregate_history([bar for bar in fetched if bar["date"] <= end], interval)
        closes = [row["close"] for row in aggregated]
        # Independent explicit expectations for all returned SMA windows.
        for row in result["history"]:
            assert start <= row["date"] <= end
            index = next(i for i, bar in enumerate(aggregated) if bar["date"] == row["date"])
            assert index >= 199
            for period in (25, 50, 75, 200):
                expected = round(sum(closes[index - period + 1:index + 1]) / period, 2)
                assert row[f"sma_{period}"] == expected
            assert row["rsi_14"] == 100  # Increasing aggregated closes.
        assert result["history"]
        # Cache reads must produce the same aggregated indicators, then trim.
        assert await request() == result
        fake.assert_called_once()
        result["history"][0]["close"] = -1
        assert (await request())["history"][0]["close"] > 0
        # Different interval/end-date is a distinct service flight despite the
        # shared daily cache. It must not receive another request's aggregate.
        daily, shorter = await asyncio.gather(request(requested_interval="1d"), request(until="2024-01-31"))
        assert len(daily["history"]) > len(shorter["history"])
        assert all(row["date"] <= "2024-01-31" for row in shorter["history"])
        fake.assert_called_once()
        await engine.dispose()

    asyncio.run(scenario())


def test_different_history_interval_keys_do_not_coalesce(monkeypatch, async_db):
    engine, sessions = async_db
    calls = []

    async def external(method, symbol, start, end, interval):
        calls.append(start)
        await asyncio.sleep(.01)
        return [{"date": "2024-01-15", "close": 10}]

    monkeypatch.setattr(stock_service, "fetch", external)

    async def scenario():
        await database.init_db()

        async def request(interval, start="2024-01-01"):
            async with sessions() as session:
                return await stock_service.get_history("x", session, start, "2024-02-01", interval)

        await asyncio.gather(request("1wk"), request("1mo"), request("1wk", "2024-01-02"))
        assert len(calls) == len(set(calls)) == 3
        await engine.dispose()

    asyncio.run(scenario())


def test_history_skips_partial_today_row_and_caches_valid_closes(client, monkeypatch):
    today = utcnow().date()
    first_day, last_day = today - timedelta(days=3), today - timedelta(days=1)
    nan = float("nan")
    provider_rows = pd.DataFrame(
        [[10, 12, 9, 11.123, 100], [10, 12, 9, None, 100], [nan, nan, nan, 12.5, nan],
         [nan, nan, nan, nan, 19_094_000]],
        columns=["Open", "High", "Low", "Close", "Volume"],
        index=pd.date_range(first_day, today),
        dtype=object,
    )
    history = Mock(return_value=provider_rows)
    monkeypatch.setattr(yfinance_client.yf, "Ticker", lambda symbol: SimpleNamespace(history=history))

    path = f"/stock/7203.T/history?end_date={today}"
    response = client.get(path)
    assert response.status_code == 200
    bars = response.json()["history"]
    assert [(bar["date"], bar["close"]) for bar in bars] == [(str(first_day), 11.12), (str(last_day), 12.5)]
    assert all(bars[-1][key] is None for key in ("open", "high", "low", "volume"))
    assert client.get(path).json() == response.json()
    history.assert_called_once_with(interval="1d", end=(today + timedelta(days=1)).isoformat())

    async def cached_prices():
        async with database.AsyncSessionLocal() as session:
            rows = await session.scalars(select(StockPrice).order_by(StockPrice.timestamp))
            return [(row.timestamp.date(), row.open, row.high, row.low, row.close) for row in rows]

    assert client.portal.call(cached_prices) == [
        (first_day, 10, 12, 9, 11.12), (last_day, None, None, None, 12.5),
    ]


def test_financial_history_preserves_dates_eps_and_matching_shares(monkeypatch):
    # Direct diluted EPS, direct basic EPS, and NI / annual diluted shares.
    financials = pd.DataFrame({
        pd.Timestamp("2021-06-30"): [100, 20, 2, 10, 3, 8],
        pd.Timestamp("2022-06-30"): [200, 40, None, None, 4, 10],
        pd.Timestamp("2023-06-30"): [300, 60, None, 12, None, 15],
    }, index=["Total Revenue", "Net Income", "Diluted EPS", "Diluted Average Shares", "Basic EPS", "Basic Average Shares"])
    monkeypatch.setattr(yfinance_client.yf, "Ticker", lambda symbol: SimpleNamespace(info={"quoteType": "EQUITY"}, financials=financials))
    payload = yfinance_client.YFinanceClient().get_financial_history("x")
    rows = payload["history"]
    assert [(r["period"], r["period_end"], r["eps"], r["shares"]) for r in rows] == [
        ("2021", "2021-06-30", 2, 10), ("2022", "2022-06-30", 4, 10), ("2023", "2023-06-30", 5, 12)]
    # FastAPI's response schema must retain the new optional fields.
    assert FinancialHistoryResponse.model_validate(payload).model_dump() == payload
    limited = yfinance_client.YFinanceClient().get_financial_history("x", limit=1)
    assert limited["history"] == rows[-1:]


def test_financial_history_fields_and_limit_through_http(client, monkeypatch):
    from app.services import finance_service

    payload = dict(symbol="X", currency=None, history=[dict(period="2023", period_end="2023-06-30", eps=2,
                                           shares=10, revenue=100, net_income=20)])
    fake = Mock(return_value=payload)
    monkeypatch.setattr(finance_service._client, "get_financial_history", fake)
    response = client.get("/stock/X/financials/history?limit=10")
    assert response.status_code == 200 and response.json() == payload
    fake.assert_called_once_with("X", limit=10)


@pytest.mark.parametrize(("symbol", "statement_currency", "trading_currency", "expected"), [
    ("7203.T", "JPY", "JPY", "JPY"),
    ("AAPL", "USD", "USD", "USD"),
    ("TM", "JPY", "USD", "JPY"),
    ("MSFT", None, "USD", "USD"),
    ("TEST", None, None, None),
])
def test_financial_endpoints_use_statement_currency_and_cache_it(
    client, monkeypatch, symbol, statement_currency, trading_currency, expected,
):
    info = {
        "quoteType": "EQUITY", "financialCurrency": statement_currency, "currency": trading_currency,
        "totalRevenue": 350_000_000_000, "netIncomeToCommon": 205_000_000_000,
    }
    financials = pd.DataFrame(
        {pd.Timestamp("2024-12-31"): [info["totalRevenue"], info["netIncomeToCommon"]]},
        index=["Total Revenue", "Net Income"],
    )
    ticker = Mock(return_value=SimpleNamespace(info=info, financials=financials))
    monkeypatch.setattr(yfinance_client.yf, "Ticker", ticker)

    path = f"/stock/{symbol}/financials"
    history = client.get(f"{path}/history")
    assert history.status_code == 200
    assert history.json()["currency"] == expected
    assert history.json()["history"][0]["net_income"] == info["netIncomeToCommon"]

    current = client.get(path)
    assert current.status_code == 200
    assert current.json()["currency"] == expected
    assert current.json()["revenue"] == info["totalRevenue"]
    assert client.get(path).json() == current.json()
    # The statement and the summary share one download of the company information.
    assert ticker.call_count == 2


def test_missing_financial_currency_falls_back_to_cached_profile_then_quote(client, monkeypatch):
    ticker = Mock(return_value=SimpleNamespace(
        info={"quoteType": "EQUITY"},
        financials=pd.DataFrame({pd.Timestamp("2024-12-31"): [205]}, index=["Net Income"]),
    ))
    monkeypatch.setattr(yfinance_client.yf, "Ticker", ticker)

    async def seed_cache():
        async with database.AsyncSessionLocal() as session:
            session.add_all([
                Financial(symbol="7203.T", revenue=100),
                Financial(symbol="EUR-STOCK", revenue=200),
                CompanyProfile(symbol="7203.T", name="Toyota", currency="JPY"),
                StockPrice(symbol="7203.T", interval="quote", timestamp=to_db(), close=100, quote_currency="USD"),
                StockPrice(symbol="EUR-STOCK", interval="quote", timestamp=to_db(), close=200, quote_currency="EUR"),
                CompanyProfile(symbol="NEW", name="New company", currency="GBP"),
            ])
            await session.commit()

    client.portal.call(seed_cache)
    for symbol, currency in [("7203.T", "JPY"), ("EUR-STOCK", "EUR")]:
        path = f"/stock/{symbol}/financials"
        current = client.get(path)
        assert current.status_code == 200 and current.json()["currency"] == currency
        history = client.get(f"{path}/history")
        assert history.status_code == 200 and history.json()["currency"] == currency
    assert [call.args for call in ticker.call_args_list] == [
        ("7203.T",), ("7203.T",), ("EUR-STOCK",), ("EUR-STOCK",),
    ]

    current = client.get("/stock/NEW/financials")
    assert current.status_code == 200 and current.json()["currency"] == "GBP"

    async def cached_currency():
        async with database.AsyncSessionLocal() as session:
            return await session.scalar(select(Financial.currency).where(Financial.symbol == "NEW"))

    assert client.portal.call(cached_currency) == "GBP"
