"""Count provider requests: the caches exist to keep the load on Yahoo Finance low."""

import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import Mock

import pandas as pd
import pytest
from sqlalchemy import update
from yfinance.exceptions import YFRateLimitError

from app import cache, database
from app.clients import yfinance_client
from app.clients.yfinance_client import YFinanceClient
from app.exceptions import ExternalAPIError, RateLimitError, SymbolNotFoundError
from app.market_hours import closed_since
from app.models.db_models import ProviderCache, StockPrice
from app.services import finance_service, peer_service, stock_service
from app.timeutil import to_db, utcnow


class Yahoo:
    """Record each network operation behind yfinance."""

    def __init__(self, monkeypatch):
        self.calls = []
        self.failure = None
        monkeypatch.setattr(yfinance_client.YfData, "get_raw_json", lambda _self, _url, params: self.quote(params))
        monkeypatch.setattr(yfinance_client.yf, "Ticker", self.ticker)

    def record(self, name, *args):
        self.calls.append((name, *args))
        if self.failure is not None:
            raise self.failure

    def quote(self, params):
        symbols = params["symbols"].split(",")
        self.record("quote", len(symbols))
        return {"quoteResponse": {"result": [
            {"symbol": symbol, "regularMarketPrice": 100.0, "regularMarketPreviousClose": 90.0, "currency": "JPY",
             "regularMarketTime": utcnow().timestamp()} for symbol in symbols
        ]}}

    def ticker(self, symbol):
        yahoo = self

        class Ticker:
            @property
            def info(self):
                yahoo.record("info", symbol)
                return {"quoteType": "EQUITY", "currency": "JPY", "trailingPE": 10, "priceToBook": 1, "nested": {"a": 1}}

        return Ticker()


@pytest.fixture
def yahoo(monkeypatch):
    return Yahoo(monkeypatch)


@pytest.fixture
def clock(monkeypatch):
    now = SimpleNamespace(value=1000.0, slept=[])

    def sleep(seconds):
        now.slept.append(seconds)
        now.value += seconds

    monkeypatch.setattr(yfinance_client, "time", SimpleNamespace(monotonic=lambda: now.value, sleep=sleep,
                                                                time=lambda: utcnow().timestamp()))
    return now


def test_a_new_symbol_needs_one_quote_and_one_info_request(client, yahoo):
    assert client.get("/stock/7203.T/snapshot").status_code == 200
    assert sorted(yahoo.calls) == [("info", "7203.T"), ("quote", 1)]
    for path in ("", "/snapshot", "/profile", "/indicators", "/financials"):
        assert client.get(f"/stock/7203.T{path}").status_code == 200
    assert len(yahoo.calls) == 2


def test_shared_info_is_isolated_and_expires(yahoo, clock):
    api = YFinanceClient()
    api._info("7203.t")["nested"]["a"] = 2
    assert api._info("7203.T")["nested"]["a"] == 1 and len(yahoo.calls) == 1
    clock.value += 601
    api._info("7203.T")
    assert len(yahoo.calls) == 2


def test_quotes_fall_back_to_info_when_the_endpoint_changes(yahoo, monkeypatch):
    monkeypatch.setattr(yfinance_client.YfData, "get_raw_json", lambda *_args, **_kwargs: {"unexpected": True})
    monkeypatch.setattr(yahoo, "ticker", None)
    monkeypatch.setattr(yfinance_client.yf, "Ticker", lambda _: SimpleNamespace(info={"currentPrice": 12}))
    assert YFinanceClient().get_current_price("7203.T")["price"] == 12


def test_a_sector_of_643_companies_needs_seven_requests(yahoo, monkeypatch):
    symbols = tuple(f"{number}.T" for number in range(1000, 1643))
    assert len(YFinanceClient().get_batch_closes(symbols)) == 643
    assert yahoo.calls == [("quote", 100)] * 6 + [("quote", 43)]
    old = (utcnow() - timedelta(days=30)).timestamp()
    monkeypatch.setattr(yahoo, "quote", lambda _: {"quoteResponse": {"result": [
        {"symbol": "1000.T", "regularMarketPrice": 5, "regularMarketTime": old},
        {"symbol": "1001.T", "regularMarketPrice": None, "regularMarketPreviousClose": 7},
    ]}})
    assert YFinanceClient().get_batch_closes(symbols[:2]) == {"1001.T": 7}


