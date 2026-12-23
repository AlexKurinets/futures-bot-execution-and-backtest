"""The strategy interface.

A strategy sees one closed bar at a time and returns the side it wants to hold: +1, 0 or
-1. It never sends orders and never sees its fills. The execution layer multiplies the
side by the bot's size, turns the change into a target position and works out the orders.
Every strategy here is intraday: it resets at the first bar of each session and returns 0
for the last ``flat_before_close`` bars, so the exit fills before the close.
"""
from __future__ import annotations

from ..bars import SESSION_BARS, Bar, session_day, session_minute


class Strategy:
    kind = "base"
    flat_before_close = 5

    def __init__(self, **params):
        self.params = params
        self._day = None
        self.side = 0

    def on_bar(self, bar: Bar) -> int:
        day = session_day(bar.ts)
        if day != self._day:
            self._day = day
            self.side = 0
            self.reset_session()
        minute = session_minute(bar.ts)
        if minute >= SESSION_BARS - self.flat_before_close:
            self.side = 0
            return 0
        self.side = self.decide(bar, minute)
        return self.side

    def reset_session(self) -> None:  # pragma: no cover - overridden
        pass

    def decide(self, bar: Bar, minute: int) -> int:  # pragma: no cover - overridden
        raise NotImplementedError


class Ema:
    __slots__ = ("alpha", "value", "n")

    def __init__(self, length: int):
        self.alpha = 2.0 / (length + 1.0)
        self.value = None
        self.n = 0

    def update(self, x: float) -> float:
        self.n += 1
        self.value = x if self.value is None else self.value + self.alpha * (x - self.value)
        return self.value


class Wilder:
    """Wilder smoothing, as Pine's ta.rma (used by RSI and ATR)."""
    __slots__ = ("length", "value", "n", "_sum")

    def __init__(self, length: int):
        self.length = length
        self.value = None
        self.n = 0
        self._sum = 0.0

    def update(self, x: float) -> float | None:
        self.n += 1
        if self.n <= self.length:
            self._sum += x
            if self.n == self.length:
                self.value = self._sum / self.length
            return self.value
        self.value = (self.value * (self.length - 1) + x) / self.length
        return self.value
