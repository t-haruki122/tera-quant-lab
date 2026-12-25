import asyncio
from datetime import UTC, date, datetime, timedelta
from math import prod, sqrt
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import delete, select

from app import database
from app.models.db_models import PortfolioSnapshot, StockPrice, User, UserList
from app.services import fund_service, stock_service, watchlist_service
from app.services import portfolio_snapshot_service as snapshots
from app.services import risk_service as risk
from app.services.price_history_quality import filter_price_history
from app.timeutil import to_db


def trading_days(count, start=date(2025, 9, 1)):
    days = []
    while len(days) < count:
        if start.weekday() < 5:
            days.append(start)
        start += timedelta(days=1)
    return days


def levels(days, returns, start=100.0):
    values = {days[0]: start}
    for day, change in zip(days[1:], returns, strict=True):
        start *= 1 + change
        values[day] = start
    return values


def test_current_weight_risk_against_hand_calculations():
    days = trading_days(65)
    a = [0.10, -0.10, 0.0, 0.0] * 16
    b = [0.0, 0.10, -0.10, 0.0] * 16
    portfolio = [0.05, -0.0375, -0.0125, 0.0] * 16
    fx = {day: 140 + index / 2 for index, day in enumerate(days)}
    a_prices = levels(days, a)
    usd_prices = {day: close / fx[day] for day, close in levels(days, b).items()}
    prices = {"JP.T": a_prices, "US": usd_prices, "JPY=X": fx, "^N225": a_prices, "ACWI": usd_prices}
    positions = [risk.Position("JP.T", "日本株", "JPY", 2000), risk.Position("US", "米国株", "USD", 500)]
    sources = {
        "JP.T": risk.PriceSource("JP.T", "JPY", "実データ"),
        "US": risk.PriceSource("US", "USD", "実データ"),
    }
    result = risk.analyze(positions, sources, prices, 4000, days[0], days[-1])
    assert result["observation_count"] == 64
    assert (result["from_date"], result["to_date"]) == (days[1], days[-1])
    metrics = result["metrics"]
    variance_sum = 0.05**2 + 0.0375**2 + 0.0125**2
    assert metrics["volatility_pct"] == pytest.approx(sqrt(variance_sum * 16 / 63 * 252) * 100)
    assert [item["volatility_pct"] for item in result["holdings"]] == pytest.approx([sqrt(0.02 * 16 / 63 * 252) * 100] * 2)
    contribution = [item["risk_contribution_pct"] for item in result["holdings"]]
    assert contribution == pytest.approx([0.004375 / variance_sum * 100, -0.0003125 / variance_sum * 100])
    assert sum(contribution) == pytest.approx(100)
    assert metrics["hhi"] == pytest.approx(0.8**2 + 0.2**2)
    assert metrics["effective_holdings"] == pytest.approx(1 / 0.68)
    drawdown = metrics["max_drawdown"]
    assert drawdown["pct"] == pytest.approx((prod(1 + item for item in portfolio) / 1.05 - 1) * 100)
    assert drawdown["peak_date"] == days[1]
    assert drawdown["trough_date"] == days[-2]
    assert metrics["worst_day"]["pct"] == pytest.approx(-3.75)
    month = metrics["worst_month"]
    assert month["pct"] == pytest.approx(min(prod(1 + r for r in portfolio[i:i + 21]) - 1
                                            for i in range(44)) * 100)
    assert days.index(month["end_date"]) - days.index(month["start_date"]) == 21
    assert metrics["var_95_1d"] == pytest.approx({"loss_jpy": 150.0, "loss_pct": 3.75})
    japan, world = metrics["benchmarks"]
    assert japan["beta"] == pytest.approx(0.4375)
    assert world["beta"] == pytest.approx(-0.125)
    assert japan["correlation"] == pytest.approx(0.00875 / sqrt(0.02 * variance_sum))
    assert world["correlation"] == pytest.approx(-0.0025 / sqrt(0.02 * variance_sum))
    assert result["correlation"]["values"][0] == pytest.approx([1.0, -0.5])
    assert result["correlation"]["values"][1] == pytest.approx([-0.5, 1.0])