def test_requests_start_evenly_and_a_429_pauses_all_of_them(yahoo, clock):
    api = YFinanceClient()
    for symbol in ("1.T", "2.T", "3.T"):
        api.get_current_price(symbol)
    assert clock.slept == [0.25, 0.25]

    def limited():
        with pytest.raises(RateLimitError):
            api.get_current_price("4.T")
        return len(yahoo.calls)

    yahoo.failure = YFRateLimitError()
    assert limited() == 4
    clock.value += 899
    assert limited() == 4
    with pytest.raises(RateLimitError):
        api.get_company_profile("4.T")
    with pytest.raises(RateLimitError):
        api.get_batch_closes(("4.T",))
    assert len(yahoo.calls) == 4
    # The second pause is twice as long. A success resets it.
    clock.value += 2
    assert limited() == 5
    clock.value += 1799
    assert limited() == 5
    clock.value += 2
    yahoo.failure = None
    api.get_current_price("4.T")
    yahoo.failure = YFRateLimitError()
    assert limited() == 7
    clock.value += 901
    assert limited() == 8


def daily_bars(first, last):
    return [{"date": day.strftime("%Y-%m-%d"), "open": 1, "high": 1, "low": 1, "close": float(index + 1), "volume": 1}
            for index, day in enumerate(pd.date_range(first, last, freq="D"))]


@pytest.fixture
def history(monkeypatch):
    """A symbol listed 100 days ago, or older when the test changes `listed`."""
    today = utcnow().date()
    provider = Mock(listed=today - timedelta(days=100))

    def load(_symbol, start, end, _interval):
        bars = daily_bars(max(provider.listed.isoformat(), start), end or today)
        if not bars:
            raise SymbolNotFoundError("TEST")
        return bars

    provider.side_effect = load
    monkeypatch.setattr(stock_service._client, "get_history", provider)
    return provider


def day(offset):
    return (utcnow().date() - timedelta(days=offset)).isoformat()


async def expire_history():
    async with database.AsyncSessionLocal() as db:
        old = to_db() - timedelta(days=2)
        await db.execute(update(StockPrice).values(cached_at=old))
        await db.execute(update(ProviderCache).values(cached_at=old))
        await db.commit()


def test_a_recently_listed_symbol_is_downloaded_once(client, history):
    first = client.get(f"/stock/TEST/history?start_date={day(365)}").json()["history"]
    assert first[0]["date"] == day(100)
    for start in (365, 1095, 30):
        assert client.get(f"/stock/TEST/history?start_date={day(start)}").status_code == 200
    # No bars before the listing: answered from the known coverage.
    assert client.get(f"/stock/TEST/history?start_date={day(400)}&end_date={day(300)}").status_code == 404
    assert history.call_count == 1

    client.portal.call(expire_history)
    assert client.get(f"/stock/TEST/history?start_date={day(365)}").json()["history"] == first
    assert history.call_count == 2
    client.portal.call(expire_history)
    history.side_effect = ExternalAPIError("HTTP 500")
    stale = client.get(f"/stock/TEST/history?start_date={day(365)}").json()
    assert stale["stale"] is True and stale["history"][0]["date"] == day(100)


def test_switching_chart_periods_reuses_the_widest_download(client, history):
    history.listed = utcnow().date() - timedelta(days=366 * 20)

    def view(start, end=0):
        response = client.get(f"/stock/TEST/history?start_date={day(start)}&end_date={day(end)}")
        bars = response.json()["history"]
        assert bars[0]["date"] == day(start) and bars[-1]["date"] == day(end) and bars[0]["sma_200"]

    for start in (30, 365, 730, 1095):
        view(start)
    view(1500, end=1400)
    assert history.call_count == 1 and history.call_args.args[2] is None
    view(3650)
    assert history.call_count == 2
    for start in (30, 365, 3650):
        view(start)
    assert history.call_count == 2
    # A later refresh from a short view restores every period at once.
    client.portal.call(expire_history)
    for start in (30, 3650, 365):
        view(start)
    assert history.call_count == 3


