"""Shared validators for API input."""

import re
from calendar import monthrange
from datetime import date
from typing import Annotated, Literal

from pydantic import AfterValidator, BeforeValidator, Field

FUND_PREFIX = "FUND-"
FUND_CODE = re.compile(r"[0-9A-Z]{8}")


def fund_code(symbol: str) -> str | None:
    return symbol.removeprefix(FUND_PREFIX) if symbol.startswith(FUND_PREFIX) else None


def normalize_symbol(value: str) -> str:
    value = value.strip()
    if not re.fullmatch(r"[A-Za-z0-9^][A-Za-z0-9.^=\-]{0,19}", value):
        raise ValueError("symbol は英数字または ^ . = - で20文字以内にしてください")
    symbol = value.upper()
    if (code := fund_code(symbol)) is not None and not FUND_CODE.fullmatch(code):
        raise ValueError("投資信託のシンボルは FUND- に続けて8桁の英数字で指定してください")
    return symbol


def currency_code(value: object) -> str | None:
    if not isinstance(value, str) or not (code := value.strip()):
        return None
    # Yahoo uses GBp for pence and GBP for pounds. Keep these separate.
    return code if code == "GBp" else code.upper()


def require_iso_date(value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        raise ValueError("日付は YYYY-MM-DD 形式で指定してください")
    return value


def shift_years(day: date, years: int) -> date:
    year = day.year + years
    if year < 1:
        return date.min
    if year > 9999:
        return date.max
    return day.replace(year=year, day=min(day.day, monthrange(year, day.month)[1]))


Symbol = Annotated[str, AfterValidator(normalize_symbol)]
ISODate = Annotated[date, BeforeValidator(require_iso_date)]
HistoryInterval = Literal["1d", "1wk", "1mo"]
RiskPeriod = Literal["1y", "3y"]
PORTFOLIO_HISTORY_MAX_DAYS = 1096
SQLiteID = Annotated[int, Field(gt=0, le=2**63 - 1)]