def test_short_history_is_excluded_from_time_series_but_not_portfolio_totals():
    end = date(2026, 12, 24)
    start_1y, start_3y = date(2025, 12, 24), date(2023, 12, 24)
    days_1y = trading_days(261, start_1y)
    days_3y = trading_days(783, start_3y)
    full = risk.Position("FULL", "Full", "JPY", 900)
    short = risk.Position("SHORT", "Short", "JPY", 100)
    sources = {p.symbol: risk.PriceSource(p.symbol, "JPY", "real") for p in (full, short)}
    prices_1y = {"FULL": levels(days_1y, [0.01, -0.005] * 130),
                 "SHORT": levels(days_1y[40:], [0.03, -0.02] * 110)}
    prices_3y = {"FULL": levels(days_3y, [0.01, -0.005] * 391),
                 "SHORT": levels(days_3y[40:], [0.03, -0.02] * 371)}

    one_year = risk.analyze([full, short], sources, prices_1y, 1200, start_1y, end)
    three_year = risk.analyze([full, short], sources, prices_3y, 1200, start_3y, end)
    baseline = risk.analyze([full], {"FULL": sources["FULL"]}, {"FULL": prices_1y["FULL"]}, 1100, start_1y, end)

    assert one_year["observation_count"] != three_year["observation_count"]
    assert one_year["from_date"] != three_year["from_date"]
    for key in ("volatility_pct", "max_drawdown", "worst_day", "worst_month", "var_95_1d", "benchmarks"):
        assert one_year["metrics"][key] == baseline["metrics"][key]
    assert one_year["from_date"] == baseline["from_date"]
    assert one_year["holdings"][0]["risk_contribution_pct"] == pytest.approx(100)
    assert one_year["holdings"][1]["value_jpy"] == 100
    assert one_year["holdings"][1]["weight_pct"] == pytest.approx(100 / 1200 * 100)
    assert one_year["holdings"][1]["volatility_pct"] is None
    assert one_year["holdings"][1]["risk_contribution_pct"] is None
    assert one_year["excluded_holdings"] == [{"symbol": "SHORT", "name": "Short", "weight_pct": pytest.approx(100 / 1200 * 100),
                                               "first_date": days_1y[40]}]
    assert "SHORT" in one_year["coverage_notes"][0] and str(days_1y[40]) in one_year["coverage_notes"][0]
    assert one_year["metrics"]["var_95_1d"]["loss_jpy"] == baseline["metrics"]["var_95_1d"]["loss_jpy"]
    assert one_year["total_value_jpy"] == 1200
    assert one_year["metrics"]["hhi"] == pytest.approx(0.9**2 + 0.1**2)
    assert one_year["stress"] == risk.stress_results([full, short], 1200)


def test_short_history_fallback_for_majority_and_all_holdings():
    start = date(2025, 1, 1)
    end = date(2026, 1, 1)
    days = trading_days(261, start)
    late = days[30:]
    positions = [risk.Position("A", "A", "JPY", 600), risk.Position("B", "B", "JPY", 400)]
    sources = {p.symbol: risk.PriceSource(p.symbol, "JPY", "real") for p in positions}
    prices = {"A": levels(late, [0.01, -0.01] * 115), "B": levels(days, [0.01, -0.01] * 130)}
    result = risk.analyze(positions, sources, prices, 1000, start, end)
    assert result["excluded_holdings"] == []
    assert result["observation_count"] == 230
    assert "A" in result["coverage_notes"][0] and str(late[0]) in result["coverage_notes"][0]

    all_short = {"A": levels(late, [0.01, -0.01] * 115),
                 "B": levels(late, [-0.01, 0.01] * 115)}
    every = risk.analyze(positions, sources, all_short, 1000, start, end)
    assert every["excluded_holdings"] == []
    assert every["observation_count"] == 230
    assert len(every["coverage_notes"]) == 1


