"""Daily portfolio valuations and their shared holdings identity."""

import asyncio
import logging
from datetime import date, datetime, time, timedelta
from math import isfinite

from sqlalchemy import and_, select, update
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app import database
from app.config import Settings
from app.market_indicators import is_non_company
from app.models.db_models import PortfolioSnapshot, UserList, UserListItem
from app.timeutil import JST, to_db, utcnow
from app.validation import fund_code

logger = logging.getLogger(__name__)
CAPTURE_TIME = time(18, 30)
type PortfolioState = tuple[datetime, datetime, int | None, tuple[tuple[str, float], ...]]


def is_holding(symbol: str, shares: float | None) -> bool:
    return (shares is not None and isfinite(shares) and shares > 0
            and (fund_code(symbol) is not None or not is_non_company(symbol)))


def summary_state(summary: dict) -> PortfolioState:
    return (
        datetime.fromisoformat(summary["created_at"]), datetime.fromisoformat(summary["updated_at"]),
        summary["cash_jpy"],
        tuple(sorted((item["symbol"], item["shares"]) for item in summary["items"]
                     if is_holding(item["symbol"], item["shares"]))),
    )


async def read_state(user_id: int, list_id: int, db: AsyncSession) -> PortfolioState:
    rows = (await db.execute(
        select(UserList.created_at, UserList.updated_at, UserList.cash_jpy, UserListItem.symbol, UserListItem.shares)
        .outerjoin(UserListItem, (UserListItem.list_id == UserList.id) & (UserListItem.shares > 0))
        .where(UserList.user_id == user_id, UserList.id == list_id)
        .order_by(UserListItem.symbol)
    )).all()
    if not rows:
        raise ValueError("リストが見つかりません")
    created, updated, cash, _, _ = rows[0]
    return created, updated, cash, tuple(
        (symbol, shares) for _, _, _, symbol, shares in rows
        if symbol is not None and shares is not None and is_holding(symbol, shares)
    )


async def record(user_id: int, list_id: int, summary: dict, db: AsyncSession) -> None:
    portfolio = summary["portfolio"]
    if not portfolio:
        return
    state = summary_state(summary)
    holdings = {
        item["symbol"]: {key: item[key] for key in ("shares", "price", "value_jpy", "currency")}
        for item in summary["items"]
        if is_holding(item["symbol"], item["shares"]) and item.get("value_jpy") is not None
    }
    if not holdings or len(holdings) != len(state[3]):
        return

    try:
        async with AsyncSession(bind=db.bind) as writer, writer.begin():
            # Serialize with shares/cash writes, list replacement and deletion.
            owned = await writer.scalar(update(UserList).where(
                UserList.id == list_id, UserList.user_id == user_id,
            ).values(updated_at=UserList.updated_at).returning(UserList.id))
            if owned is None or await read_state(user_id, list_id, writer) != state:
                return
            now = utcnow()
            values = {
                "user_id": user_id,
                "total_value_jpy": portfolio["total_value_jpy"],
                "cash_jpy": portfolio["cash_jpy"],
                "holdings": holdings,
                "usd_jpy": (portfolio["usd_jpy"] or {}).get("rate"),
                "provisional": True,
                "created_at": to_db(now),
            }
            stmt = insert(PortfolioSnapshot).values(list_id=list_id, date=now.astimezone(JST).date(), **values)
            await writer.execute(stmt.on_conflict_do_update(
                index_elements=[PortfolioSnapshot.list_id, PortfolioSnapshot.date],
                set_={key: getattr(stmt.excluded, key) for key in values},
            ))
    except SQLAlchemyError:
        logger.exception("Portfolio snapshot write failed for list %s", list_id)


async def get_history(user_id: int, list_id: int, days: int, db: AsyncSession) -> dict:
    today = utcnow().astimezone(JST).date()
    rows = (await db.execute(
        select(UserList.id, PortfolioSnapshot.date, PortfolioSnapshot.total_value_jpy,
               PortfolioSnapshot.cash_jpy, PortfolioSnapshot.provisional)
        .outerjoin(PortfolioSnapshot, and_(
            PortfolioSnapshot.list_id == UserList.id, PortfolioSnapshot.user_id == user_id,
            PortfolioSnapshot.date.between(today - timedelta(days=days - 1), today),
        ))
        .where(UserList.id == list_id, UserList.user_id == user_id)
        .order_by(PortfolioSnapshot.date)
    )).all()
    if not rows:
        raise ValueError("リストが見つかりません")
    return {"list_id": list_id, "history": [
        {"date": day, "total_value_jpy": value, "cash_jpy": cash, "provisional": provisional}
        for _, day, value, cash, provisional in rows if day is not None
    ]}


async def capture_daily(day: date, settings: Settings) -> None:
    from app.services.watchlist_service import get_list_summary

    cutoff = to_db(datetime.combine(day, CAPTURE_TIME, JST))
    async with database.AsyncSessionLocal() as db:
        rows = (await db.execute(
            select(UserList.user_id, UserList.id, UserListItem.symbol, UserListItem.shares)
            .join(UserListItem, UserListItem.list_id == UserList.id)
            .outerjoin(PortfolioSnapshot, (PortfolioSnapshot.list_id == UserList.id) & (PortfolioSnapshot.date == day))
            .where(UserListItem.shares > 0,
                   (PortfolioSnapshot.created_at.is_(None)) | (PortfolioSnapshot.created_at < cutoff))
        )).all()
    pending = iter(dict.fromkeys((user_id, list_id) for user_id, list_id, symbol, shares in rows
                                 if is_holding(symbol, shares)))

    async def worker() -> None:
        for user_id, list_id in pending:
            if utcnow().astimezone(JST).date() != day:
                return
            try:
                async with database.AsyncSessionLocal() as db:
                    await get_list_summary(user_id, list_id, db, min(settings.watchlist_summary_concurrency, 4),
                                           cached=False, holdings_only=True)
            except ValueError:
                # A user can delete a list while the daily job is running.
                continue
            except Exception:
                logger.exception("Daily portfolio capture failed for list %s", list_id)

    await asyncio.gather(worker(), worker())


async def capture_periodically(settings: Settings) -> None:
    last_run = None
    while True:
        now = utcnow().astimezone(JST)
        day = now.date()
        cutoff = datetime.combine(day, CAPTURE_TIME, JST)
        if now >= cutoff and last_run != day:
            try:
                await capture_daily(day, settings)
            except Exception:
                logger.exception("Daily portfolio capture failed")
            last_run = day
        next_run = cutoff if last_run != day and now < cutoff else cutoff + timedelta(days=1)
        await asyncio.sleep(max(0, (next_run - utcnow().astimezone(JST)).total_seconds()))