def test_an_unknown_symbol_is_not_requested_again_within_the_hour(client, history):
    history.side_effect = SymbolNotFoundError("TEST")
    for _ in range(3):
        assert client.get(f"/stock/TEST/history?start_date={day(30)}").status_code == 404
    assert history.call_count == 1
    client.portal.call(expire_history)
    client.get(f"/stock/TEST/history?start_date={day(30)}")
    assert history.call_count == 2


@pytest.mark.parametrize(("method", "path", "row"), [
    ("get_financial_history", "financials/history", {"period": "2025", "eps": 1.0, "revenue": 1, "net_income": 1}),
    ("get_dividend_history", "dividends/history", {"date": "2025", "dividend_per_share": 1.0}),
])
def test_statements_are_kept_for_a_week_and_missing_data_for_a_day(client, monkeypatch, method, path, row):
    provider = Mock(return_value={"symbol": "TEST", "currency": "JPY", "history": [row] * 8})
    monkeypatch.setattr(finance_service._client, method, provider)
    url = f"/stock/TEST/{path}"
    assert len(client.get(f"{url}?limit=8").json()["history"]) == 8
    fresh = client.get(f"{url}?limit=3").json()
    assert len(fresh["history"]) == 3 and "stale" not in fresh and provider.call_count == 1

    async def age(days):
        async with database.AsyncSessionLocal() as db:
            await db.execute(update(ProviderCache).values(cached_at=to_db() - timedelta(days=days)))
            await db.commit()

    client.portal.call(age, 6)
    client.get(url)
    assert provider.call_count == 1
    client.portal.call(age, 8)
    provider.side_effect = RateLimitError("limited")
    assert client.get(url).json()["stale"] is True and provider.call_count == 2
    provider.side_effect = SymbolNotFoundError("TEST")
    for _ in range(3):
        assert client.get(url).status_code == 404
    assert provider.call_count == 3
    client.portal.call(age, 2)
    assert client.get(url).status_code == 404 and provider.call_count == 4


def test_sector_prices_survive_a_restart_and_failures_wait_an_hour(monkeypatch, async_db):
    engine, sessions = async_db
    provider = Mock(side_effect=RateLimitError("limited"))
    monkeypatch.setattr(peer_service._client, "get_batch_closes", provider)

    async def scenario():
        await database.init_db()
        try:
            for _ in range(2):
                assert await peer_service._batch_prices("電気機器", ("A.T",), engine) == {}
            assert provider.call_count == 1
            async with sessions() as db:
                await db.execute(update(ProviderCache).values(cached_at=to_db() - timedelta(minutes=61)))
                await db.commit()
            provider.side_effect = None
            provider.return_value = {"A.T": 10.0}
            for _ in range(3):
                assert await peer_service._batch_prices("電気機器", ("A.T",), engine) == {"A.T": 10.0}
            assert provider.call_count == 2
        finally:
            await engine.dispose()

    asyncio.run(scenario())


def test_closed_market_quotes_are_fresh_in_the_list_and_the_live_view(client, yahoo, monkeypatch, users):
    alice = users["alice"] if isinstance(users, dict) else users[0]
    headers, root = alice["headers"], f"/user/{alice['id']}"
    list_id = client.get(f"{root}/default-list", headers=headers).json()["id"]
    assert client.post(f"{root}/lists/{list_id}/items", headers=headers, json={"symbol": "7203.T"}).status_code < 300
    client.get("/stock/7203.T/snapshot")
    saturday = datetime(2026, 12, 26, 3, tzinfo=UTC)

    async def cached_after_friday_close():
        async with database.AsyncSessionLocal() as db:
            await db.execute(update(StockPrice).values(cached_at=to_db(saturday - timedelta(hours=18))))
            await db.commit()

    client.portal.call(cached_after_friday_close)
    monkeypatch.setattr(cache, "closed_since", closed_since)
    monkeypatch.setattr(cache, "to_db", lambda value=None: to_db(value or saturday))
    before = len(yahoo.calls)
    row = client.get(f"{root}/lists/{list_id}/summary?cached=true", headers=headers).json()["items"][0]
    assert not row.get("stale") and not row.get("pending")
    assert "stale" not in client.get("/stock/7203.T").json()
    assert len(yahoo.calls) == before
