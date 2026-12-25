"""Portfolio analytics API responses."""

from datetime import date

from pydantic import BaseModel

from app.validation import RiskPeriod


class ValuationPoint(BaseModel):
    date: date
    total_value_jpy: float
    cash_jpy: int
    provisional: bool


class PortfolioHistory(BaseModel):
    list_id: int
    history: list[ValuationPoint]


class Drawdown(BaseModel):
    pct: float
    peak_date: date
    trough_date: date


class DayReturn(BaseModel):
    pct: float
    date: date


class MonthReturn(BaseModel):
    pct: float
    start_date: date
    end_date: date


class HistoricalVaR(BaseModel):
    loss_pct: float
    loss_jpy: float


class BenchmarkRisk(BaseModel):
    symbol: str
    beta: float | None
    correlation: float | None
    observation_count: int


class RiskMetrics(BaseModel):
    volatility_pct: float | None
    max_drawdown: Drawdown | None
    worst_day: DayReturn | None
    worst_month: MonthReturn | None
    var_95_1d: HistoricalVaR | None
    hhi: float | None
    effective_holdings: float | None
    benchmarks: list[BenchmarkRisk]


class HoldingRisk(BaseModel):
    symbol: str
    name: str
    value_jpy: float | None
    weight_pct: float | None
    volatility_pct: float | None
    risk_contribution_pct: float | None
    data_source: str
    excluded_price_points: int
    data_notes: list[str]


class ExcludedHolding(BaseModel):
    symbol: str
    name: str
    weight_pct: float | None
    first_date: date


class StressImpact(BaseModel):
    label: str
    change_jpy: float
    change_pct: float | None


class StressScenario(StressImpact):
    key: str
    by_asset_class: list[StressImpact]


class HoldingCorrelations(BaseModel):
    symbols: list[str]
    values: list[list[float | None]]
    omitted_count: int


class PortfolioRisk(BaseModel):
    list_id: int
    period: RiskPeriod
    as_of: date
    requested_from_date: date
    from_date: date | None
    to_date: date | None
    excluded_holdings: list[ExcludedHolding]
    coverage_notes: list[str]
    total_value_jpy: float
    observation_count: int
    metrics: RiskMetrics
    holdings: list[HoldingRisk]
    stress: list[StressScenario]
    stress_method: str
    correlation: HoldingCorrelations
    notes: list[str]