def test_no_price_history_is_not_classified_as_short():
    start = date(2025, 1, 1)
    days = trading_days(65, start)
    positions = [risk.Position("A", "A", "JPY", 100), risk.Position("B", "B", "JPY", 100)]
    sources = {p.symbol: risk.PriceSource(p.symbol, "JPY", "real") for p in positions}
    result = risk.analyze(positions, sources, {"A": levels(days, [0.01, -0.01] * 32), "B": {}}, 200, start, days[-1])
    assert result["excluded_holdings"] == []
    assert result["coverage_notes"] == []
    assert result["observation_count"] == 0


def test_short_history_tolerance_boundary_is_inclusive_then_excludes_next_day():
    start = date(2025, 1, 6)
    end = start + timedelta(days=100)
    days = trading_days(60, start)
    assert days[8] == start + timedelta(days=10)
    common = risk.Position("COMMON", "Common", "JPY", 900)
    boundary = risk.Position("BOUNDARY", "Boundary", "JPY", 100)
    sources = {p.symbol: risk.PriceSource(p.symbol, "JPY", "real") for p in (common, boundary)}
    prices = {"COMMON": levels(days, [0.01] * 59),
              "BOUNDARY": levels(days[8:], [0.02] * 51)}
    included = risk.analyze([common, boundary], sources, prices, 1000, start, end)
    assert included["excluded_holdings"] == []
    sources["BOUNDARY"] = risk.PriceSource("LATER", "JPY", "real")
    prices["LATER"] = levels([start + timedelta(days=11), *days[10:]], [0.02] * 50)
    excluded = risk.analyze([common, boundary], sources, prices, 1000, start, end)
    assert excluded["excluded_holdings"][0]["first_date"] == start + timedelta(days=11)


@pytest.mark.parametrize("unknown", ["FULL", "SHORT"])
def test_short_history_with_an_unknown_value_still_returns_a_result(unknown):
    start = date(2025, 1, 6)
    days = trading_days(200, start)
    positions = [risk.Position(symbol, symbol, "JPY", None if symbol == unknown else 100) for symbol in ("FULL", "SHORT")]
    sources = {p.symbol: risk.PriceSource(p.symbol, "JPY", "real") for p in positions}
    changes = [0.01, -0.01] * 100
    prices = {"FULL": levels(days, changes[:199]), "SHORT": levels(days[60:], changes[:139])}
    result = risk.analyze(positions, sources, prices, 100, start, days[-1])
    assert result["metrics"]["volatility_pct"] is None
    assert result["coverage_notes"]
    if unknown == "SHORT":
        assert result["excluded_holdings"][0]["weight_pct"] is None
        assert "SHORT（比率不明）" in result["coverage_notes"][0]
        assert result["observation_count"] == 199


def test_nothing_short_keeps_metrics_and_has_empty_coverage():
    days = trading_days(65)
    position = risk.Position("A", "A", "JPY", 100)
    source = risk.PriceSource("A", "JPY", "real")
    result = risk.analyze([position], {"A": source}, {"A": levels(days, [0.01, -0.01] * 32)}, 100, days[0], days[-1])
    assert result["coverage_notes"] == []
    assert result["excluded_holdings"] == []
    assert result["observation_count"] == 64


