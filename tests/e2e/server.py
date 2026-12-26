"""Standalone Uvicorn entry point for the browser tests."""

import os
import socket
import sys
import threading
import time
from datetime import date, timedelta
from ipaddress import ip_address
from pathlib import Path

import uvicorn
from curl_cffi import requests as curl_requests
from pydantic import SecretStr

from app.clients import fund_client
from app.clients.news_client import NewsClient
from app.exceptions import SymbolNotFoundError
from app.market_indicators import BY_SYMBOL
from app.services.symbol_directory import normalize_name
from app.timeutil import to_db, utc_iso, utcnow

STOCKS = {
    "7203.T": ("トヨタ自動車", "JPY", 2_500.0, "自動車"),
    "AAPL": ("Apple", "USD", 200.0, "テクノロジー"),
    "MSFT": ("Microsoft", "USD", 300.0, "テクノロジー"),
}
MARKET_PRICES = {
    "^N225": 38_500, "1306.T": 2_700, "^GSPC": 5_800, "^DJI": 42_000, "^IXIC": 18_000,
    "JPY=X": 150, "EURJPY=X": 163, "GC=F": 2_700, "CL=F": 70, "^TNX": 4.25, "^VIX": 18, "BTC-USD": 95_000,
}
PROXY_PRICES = {"ACWI": 115, "SPY": 580}


def description(symbol):
    if symbol in STOCKS:
        name, currency, price, _ = STOCKS[symbol]
        return name, currency, price
    if symbol in BY_SYMBOL:
        return BY_SYMBOL[symbol].name, BY_SYMBOL[symbol].currency, MARKET_PRICES[symbol]
    if symbol in PROXY_PRICES:
        return symbol, "USD", PROXY_PRICES[symbol]
    raise SymbolNotFoundError(symbol)


class Quotes:
    def __init__(self, root):
        self.root = root

    def get_current_price(self, symbol):
        lock = self.root / f"quote-{symbol}.hold"
        if lock.exists():
            lock.with_suffix(".started").touch()
            deadline = time.monotonic() + 30
            while lock.exists():
                if time.monotonic() >= deadline:
                    raise TimeoutError(f"Test did not release quote for {symbol}")
                time.sleep(0.02)
        name, currency, price = description(symbol)
        change = -25 if symbol == "^GSPC" else (0.05 if symbol == "^TNX" else 2)
        return {
            "symbol": symbol, "name": name, "currency": currency, "price": price, "timestamp": utc_iso(),
            "day_change": change, "day_change_pct": change / (price - change) * 100,
        }

    def get_exchange_rate(self, pair):
        symbol = "JPY=X" if pair == "USDJPY=X" else pair
        quote = self.get_current_price(symbol)
        return {
            "pair": pair, "rate": quote["price"], "timestamp": quote["timestamp"],
            "day_change": quote["day_change"], "day_change_pct": quote["day_change_pct"],
        }

    def get_history(self, symbol, start_date=None, end_date=None, interval="1d"):
        _, _, price = description(symbol)
        end = date.fromisoformat(end_date) if end_date else utcnow().date()
        start = date.fromisoformat(start_date) if start_date else end - timedelta(days=29)
        bars = []
        for offset in range((end - start).days + 1):
            day = start + timedelta(days=offset)
            close = round(price * (0.95 + (day.toordinal() % 31) / 1000), 3)
            bars.append({
                "date": day.isoformat(), "open": close * 0.999, "high": close * 1.002,
                "low": close * 0.998, "close": close, "volume": 10_000 + day.day,
            })
        return bars

    def get_company_profile(self, symbol):
        name, currency, _, sector = STOCKS[symbol]
        return {
            "symbol": symbol, "name": name, "currency": currency, "sector": sector, "industry": sector,
            "country": "Japan" if currency == "JPY" else "United States", "market_cap": 10_000_000_000,
            "employees": 10_000, "summary": f"{name}のテスト用会社情報。",
        }

    def get_indicators(self, symbol):
        return {"symbol": symbol, "roe": 12.5, "pbr": 1.5, "per": 10, "mix_index": 15, "dividend_yield": 2}

    def get_financials(self, symbol):
        return {"symbol": symbol, "currency": description(symbol)[1], "revenue": 8_000_000, "net_income": 720_000}

    def get_annual_valuation_statements(self, symbol):
        currency = description(symbol)[1]
        years = range(utcnow().year - 2, utcnow().year)
        return {
            "statement_currency": currency, "price_currency": currency,
            "history": [{"period_end": f"{year}-03-31", "eps": 200, "bps": 1_500, "roe": 13.33} for year in years],
        }

    def get_financial_history(self, symbol, limit=6):
        return {
            "symbol": symbol, "currency": description(symbol)[1],
            "history": [
                {"period": str(year), "period_end": f"{year}-03-31", "revenue": 8_000_000, "net_income": 720_000}
                for year in range(utcnow().year - min(limit, 2), utcnow().year)
            ],
        }

    def get_dividend_history(self, symbol, limit=20):
        return {
            "symbol": symbol,
            "history": [
                {"date": f"{year}-12-31", "dividend_per_share": 45, "dividend_yield": 2}
                for year in range(utcnow().year - min(limit, 2), utcnow().year)
            ],
        }

    def get_batch_closes(self, symbols):
        return {symbol: description(symbol)[2] for symbol in symbols}

    def search_symbols(self, query):
        return [
            {"symbol": symbol, "shortname": name, "quoteType": "EQUITY"}
            for symbol, (name, _, _, _) in STOCKS.items()
            if query.casefold() in symbol.casefold() or query.casefold() in name.casefold()
        ]


