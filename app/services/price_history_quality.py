"""Identify short-lived anomalies in positive, finite daily prices."""

from dataclasses import dataclass
from datetime import date
from itertools import pairwise
from statistics import median

type Prices = dict[date, float]

NEIGHBOURS = 5
SPIKE_FACTOR = 2.5
LARGE_MOVE = 0.40
REVERSAL_WINDOW = 3
RECOVERY_TOLERANCE = 0.15


@dataclass(frozen=True)
class PriceHistoryQuality:
    prices: Prices
    excluded: set[date]
    large_moves: list[date]


def filter_price_history(prices: Prices) -> PriceHistoryQuality:
    days = sorted(prices)
    values = [prices[day] for day in days]
    excluded: set[date] = set()
    index = 1
    while index < len(days):
        before = values[index - 1]
        if abs(values[index] / before - 1) > LARGE_MOVE:
            for recovery in range(index + 1, min(index + REVERSAL_WINDOW + 1, len(days))):
                if abs(values[recovery] / before - 1) <= RECOVERY_TOLERANCE:
                    excluded.update(days[index:recovery])
                    index = recovery
                    break
        index += 1

    neighbours = [(day, prices[day]) for day in days if day not in excluded]
    values = [value for _, value in neighbours]
    for index in range(1, len(neighbours) - 1):
        before = median(values[max(0, index - NEIGHBOURS):index])
        after = median(values[index + 1:index + NEIGHBOURS + 1])
        # Both sides must corroborate a spike. A lasting split can have a
        # different median on either side, particularly near a series edge.
        if values[index] > SPIKE_FACTOR * max(before, after) or values[index] < min(before, after) / SPIKE_FACTOR:
            excluded.add(neighbours[index][0])

    cleaned = {day: prices[day] for day in days if day not in excluded}
    large_moves = [day for (_, before), (day, value) in pairwise(cleaned.items())
                   if abs(value / before - 1) > LARGE_MOVE]
    return PriceHistoryQuality(cleaned, excluded, large_moves)