def test_dates_fill_up_to_three_calendar_days_and_aligned_returns_minimum():
    start = date(2025, 9, 1)
    offsets = [0, 1, 3, 4, 7, 8]
    days = [start + timedelta(days=offset) for offset in offsets]
    sources = risk.PriceSource("US", "USD", "実データ")
    fx = risk.filled(dict(zip(days, [100, 110, 110, 110, 120, 125], strict=True)), days)
    close = risk.jpy_prices(sources, {"US": {days[0]: 10, days[4]: 20}}, days, fx)
    assert list(close) == pytest.approx([1000, 1100, 1100, float("nan"), 2400, 2500], nan_ok=True)
    changes = risk.daily_returns(close, days)
    assert list(changes) == pytest.approx([0.1, 0, float("nan"), float("nan"), 1 / 24], nan_ok=True)

    days = trading_days(61)
    position = risk.Position("JP.T", "日本株", "JPY", 100)
    sources = {"JP.T": risk.PriceSource("JP.T", "JPY", "実データ")}
    prices = {"JP.T": levels(days, [0.01, -0.01] * 30)}
    below = risk.analyze([position], sources, prices, 100, days[0], days[-2])
    assert below["observation_count"] == 59
    assert below["metrics"]["volatility_pct"] is None and below["metrics"]["worst_month"] is None
    assert below["holdings"][0]["volatility_pct"] is None and below["correlation"]["values"] == []
    assert "60件未満" in below["notes"][0]
    at_limit = risk.analyze([position], sources, prices, 100, days[0], days[-1])
    assert at_limit["observation_count"] == 60 and at_limit["metrics"]["volatility_pct"] > 0
    assert at_limit["metrics"]["benchmarks"][0]["beta"] is None


def test_topix_proxy_spike_is_removed_before_portfolio_returns():
    days = trading_days(65)
    fund = "FUND-03317172"
    positions = [risk.Position(fund, "TOPIX", "JPY", 750), risk.Position("7203.T", "Toyota", "JPY", 250)]
    sources = {fund: risk.choose_source(positions[0], {}, days[0], days[-1]),
               "7203.T": risk.PriceSource("7203.T", "JPY", "実データ")}
    clean = {"1306.T": dict.fromkeys(days, 400.0), "7203.T": levels(days, [0.01, -0.01] * 32)}
    glitch = {**clean, "1306.T": {**clean["1306.T"], days[32]: 39.2}}
    expected = risk.analyze(positions, sources, clean, 1100, days[0], days[-1])
    result = risk.analyze(positions, sources, glitch, 1100, days[0], days[-1])

    assert result["observation_count"] == expected["observation_count"] == 64
    assert result["metrics"]["volatility_pct"] == pytest.approx(expected["metrics"]["volatility_pct"])
    holding = result["holdings"][0]
    assert holding["symbol"] == fund and holding["risk_contribution_pct"] == 0
    assert holding["excluded_price_points"] == 1
    assert len(holding["data_notes"]) == 1 and "1306.T：異常値を1件除外" in holding["data_notes"][0]
    assert glitch["1306.T"][days[32]] == 39.2


def test_filter_handles_median_outliers_and_reversals_over_three_observations():
    days = trading_days(21)
    median_outlier = [400] * 7 + [250, 150, 100, 150, 250] + [400] * 9
    median_report = filter_price_history(dict(zip(days, median_outlier, strict=True)))
    assert median_report.excluded == {days[9]}

    # Neither 42% drop nor the subsequent prices reach the median threshold.
    # The third observation is the first close within 15% of the original level.
    reversal = [100] * 7 + [58, 70, 80, 86] + [100] * 10
    reversal_report = filter_price_history(dict(zip(days, reversal, strict=True)))
    assert reversal_report.excluded == set(days[7:10])
    assert reversal_report.prices[days[10]] == 86
    assert reversal_report.large_moves == []


def test_genuine_large_moves_and_three_day_crash_survive():
    days = trading_days(65)
    changes = [0.0] * 64
    changes[20], changes[30] = -0.108, 0.084
    changes[40:43] = [-0.10, -0.10, 0.75 / 0.9**2 - 1]
    prices = levels(days, changes, 400)
    result = filter_price_history(prices)
    assert result.prices == prices
    assert result.excluded == set() and result.large_moves == []


