"""The seven bots' rules. All are textbook rules; none is a proprietary strategy."""
from __future__ import annotations

import math
from collections import deque

from ..bars import Bar
from .base import Ema, Strategy, Wilder


class EmaTrend(Strategy):
    """index_trend: hold the side of a fast EMA against a slow EMA, with a band to cut churn."""
    kind = "ema_trend"

    def reset_session(self):
        self.fast = Ema(self.params["fast"])
        self.slow = Ema(self.params["slow"])
        self.band = self.params.get("band_ticks", 0) * self.params.get("_tick", 0.25)
        self.held = 0

    def decide(self, bar: Bar, minute: int) -> int:
        f = self.fast.update(bar.close)
        s = self.slow.update(bar.close)
        if self.slow.n < self.params["slow"]:
            return 0
        if f > s + self.band:
            self.held = 1
        elif f < s - self.band:
            self.held = -1
        return self.held


class OpeningRange(Strategy):
    """index_opening_range: the first close outside the opening range sets the side; flat by exit_minute."""
    kind = "opening_range"

    def reset_session(self):
        self.hi = -math.inf
        self.lo = math.inf
        self.held = 0

    def decide(self, bar: Bar, minute: int) -> int:
        n = self.params["range_minutes"]
        if minute >= self.params.get("exit_minute", 10**9):
            self.held = 0
            return 0
        if minute < n:
            self.hi = max(self.hi, bar.high)
            self.lo = min(self.lo, bar.low)
            return 0
        if self.held == 0:
            if bar.close > self.hi:
                self.held = 1
            elif bar.close < self.lo:
                self.held = -1
        return self.held


class ZScoreReversion(Strategy):
    """index_mean_reversion: fade a stretch of entry_z standard deviations, exit at the mean."""
    kind = "zscore_reversion"

    def reset_session(self):
        self.win = deque(maxlen=self.params["lookback"])
        self.held = 0

    def decide(self, bar: Bar, minute: int) -> int:
        self.win.append(bar.close)
        n = self.params["lookback"]
        if len(self.win) < n:
            return 0
        mean = sum(self.win) / n
        var = sum((x - mean) ** 2 for x in self.win) / n
        sd = math.sqrt(var)
        if sd == 0:
            return self.held
        z = (bar.close - mean) / sd
        entry = self.params["entry_z"]
        if self.held == 0:
            if z > entry:
                self.held = -1
            elif z < -entry:
                self.held = 1
        elif (self.held == 1 and z >= 0) or (self.held == -1 and z <= 0):
            self.held = 0
        return self.held


class DonchianBreakout(Strategy):
    """gold_breakout: go with a close beyond the prior channel high or low; reverse on the other side."""
    kind = "donchian_breakout"

    def reset_session(self):
        self.highs = deque(maxlen=self.params["channel"])
        self.lows = deque(maxlen=self.params["channel"])
        self.held = 0

    def decide(self, bar: Bar, minute: int) -> int:
        n = self.params["channel"]
        if len(self.highs) == n:
            if bar.close > max(self.highs):
                self.held = 1
            elif bar.close < min(self.lows):
                self.held = -1
        self.highs.append(bar.high)
        self.lows.append(bar.low)
        return self.held


class ShortMomentum(Strategy):
    """crude_intraday: follow a move of threshold_ticks over lookback bars, for hold bars."""
    kind = "short_momentum"

    def reset_session(self):
        self.closes = deque(maxlen=self.params["lookback"] + 1)
        self.held = 0
        self.left = 0

    def decide(self, bar: Bar, minute: int) -> int:
        self.closes.append(bar.close)
        if self.left > 0:
            self.left -= 1
            if self.left == 0:
                self.held = 0
            return self.held
        if len(self.closes) <= self.params["lookback"]:
            return 0
        move = (self.closes[-1] - self.closes[0]) / self.params.get("_tick", 0.01)
        thr = self.params["threshold_ticks"]
        if move >= thr:
            self.held, self.left = 1, self.params["hold"]
        elif move <= -thr:
            self.held, self.left = -1, self.params["hold"]
        return self.held


class PineTrend(Strategy):
    """Python port of pine/pine_trend.pine: close beyond EMA(length) +/- atr_mult * ATR(14)."""
    kind = "pine_trend"

    def reset_session(self):
        self.ema = Ema(self.params["length"])
        self.atr = Wilder(14)
        self.prev_close = None
        self.held = 0

    def decide(self, bar: Bar, minute: int) -> int:
        tr = bar.high - bar.low if self.prev_close is None else max(
            bar.high - bar.low, abs(bar.high - self.prev_close), abs(bar.low - self.prev_close))
        self.prev_close = bar.close
        atr = self.atr.update(tr)
        e = self.ema.update(bar.close)
        if self.ema.n < self.params["length"] or atr is None:
            return 0
        band = self.params["atr_mult"] * atr
        if bar.close > e + band:
            self.held = 1
        elif bar.close < e - band:
            self.held = -1
        return self.held


class PineReversal(Strategy):
    """Python port of pine/pine_reversal.pine: RSI(length) beyond oversold/overbought, out at 50.

    Judged on bar close, as the alerts now fire. The production version alerted intrabar.
    """
    kind = "pine_reversal"

    def reset_session(self):
        n = self.params["length"]
        self.up = Wilder(n)
        self.dn = Wilder(n)
        self.prev = None
        self.held = 0

    def decide(self, bar: Bar, minute: int) -> int:
        if self.prev is None:
            self.prev = bar.close
            return 0
        ch = bar.close - self.prev
        self.prev = bar.close
        u = self.up.update(max(ch, 0.0))
        d = self.dn.update(max(-ch, 0.0))
        if u is None or d is None:
            return 0
        rsi = 100.0 if d == 0 else 100.0 - 100.0 / (1.0 + u / d)
        lo = self.params["oversold"]
        hi = 100 - lo
        if self.held == 0:
            if rsi < lo:
                self.held = 1
            elif rsi > hi:
                self.held = -1
        elif (self.held == 1 and rsi >= 50) or (self.held == -1 and rsi <= 50):
            self.held = 0
        return self.held


KINDS = {c.kind: c for c in (EmaTrend, OpeningRange, ZScoreReversion, DonchianBreakout, ShortMomentum,
                             PineTrend, PineReversal)}
