"""One-minute bars and the session calendar.

The synthetic calendar runs every contract on one regular session, 14:30 to 21:00 UTC
(08:30 to 15:00 Chicago in winter), 390 one-minute bars, weekdays only, no holidays and
no daylight saving. A bar's ``ts`` is its open time; it closes at ``ts + 60``. Each bar
carries the top of the book when it opens, the spread in ticks and the size at the best bid
and offer, from which synthetic.depth_snapshot builds ten levels a side.
"""
from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import date, datetime, timezone

SESSION_OPEN = 14 * 3600 + 30 * 60
SESSION_BARS = 390
BAR_SECONDS = 60


@dataclass(frozen=True, slots=True)
class Bar:
    symbol: str
    ts: int
    open: float
    high: float
    low: float
    close: float
    volume: int
    spread: int = 1          # quoted spread in ticks when the bar opens
    size: int = 1000         # contracts displayed at the best bid and the best offer

    @property
    def end(self) -> int:
        return self.ts + BAR_SECONDS


def session_day(ts: int) -> int:
    """Days since the epoch; every bar of a session shares it."""
    return ts // 86400


def session_minute(ts: int) -> int:
    """0 for the opening bar, 389 for the last bar of the session."""
    return (ts % 86400 - SESSION_OPEN) // BAR_SECONDS


def fmt_ts(ts: int) -> str:
    return time.strftime("%Y%m%dT%H%MZ", time.gmtime(ts))


def parse_day(s: str) -> int:
    """'2025-01-01' -> epoch seconds at 00:00 UTC."""
    d = date.fromisoformat(s)
    return int(datetime(d.year, d.month, d.day, tzinfo=timezone.utc).timestamp())


def iso_day(ts: int) -> str:
    return time.strftime("%Y-%m-%d", time.gmtime(ts))