@pytest.mark.parametrize("split_at", [1, 32, 64])
def test_persistent_split_is_kept_and_reported(split_at):
    days = trading_days(65)
    prices = {day: 400.0 if index < split_at else 40.0 for index, day in enumerate(days)}
    position = risk.Position("1306.T", "TOPIX", "JPY", 100)
    source = risk.PriceSource("1306.T", "JPY", "実データ")
    result = risk.analyze([position], {position.symbol: source}, {source.symbol: prices}, 100, days[0], days[-1])
    assert result["observation_count"] == 64
    worst = result["metrics"]["worst_day"]
    assert worst["date"] == days[split_at] and worst["pct"] == pytest.approx(-90)
    holding = result["holdings"][0]
    assert holding["excluded_price_points"] == 0
    assert len(holding["data_notes"]) == 1
    assert "分割やデータの不整合の可能性" in holding["data_notes"][0]
    assert days[split_at].isoformat() in holding["data_notes"][0]


def test_fund_nav_selection_proxy_currency_and_batched_requests(monkeypatch, async_db):
    engine, _ = async_db
    start, end = date(2025, 10, 1), date(2026, 9, 30)
    days = trading_days(261, start)

    async def nav(code, _db):
        # TOPIX covers this period; a couple of isolated NAVs do not.
        selected = days if code == "03317172" else [days[0], days[-1]]
        return [{"base_date": day, "nav": 2000 if day == days[31] else 20000} for day in selected]

    active = 0
    peak = 0

    async def fetch(symbol, _db, since, until, *, include_technicals):
        nonlocal active, peak
        assert (since, until, include_technicals) == ("2025-09-28", "2026-09-30", False)
        active += 1
        peak = max(peak, active)
        await asyncio.sleep(0)
        active -= 1
        if symbol == "JPY=X":
            closes = {**dict.fromkeys(days, 150.0), days[30]: 1500.0}
        elif symbol == "SPY":
            closes = levels(days, [0.01, -0.01] * 130)
        else:
            closes = {days[0]: 100.0}
        return {"history": [{"date": day.isoformat(), "close": close} for day, close in closes.items()],
                "stale": symbol == "SPY"}

    history = AsyncMock(side_effect=fetch)
    monkeypatch.setattr(fund_service, "history", nav)
    monkeypatch.setattr(stock_service, "get_history", history)
    positions = [risk.Position(symbol, symbol, "JPY", 100) for symbol in
                 ("FUND-0331418A", "FUND-03311187", "FUND-03317172", "7203.T", "1306.T")]

    async def scenario():
        try:
            return await risk.load_prices(positions, engine, start, end)
        finally:
            await engine.dispose()

    sources, prices, notes = asyncio.run(scenario())
    assert sources["FUND-0331418A"] == risk.PriceSource("ACWI", "USD", "代替指標: ACWI")
    assert sources["FUND-03311187"] == risk.PriceSource("SPY", "USD", "代替指標: SPY")
    assert sources["FUND-03317172"] == risk.PriceSource("FUND-03317172", "JPY", "実データ")
    assert risk.choose_source(positions[2], {}, start, end) == risk.PriceSource("1306.T", "JPY", "代替指標: 1306.T")
    assert len(prices["FUND-03317172"]) == 261
    assert "SPY" in notes[0]
    assert sorted(call.args[0] for call in history.call_args_list) == ["1306.T", "7203.T", "ACWI", "JPY=X", "SPY", "^N225"]
    assert 1 < peak <= 4
    selected = positions[1:3]
    result = risk.analyze(selected, sources, prices, 200, start, end)
    usd, nav_holding = result["holdings"]
    assert "JPY=X：異常値を1件除外" in usd["data_notes"][0] and usd["excluded_price_points"] == 0
    assert "FUND-03317172：異常値を1件除外" in nav_holding["data_notes"][0]
    assert nav_holding["excluded_price_points"] == 1 and nav_holding["volatility_pct"] == 0
    expected_volatility = sqrt(260 / 259 * 252) * 0.5
    assert result["metrics"]["volatility_pct"] == pytest.approx(expected_volatility)


