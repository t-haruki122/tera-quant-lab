from datetime import UTC, datetime

from app import cache
from app.market_hours import closed_since
from app.timeutil import to_db


def dt(value: str) -> datetime:
    return datetime.fromisoformat(value).replace(tzinfo=UTC)


def test_us_friday_close_weekend_and_dst_boundary():
    assert closed_since("AAPL", dt("2026-03-06T21:20:00"), dt("2026-03-09T13:29:59"))
    assert not closed_since("AAPL", dt("2026-03-06T21:19:59"), dt("2026-03-09T13:30:00"))
    # After the US DST change, the delayed session opens at 13:30 UTC.
    assert closed_since("AAPL", dt("2026-03-09T13:29:59"), dt("2026-03-09T13:30:00"))
    assert not closed_since("AAPL", dt("2026-03-09T13:30:00"), dt("2026-03-09T13:30:01"))


def test_tokyo_close_fx_weekend_and_crypto():
    assert closed_since("7203.T", dt("2026-01-09T06:50:00"), dt("2026-01-12T00:00:00"))
    assert not closed_since("7203.T", dt("2026-01-09T06:49:59"), dt("2026-01-12T00:00:00"))
    assert closed_since("EURUSD=X", dt("2026-01-10T00:00:00"), dt("2026-01-11T20:59:59"))
    assert not closed_since("EURUSD=X", dt("2026-01-10T00:00:00"), dt("2026-01-11T21:00:01"))
    assert not closed_since("BTC-USD", dt("2026-01-10T00:00:00"), dt("2026-01-12T00:00:00"))


def test_other_exchanges_and_foreign_indices_only_close_for_the_weekend():
    for symbol in ("VOD.L", "0700.HK", "^HSI", "GC=F"):
        assert not closed_since(symbol, dt("2026-01-08T22:00:00"), dt("2026-01-08T23:00:00"))
        assert not closed_since(symbol, dt("2026-01-09T23:59:00"), dt("2026-01-10T12:00:00"))
        assert closed_since(symbol, dt("2026-01-11T01:00:00"), dt("2026-01-11T20:00:00"))
    assert not closed_since("AAPL", dt("2026-01-09T21:30:00"), dt("2026-01-20T10:00:00"))


def test_closed_market_overrides_the_ttl_only_with_a_symbol(monkeypatch, settings):
    settings.cache_stale_max_days = 0
    monkeypatch.setattr(cache, "closed_since", closed_since)
    monkeypatch.setattr(cache, "to_db", lambda: to_db(dt("2026-03-07T12:00:00")))
    cached_at = to_db(dt("2026-03-06T21:20:00"))
    window = cache.CacheWindow(60, "AAPL")
    assert window.metadata(cached_at)["stale"] is False and window.usable_since < cached_at
    assert cache.CacheWindow(60).metadata(cached_at)["stale"] is True