def news(_client, symbol, *_):
    return [{
        "title": f"{description(symbol)[0]}のテスト用ニュース", "url": "https://news.example.invalid/story",
        "published_at": utc_iso(), "publisher": "テスト通信",
    }]


async def fund(code):
    if code != "0331418A":
        raise fund_client.UnsupportedFundError(code)
    return fund_client.parse_latest(code, {
        "result": {"status": "200"}, "datasets": [{
            "association_fund_cd": code, "base_date": utcnow().strftime("%Y%m%d"),
            "nav": 24_680, "fund_name": "eMAXIS Slim 全世界株式(オール・カントリー)", "percentage_change_1m": 1.5,
        }],
    })


def block_external_network(root):
    def blocked(address):
        with (root / "external-network.txt").open("a", encoding="utf-8") as log:
            print(address, file=log)
        raise AssertionError(f"Unexpected external network access: {address}")

    def audit(event, args):
        if event == "socket.connect" or event == "socket.getaddrinfo":
            address = args[1] if event == "socket.connect" else args[:2]
            try:
                loopback = isinstance(address, tuple) and ip_address(address[0]).is_loopback
            except ValueError:
                loopback = False
            if not loopback:
                blocked(address)

    # libcurl can connect without using Python sockets.
    def block_curl(_session, _method, url, *_args, **_kwargs):
        blocked(url)

    sys.addaudithook(audit)
    curl_requests.Session.request = block_curl
    curl_requests.AsyncSession.request = block_curl


def serve(root):
    if os.environ["HOST"] != "127.0.0.1" or os.environ["DATABASE_URL"] != f"sqlite+aiosqlite:///{(root / 'app.db').as_posix()}":
        raise RuntimeError("Browser tests require loopback and the isolated app.db")
    block_external_network(root)
    from app import cache, database, main
    from app.config import Settings
    from app.models.db_models import EdinetDocument, EdinetFiler, SymbolDirectoryEntry
    from app.routers import edinet as edinet_router
    from app.services import (
        finance_service,
        forex_service,
        indicator_service,
        peer_service,
        profile_service,
        stock_service,
        symbol_directory,
        valuation_history_service,
    )

    # Cache expiry must not depend on the weekday the tests run on.
    cache.closed_since = lambda *_args: False
    providers = Quotes(root)
    for service in (
        finance_service, forex_service, indicator_service, peer_service, profile_service,
        stock_service, valuation_history_service,
    ):
        service._client = providers
    symbol_directory._yahoo = providers
    NewsClient.get_news = news
    fund_client.fetch_latest = fund

    edinet_settings = Settings(_env_file=None)
    edinet_settings.edinet_enabled = True
    edinet_settings.edinet_api_key = SecretStr("offline-e2e-key")
    edinet_router.get_settings = lambda: edinet_settings

    class FakeEdinetClient:
        def __init__(self, *_args, **_kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            pass

        async def pdf(self, _doc_id):
            return (
                b"%PDF-1.4\n1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj\n"
                b"2 0 obj<</Type/Pages/Count 0/Kids[]>>endobj\n"
                b"trailer<</Root 1 0 R>>\n%%EOF"
            )

    edinet_router.EdinetClient = FakeEdinetClient

    migrate = main.init_db

    async def migrate_and_seed_directory():
        await migrate()
        async with database.AsyncSessionLocal.begin() as db:
            for symbol, (name, currency, _, sector) in STOCKS.items():
                japanese = currency == "JPY"
                db.add(SymbolDirectoryEntry(
                    symbol=symbol, name=name, search_key=normalize_name(name), market="JP" if japanese else "US",
                    sector=sector, is_etf=False, source="jpx" if japanese else "nasdaqtrader", updated_at=to_db(),
                ))
            db.add(
                EdinetFiler(edinet_code="E72030", sec_code="72030", filer_name="トヨタ自動車", last_seen=date.today())
            )
            db.add(
                EdinetDocument(
                    doc_id="S100E2E1",
                    file_date=date.today(),
                    edinet_code="E99999",
                    issuer_edinet_code="E72030",
                    doc_type_code="350",
                    doc_description="大量保有報告書のテスト",
                    filer_name="サンプル投資家",
                    pdf_flag=True,
                    legal_status="1",
                    fetched_at=to_db(),
                )
            )
        await symbol_directory.directory.load()

    main.init_db = migrate_and_seed_directory
    config = uvicorn.Config(main.app, host="127.0.0.1", log_config=None, proxy_headers=False)
    server = uvicorn.Server(config)

    def stop_on_parent_exit():
        sys.stdin.read()
        server.should_exit = True

    threading.Thread(target=stop_on_parent_exit, daemon=True).start()
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        (root / "port").write_text(str(listener.getsockname()[1]), encoding="ascii")
        server.run(sockets=[listener])


if __name__ == "__main__":
    serve(Path(sys.argv[1]).resolve())
