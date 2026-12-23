"""Fills against order book depth.

Every fill is priced off a book of ``levels`` price levels a side. ``book_source(bar,
tick)`` supplies the book at the bar's open, the moment an order sent at the previous close
arrives; the default is the synthetic depth in ``synthetic.depth_snapshot``. In production
the backtester replayed recorded CME depth from a data vendor; the fill rules are the same.

* A market order or a triggered stop walks the book for its full size: it takes the size at
  the best level, then the next, and so on. The book it meets is moved against it by the
  latency move for its contract and time bucket (config/depth.yaml). Past the last level
  the rest fills one tick further out.
* A triggered stop walks a book of the same shape anchored at its trigger price, because
  the stop fires when a trade prints there. If the bar gaps through the stop, it walks the
  book at the open.
* A resting profit target joins the back of the queue at its price. It fills when price
  trades a tick through it, or when the volume traded at its price clears the size queued
  ahead of it. A bar's volume is taken as spread evenly across its range, one share per tick.

Fill prices are averages across the levels an order took, so they can sit between ticks.
"""
from __future__ import annotations

import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import yaml

from .bars import Bar, session_minute


@dataclass(frozen=True)
class Book:
    bids: tuple   # ((price, size), ...) best first
    asks: tuple

    def side_for(self, order_side: int) -> tuple:
        """The levels an order on this side takes: a buy takes the offers."""
        return self.asks if order_side > 0 else self.bids


def walk(levels: tuple, qty: int, side: int, tick: float) -> float:
    remaining, value = qty, 0.0
    for px, size in levels:
        take = min(remaining, size)
        value += take * px
        remaining -= take
        if remaining == 0:
            return value / qty
    return (value + remaining * (levels[-1][0] + side * tick)) / qty


def anchored(book: Book, side: int, price: float, tick: float) -> Book:
    """The same sizes, with the side a stop of this side takes starting at ``price``."""
    lv = book.side_for(side)
    moved = tuple((price + side * k * tick, size) for k, (_, size) in enumerate(lv))
    return Book(bids=moved, asks=book.asks) if side < 0 else Book(bids=book.bids, asks=moved)


@dataclass(frozen=True)
class DepthModel:
    levels: int
    buckets: tuple
    latency: dict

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

    def latency_ticks(self, symbol: str, ts: int) -> float:
        d = self.latency[symbol]
        return d.get(self.bucket(symbol, ts), d["normal"])

    def as_dict(self) -> dict:
        return {"levels": self.levels, "buckets": list(self.buckets), "latency": self.latency}


def load_depth(path: Path) -> DepthModel:
    raw = yaml.safe_load(Path(path).read_text())
    return DepthModel(int(raw["levels"]), tuple(raw["buckets"]), raw["latency_ticks"])


BookSource = Callable[[Bar, float, int], Book]
