"""Read-only MCP tools backed by the tera-quant-lab HTTP API."""

import asyncio
import re
from datetime import timedelta
from typing import Annotated, Any
from urllib.parse import quote

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp_types import ToolAnnotations
from pydantic import Field

from app.timeutil import utcnow
from app.validation import (
    PORTFOLIO_HISTORY_MAX_DAYS,
    HistoryInterval,
    RiskPeriod,
    SQLiteID,
    fund_code,
    normalize_symbol,
    shift_years,
)
from tera_mcp.client import JSONObject, ToolClient

INSTRUCTIONS = """\
ティッカーが分からないときは search_symbols を使ってください。
株価指数、為替、商品、金利などの市況の確認には get_market_overview を使ってください。各指標の as_of と stale を確認してください。
データは利用者のローカルアプリに由来します。yfinance などから取得したキャッシュには遅延や欠損があり得ます。
stale と cached_at を確認し、数値を引用するときは銘柄と日付を添えてください。
株価水準を評価するときは、ミックス指数に加えて ROE と get_peer_comparison の業種内の中央値・順位を確認してください。
赤字や債務超過などで PER または PBR が 0 以下の場合、mix_index は null です。利益が極端に小さい場合、PER は非常に大きくなります。
投資信託は FUND-<協会コード> を使ってください。get_stock で基準価額（1万口あたり）を取得できます。
保有株数・口数（shares）・現金・資産クラス別の構成比は get_watchlist で取得できます。取得原価・損益は設計上記録しません。集計の除外銘柄も確認してください。
ポートフォリオのリスクを尋ねられたら get_portfolio_risk を使用し、期間・観測数・代替指標と銘柄別の data_notes にあるデータ品質の注意事項を伝えてください。coverage_notes と excluded_holdings があれば、価格データの対象期間と除外銘柄も伝えてください。過去の値動きから得た参考値として扱い、投資判断は勧めないでください。
読み取り専用です。書き込み操作はできません。
"""

LOCAL_READ = ToolAnnotations(read_only_hint=True, idempotent_hint=True, open_world_hint=False)
MARKET_READ = ToolAnnotations(read_only_hint=True, idempotent_hint=True, open_world_hint=True)


def _symbol(value: str) -> str:
    try:
        return normalize_symbol(value)
    except ValueError as exc:
        raise ToolError(str(exc)) from None


