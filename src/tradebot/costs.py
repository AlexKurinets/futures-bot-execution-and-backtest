"""The per-side cost model: half the quoted spread, a delay by time of day, and a size cost.

Every market order and triggered stop pays, per contract and per side,

    half the quoted spread in the minute it fills
  + a delay cost for the contract and time bucket (config/costs.yaml)
  + a size cost when the order is bigger than the size displayed at the best price.

The result is an expected cost in fractional ticks, so fill prices in the backtest and the
simulated gateway are expected-cost prices rather than prices on the tick grid. Spread and
displayed size come with each one-minute bar, so the model can't see a book that thins
out inside the minute.
"""
from __future__ import annotations

import time
from dataclasses import dataclass
from pathlib import Path

import yaml

from .bars import session_minute


@dataclass(frozen=True)
class CostModel:
    buckets: tuple
    delay: dict
    level_ticks: float = 1.0

    def bucket(self, symbol: str, ts: int) -> str:
        minute = session_minute(ts)
        weekday = time.gmtime(ts).tm_wday
        for b in self.buckets:
            lo, hi = b["minutes"]
            if not lo <= minute < hi:
                continue
            if "symbols" in b and symbol not in b["symbols"]:
                continue
            if "weekdays" in b and weekday not in b["weekdays"]:
                continue
            return b["name"]
        return "normal"

    def delay_ticks(self, symbol: str, ts: int) -> float:
        d = self.delay[symbol]
        return d.get(self.bucket(symbol, ts), d["normal"])

    def size_ticks(self, qty: int, displayed: int) -> float:
        """Average extra ticks when the order walks past the displayed size, one level per displayed size."""
        if qty <= displayed or displayed <= 0:
            return 0.0
        remaining, level, extra = qty - displayed, 1, 0.0
        while remaining > 0:
            take = min(remaining, displayed)
            extra += take * level * self.level_ticks
            remaining -= take
            level += 1
        return extra / qty

    def per_side_ticks(self, symbol: str, ts: int, spread: float, displayed: int, qty: int) -> float:
        return spread / 2.0 + self.delay_ticks(symbol, ts) + self.size_ticks(qty, displayed)

    def as_dict(self) -> dict:
        return {"buckets": list(self.buckets), "delay": self.delay, "level_ticks": self.level_ticks}


def load_costs(path: Path) -> CostModel:
    raw = yaml.safe_load(Path(path).read_text())
    return CostModel(tuple(raw["buckets"]), raw["delay_ticks"], float(raw.get("level_ticks", 1)))