def test_stress_shocks_and_asset_class_totals():
    positions = [risk.Position(symbol, symbol, currency, 1000) for symbol, currency in (
        ("7203.T", "JPY"), ("AAPL", "USD"), ("FUND-0331418A", "JPY"),
        ("FUND-03311187", "JPY"), ("FUND-03317172", "JPY"),
    )]
    result = risk.stress_results(positions, 6000)
    expected = [(-100, -195), (-200, -330), (-200, -210), (-400, -600), (-280, -492)]
    for scenario, (stocks, funds) in zip(result, expected, strict=True):
        assert [item["change_jpy"] for item in scenario["by_asset_class"]] == pytest.approx([stocks, funds, 0])
        assert scenario["change_jpy"] == pytest.approx(stocks + funds)
        assert scenario["change_pct"] == pytest.approx((stocks + funds) / 6000 * 100)


def test_matrix_limit_and_constant_returns():
    days = trading_days(61)
    positions = [risk.Position(str(i), str(i), "JPY", 1) for i in range(17)]
    sources = {pos.symbol: risk.PriceSource(pos.symbol, "JPY", "実データ") for pos in positions}
    prices = {pos.symbol: dict.fromkeys(days, 100.0) for pos in positions}
    result = risk.analyze(positions, sources, prices, 17, days[0], days[-1])
    assert result["metrics"]["volatility_pct"] == 0.0
    assert all(item["risk_contribution_pct"] is None for item in result["holdings"])
    assert result["correlation"] == {"symbols": [str(i) for i in range(15)],
                                     "values": [[None] * 15] * 15, "omitted_count": 2}


def path_for(user, list_id=None):
    return f"/user/{user['id']}/lists/{list_id or user['list_id']}"


def set_holding(client, path, headers, shares):
    assert client.post(f"{path}/items", headers=headers, json={"symbol": "7203.T"}).status_code == 200
    assert client.put(f"{path}/items/7203.T/shares", headers=headers, json={"shares": shares}).status_code == 200


def test_risk_endpoint_cache_follows_shares_cash_and_period_and_accepts_tokens(client, users, monkeypatch):
    alice, bob = users
    path, headers = path_for(alice), alice["headers"]
    set_holding(client, path, headers, 2)

    async def seed():
        async with database.AsyncSessionLocal.begin() as db:
            db.add(StockPrice(symbol="7203.T", interval="quote", timestamp=to_db(), close=100, quote_currency="JPY"))

    client.portal.call(seed)
    today = date(2026, 12, 1)
    monkeypatch.setattr(risk, "utcnow", lambda: datetime.combine(today, datetime.min.time(), UTC))
    days = trading_days(65, today - timedelta(days=110))
    daily = [{"date": day.isoformat(), "close": value} for day, value in
             levels(days, [0.01, -0.01, 0.0, -0.02] * 16).items()]
    daily[31]["close"] /= 10
    mock = AsyncMock(return_value={"history": daily})
    monkeypatch.setattr(stock_service, "get_history", mock)

    token = client.post(f"/user/{alice['id']}/api-tokens", headers=headers, json={
        "name": "リスク", "current_password": "password123",
    }).json()["token"]
    read_headers = {"Authorization": f"Bearer {token}"}
    first = client.get(f"{path}/risk", headers=read_headers)
    assert first.status_code == 200
    assert first.headers["Cache-Control"] == "no-store"
    assert first.json()["total_value_jpy"] == 200
    assert first.json()["observation_count"] == 64 and first.json()["holdings"][0]["data_source"] == "実データ"
    assert first.json()["holdings"][0]["excluded_price_points"] == 1
    assert "7203.T：異常値を1件除外" in first.json()["holdings"][0]["data_notes"][0]
    assert client.get(f"{path}/risk", headers=headers).json() == first.json()
    assert mock.await_count == 4
    three_years = client.get(f"{path}/risk?period=3y", headers=headers).json()
    assert three_years["period"] == "3y" and mock.await_count == 8

    assert client.put(f"{path}/items/7203.T/shares", headers=headers, json={"shares": 3}).status_code == 200
    second = client.get(f"{path}/risk", headers=headers).json()
    assert second["total_value_jpy"] == 300 and mock.await_count == 12
    assert client.put(f"{path}/cash", headers=headers, json={"cash_jpy": 300}).status_code == 200
    third = client.get(f"{path}/risk", headers=headers).json()
    assert third["total_value_jpy"] == 600 and mock.await_count == 16
    assert third["metrics"]["volatility_pct"] == pytest.approx(second["metrics"]["volatility_pct"] / 2)
    assert client.get(f"{path}/history", headers=read_headers).json()["history"] == []
    assert client.get(f"{path_for(bob)}/risk", headers=read_headers).status_code == 403
    assert client.get(f"{path_for(alice, bob['list_id'])}/history", headers=read_headers).status_code == 404
    assert client.get(f"{path}/risk?period=2y", headers=read_headers).status_code == 422
    assert client.get(f"{path}/history?days=1097", headers=read_headers).status_code == 422
    assert client.put(f"{path}/cash", headers=read_headers, json={"cash_jpy": 1}).status_code == 401