def _sample[T](rows: list[T], limit: int) -> list[T]:
    if len(rows) <= limit:
        return rows
    return [rows[index * (len(rows) - 1) // (limit - 1)] for index in range(limit)]


def _price_summary(bars: list[JSONObject]) -> JSONObject:
    summary: JSONObject = dict.fromkeys(("first_date", "first_close", "last_date", "last_close", "change_pct",
                                         "high", "high_date", "low", "low_date"))
    summary["bar_count"] = len(bars)
    if not bars:
        return summary
    first, last = bars[0], bars[-1]
    high = max((bar for bar in bars if bar.get("high") is not None), key=lambda bar: bar["high"], default=None)
    low = min((bar for bar in bars if bar.get("low") is not None), key=lambda bar: bar["low"], default=None)
    return {
        "bar_count": len(bars),
        "first_date": first["date"], "first_close": first["close"],
        "last_date": last["date"], "last_close": last["close"],
        "change_pct": (last["close"] / first["close"] - 1) * 100 if first["close"] else None,
        "high": high["high"] if high else None, "high_date": high["date"] if high else None,
        "low": low["low"] if low else None, "low_date": low["date"] if low else None,
    }


def create_server(client: ToolClient) -> MCPServer[None]:
    server: MCPServer[None] = MCPServer("tera-quant-lab", instructions=INSTRUCTIONS, log_level="WARNING")

    @server.tool(annotations=LOCAL_READ)
    async def list_watchlists() -> dict[str, Any]:
        """ログイン中の利用者のウォッチリスト一覧と既定のリスト ID を取得します。"""
        return await client.get_user("/lists")

    async def resolve_list(list_id: int | None) -> int:
        if list_id is None:
            list_id = (await list_watchlists()).get("default_list_id")
            if list_id is None:
                raise ToolError("既定のウォッチリストがありません。")
        return list_id

    @server.tool(annotations=MARKET_READ)
    async def get_watchlist(list_id: SQLiteID | None = None) -> dict[str, Any]:
        """ウォッチリストの株価・基準価額、保有株数・口数、円換算評価額、現金、資産クラス別構成比、指標、タグ、メモを取得します。ID を省略すると既定のリストを使います。"""
        return await client.get_user(f"/lists/{await resolve_list(list_id)}/summary")

    @server.tool(annotations=MARKET_READ)
    async def get_portfolio_risk(list_id: SQLiteID | None = None, period: RiskPeriod = "1y") -> dict[str, Any]:
        """現在の保有比率で年率変動率、最大ドローダウン、過去分布による VaR、感応度、相関を取得します。"""
        result = await client.get_user(f"/lists/{await resolve_list(list_id)}/risk", params={"period": period})
        matrix = result.pop("correlation")
        symbols, values = matrix["symbols"], matrix["values"]
        pairs = [
            {"symbols": [symbols[i], symbols[j]], "correlation": value}
            for i, row in enumerate(values) for j, value in enumerate(row) if i < j and value is not None
        ]
        pairs.sort(key=lambda pair: -abs(pair["correlation"]))
        result["top_correlations"] = pairs[:12]
        result["correlation_omitted_count"] = matrix["omitted_count"]
        for field, limit in (("holdings", 30), ("notes", 25)):
            result[f"{field}_omitted_count"] = max(0, len(result[field]) - limit)
            result[field] = result[field][:limit]
        return result

    @server.tool(annotations=LOCAL_READ)
    async def get_portfolio_history(
        list_id: SQLiteID, days: Annotated[int, Field(ge=1, le=PORTFOLIO_HISTORY_MAX_DAYS)] = 365,
    ) -> dict[str, Any]:
        """JST 日付ごとの評価額と現金を取得します。121 件以上の記録は両端を含む最大 120 点に間引きます。"""
        result = await client.get_user(f"/lists/{list_id}/history", params={"days": str(days)})
        rows = result["history"]
        return {**result, "point_count": len(rows), "history": _sample(rows, 120)}

    @server.tool(annotations=MARKET_READ)
    async def search_symbols(
        query: str, limit: Annotated[int, Field(ge=1, le=20)] = 10,
    ) -> dict[str, Any]:
        """名前や銘柄・協会コードから株式と投資信託のシンボルを検索します。"""
        query = query.strip()
        if not 1 <= len(query) <= 50:
            raise ToolError("検索語は前後の空白を除いて1〜50文字で指定してください。")
        return await client.get("/symbols/search", params={"q": query, "limit": str(limit)})

    @server.tool(annotations=MARKET_READ)
    async def get_stock(symbol: str) -> dict[str, Any]:
        """銘柄の現在株価、企業プロフィール、PER・PBR などの投資指標を取得します。

        投資信託（FUND-<協会コード>）は基準価額、統計、蓄積済みの日次履歴を取得します。
        indicators.debt_to_equity はパーセント単位です（133.16 は 133.16%）。
        """
        symbol = _symbol(symbol)
        path = f"/stock/{quote(symbol, safe='')}"
        if fund_code(symbol) is not None:
            return await client.get(f"{path}/fund")
        parts = {"price": path, "profile": f"{path}/profile", "indicators": f"{path}/indicators"}

        async def fetch_part(url: str) -> JSONObject:
            try:
                return await client.get(url)
            except ToolError as exc:
                return {"error": str(exc)}

        results = await asyncio.gather(*(fetch_part(url) for url in parts.values()))
        return {"symbol": symbol, **dict(zip(parts, results, strict=True))}

    @server.tool(annotations=MARKET_READ)
    async def get_market_overview() -> dict[str, Any]:
        """主要な経済指標の現在値、前日比、日次終値の推移を取得します。期限切れや未取得のデータは更新します。"""
        return await client.get("/market/overview", params={"cached": "false"})

    @server.tool(annotations=MARKET_READ)
    async def get_financials(symbol: str, include_history: bool = True) -> dict[str, Any]:
        """売上高、純利益、EPS などの財務情報と、必要に応じて過去の年次財務を取得します。

        売上高・純利益の通貨は各結果の currency を参照してください。
        """
        path = f"/stock/{quote(_symbol(symbol), safe='')}/financials"
        result = {"financials": await client.get(path)}
        if include_history:
            result["history"] = await client.get(f"{path}/history")
        return result

    @server.tool(annotations=MARKET_READ)
    async def get_jp_financials(symbol: str) -> dict[str, Any]:
        """日本株の J-Quants 決算短信サマリーを取得します。無料プランでは12週間遅れのデータです。"""
        return await client.get(f"/stock/{quote(_symbol(symbol), safe='')}/jq-financials")

    @server.tool(annotations=MARKET_READ)
    async def get_disclosures(symbol: str, limit: int = 20) -> dict[str, Any]:
        """日本株の大量保有、自社株買い、TOBに関するEDINET開示情報を取得します。"""
        if not 1 <= limit <= 200:
            raise ValueError("limitは1から200の範囲で指定してください")
        data = await client.get(f"/stock/{quote(_symbol(symbol), safe='')}/disclosures", params={"limit": str(limit)})
        for item in data.get("items", []):
            if isinstance(item.get("pdf_url"), str) and item["pdf_url"].startswith("/edinet/"):
                continue
            item.pop("pdf_url", None)
        return data

    @server.tool(annotations=MARKET_READ)
    async def get_peer_comparison(symbol: str) -> dict[str, Any]:
        """同業種での ROE・PER・PBR などの中央値、順位、比較件数と最大10社の情報を取得します。"""
        return await client.get(f"/stock/{quote(_symbol(symbol), safe='')}/peers")

    @server.tool(annotations=MARKET_READ)
    async def get_valuation_history(symbol: str) -> dict[str, Any]:
        """最大5期の年次 PER・PBR、現在の指標、過去の最小値・中央値・最大値を取得します。"""
        return await client.get(f"/stock/{quote(_symbol(symbol), safe='')}/valuation-history")

    @server.tool(annotations=MARKET_READ)
    async def get_price_history(
        symbol: str, start_date: str | None = None, end_date: str | None = None, interval: HistoryInterval = "1d",
    ) -> dict[str, Any]:
        """株価履歴の統計と最大120件の終値を返します。日付は YYYY-MM-DD 形式で、両方を省略すると直近1年です。"""
        path = f"/stock/{quote(_symbol(symbol), safe='')}/history"
        if start_date is None and end_date is None:
            today = utcnow().date()
            start = shift_years(today, -1)
            if shift_years(start, 1) < today:
                # Align with the API's maximum-span check on February 29.
                start += timedelta(days=1)
            start_date, end_date = start.isoformat(), today.isoformat()
        params = {"interval": interval}
        if start_date is not None:
            params["start_date"] = start_date
        if end_date is not None:
            params["end_date"] = end_date
        data = await client.get(path, params=params)
        bars = sorted(data.pop("history"), key=lambda bar: bar["date"])
        return {
            **data, "interval": interval, "summary": _price_summary(bars),
            "history": [{"date": bar["date"], "close": bar["close"]} for bar in _sample(bars, 120)],
        }

    @server.tool(annotations=MARKET_READ)
    async def get_news(symbol: str, limit: int = 10) -> dict[str, Any]:
        """銘柄のニュースの見出し、発行元、公開日時（UTC）、リンクを最大30件取得します。"""
        data = await client.get(f"/stock/{quote(_symbol(symbol), safe='')}/news")
        fields = ("title", "publisher", "published_at", "url")
        data["news"] = [{key: article.get(key) for key in fields} for article in data["news"][:max(1, min(limit, 30))]]
        return data

    @server.tool(annotations=MARKET_READ)
    async def get_exchange_rate(pair: str = "USDJPY") -> dict[str, Any]:
        """為替レートを取得します。通貨ペアは USDJPY または USDJPY=X の形式で指定します。"""
        pair = pair.strip().upper()
        if not re.fullmatch(r"[A-Z]{6}(?:=X)?", pair):
            raise ToolError("為替ペアは USDJPY または USDJPY=X のように英字6文字で指定してください")
        return await client.get(f"/forex/{quote(pair, safe='')}")

    return server
