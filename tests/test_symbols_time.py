from datetime import UTC, datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import Mock
from urllib.parse import quote

import pytest

from app import database
from app.clients import yfinance_client
from app.exceptions import SymbolNotFoundError
from app.services import stock_service
from app.timeutil import to_db, utc_iso, utcnow


@pytest.mark.parametrize("symbol", ["^N225", "BRK.B", "7203.T"])
def test_encoded_stock_and_user_paths_and_timestamp_format(client, users, monkeypatch, symbol):
    timestamp = "2026-01-02T03:04:05.123456Z"
    fake = Mock(return_value={"symbol": symbol, "price": 123, "timestamp": timestamp})
    monkeypatch.setattr(stock_service._client, "get_current_price", fake)
    path = f"/stock/{quote(symbol, safe='')}"
    expected = {"symbol": symbol, "price": 123, "timestamp": timestamp}
    if symbol == "^N225":
        expected.update(currency="JPY", name="日経平均", unit="points")
    assert client.get(path).json() == expected
    # Cache output must exactly match the external client's wire format.
    assert client.get(path).json()["timestamp"] == timestamp
    fake.assert_called_once_with(symbol)
    user = users[0]
    items = f"/user/{user['id']}/lists/{user['list_id']}/items"
    assert client.post(items, headers=user["headers"], json={"symbol": symbol.lower(), "tags": []}).status_code == 200
    encoded = quote(symbol.lower(), safe="")
    assert client.put(f"{items}/{encoded}/tags", headers=user["headers"], json={"tags": ["tag"]}).status_code == 200
    memo = f"/user/{user['id']}/memo/{encoded}"
    assert client.put(memo, headers=user["headers"], json={"memo": "test"}).status_code == 200
    assert client.get(memo, headers=user["headers"]).json()["memo"] == "test"
    assert client.delete(f"{items}/{encoded}", headers=user["headers"]).status_code == 200


def test_utc_helpers_and_client_timestamp_compatibility(monkeypatch):
    value = datetime(2026, 1, 2, 12, 4, 5, 123456, tzinfo=timezone(timedelta(hours=9)))
    expected = datetime(2026, 1, 2, 3, 4, 5, 123456)
    assert utcnow().tzinfo is UTC
    assert to_db().tzinfo is None
    assert to_db(value) == expected
    assert utc_iso(value) == "2026-01-02T03:04:05.123456Z"
    assert utc_iso(expected) == "2026-01-02T03:04:05.123456Z"
    monkeypatch.setattr(yfinance_client, "utc_iso", lambda: utc_iso(value))
    ticker = Mock(info={"currentPrice": 1, "regularMarketPrice": 2})
    monkeypatch.setattr(yfinance_client.yf, "Ticker", lambda symbol: ticker)
    monkeypatch.setattr(yfinance_client.YFinanceClient, "_quotes", lambda self, symbols: {
        symbol: {"regularMarketPrice": 2, "regularMarketPreviousClose": 1} for symbol in symbols
    })
    assert yfinance_client.YFinanceClient().get_current_price("aapl")["timestamp"] == utc_iso(value)
    assert yfinance_client.YFinanceClient().get_exchange_rate("usdjpy=x")["timestamp"] == utc_iso(value)


def test_quote_client_returns_utc_market_time_and_exchange_session_date(monkeypatch):
    clock = datetime(2026, 11, 26, 23, 30, tzinfo=UTC)
    info = {"regularMarketPrice": 120, "regularMarketTime": int(clock.timestamp()), "exchangeTimezoneName": "Pacific/Auckland"}
    monkeypatch.setattr(yfinance_client.yf, "Ticker", lambda _: SimpleNamespace(info=info))
    monkeypatch.setattr(yfinance_client.YFinanceClient, "_quotes", lambda self, symbols: {
        symbol: info for symbol in symbols
    })
    client = yfinance_client.YFinanceClient()
    result = client.get_current_price("nzx.nz")
    assert result["market_time"] == "2026-11-26T23:30:00Z"
    assert result["market_date"] == "2026-11-27"
    del info["regularMarketTime"]
    assert "market_time" not in client.get_current_price("nzx.nz")
    info.clear()
    with pytest.raises(SymbolNotFoundError, match="銘柄が見つかりません"):
        client.get_current_price("ZZZZNOTREAL")


def test_quote_cache_keeps_market_time_and_session_date(client, monkeypatch):
    quote_data = {"symbol": "AAPL", "price": 120, "currency": "JPY", "timestamp": utc_iso(),
                  "market_time": "2026-11-26T23:30:00Z", "market_date": "2026-11-27"}
    provider = Mock(return_value=quote_data)
    monkeypatch.setattr(stock_service._client, "get_current_price", provider)

    async def read_quote():
        async with database.AsyncSessionLocal() as db:
            return await stock_service.get_current_price("AAPL", db)

    assert client.portal.call(read_quote) == quote_data
    assert client.portal.call(read_quote) == quote_data
    provider.assert_called_once_with("AAPL")