def test_snapshot_jst_upsert_history_cascade_and_daily_capture(client, users, monkeypatch, settings):
    alice, bob = users
    settings.portfolio_snapshots_enabled = True
    headers = alice["headers"]
    additional = client.post(f"/user/{alice['id']}/lists", headers=headers, json={"name": "記録"}).json()["id"]
    path = path_for(alice, additional)
    set_holding(client, path, headers, 3)
    assert client.put(f"{path}/cash", headers=headers, json={"cash_jpy": 200}).status_code == 200
    now = datetime(2026, 11, 30, 16, tzinfo=UTC)
    price = 100

    async def quote(symbol, _bind):
        return {"symbol": symbol, "price": price, "currency": "JPY"}

    monkeypatch.setattr(watchlist_service, "get_snapshot", quote)
    monkeypatch.setattr(snapshots, "utcnow", lambda: now)
    assert client.get(f"{path}/summary?cached=true", headers=headers).status_code == 200
    assert client.get(f"{path}/history", headers=headers).json()["history"] == []
    assert client.get(f"{path}/summary", headers=headers).status_code == 200
    price = 110
    assert client.get(f"{path}/summary", headers=headers).status_code == 200
    assert client.get(f"{path}/history", headers=headers).json()["history"] == [
        {"date": "2026-12-01", "total_value_jpy": 530.0, "cash_jpy": 200, "provisional": True},
    ]
    now = datetime(2026, 12, 2, 10, tzinfo=UTC)
    price = 120
    set_holding(client, path_for(bob), bob["headers"], 1)
    client.portal.call(snapshots.capture_daily, date(2026, 12, 2), settings)
    price = 130
    client.portal.call(snapshots.capture_daily, date(2026, 12, 2), settings)
    assert client.get(f"{path}/history?days=1", headers=headers).json()["history"] == [
        {"date": "2026-12-02", "total_value_jpy": 560.0, "cash_jpy": 200, "provisional": True},
    ]
    assert len(client.get(f"{path}/history?days=2", headers=headers).json()["history"]) == 2
    assert "portfolio_snapshots" not in client.get(f"/user/{alice['id']}/export", headers=headers).json()

    async def check_rows():
        async with database.AsyncSessionLocal() as db:
            rows = list(await db.scalars(select(PortfolioSnapshot).order_by(PortfolioSnapshot.total_value_jpy)))
            return [(row.list_id, row.holdings, row.usd_jpy) for row in rows]

    rows = client.portal.call(check_rows)
    assert len(rows) == 3
    assert rows[-1] == (additional, {"7203.T": {"shares": 3.0, "price": 120, "value_jpy": 360.0, "currency": "JPY"}}, None)
    assert client.delete(path, headers=headers).status_code == 200
    assert client.get(f"{path}/history", headers=headers).status_code == 404
    assert len(client.portal.call(check_rows)) == 1

    async def delete_owner():
        async with database.AsyncSessionLocal.begin() as db:
            assert await db.get(UserList, bob["list_id"]) is not None
            await db.execute(delete(User).where(User.id == bob["id"]))

    client.portal.call(delete_owner)
    assert client.portal.call(check_rows) == []
