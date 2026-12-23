"""Synthetic one-minute bars for the four contracts.

Each market is built from parts whose effect on the strategies is known in advance, so
the backtest results have a known answer:

* noise: Gaussian ticks per minute, scaled by a daily volatility level and a U-shaped
  intraday profile (busier at the open and the close);
* drift: a slowly mean-reverting drift (an Ornstein-Uhlenbeck process) with a half-life
  in minutes. A long half-life rewards trend following and punishes fading; a short one
  leaves only a small, fast edge. On MES the drift is weaker before 16:30 UTC (minute
  120) and reaches full strength by minute 180;
* opening drive (MES only): on some days the first close outside the 30-minute opening
  range starts a move in that direction for the next 90 minutes. The share of such days
  falls from 60% in 2023-24 to 10% in the final year;
* the order book: each bar stores the top of the book at its open, a spread in ticks and
  the size at the best bid and offer (wider and thinner at the open, a little wider at the
  close, and on MCL much wider and thinner after the Wednesday inventory report).
  ``depth_snapshot`` builds ten levels a side from it, deeper levels growing from the best
  one, the same book every time for the same bar.

Nothing here is fitted to real prices. Prices are integer ticks times the tick size.
"""
from __future__ import annotations

import math
import random
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

import numpy as np

from .bars import BAR_SECONDS, SESSION_BARS, SESSION_OPEN, Bar, parse_day
from .config import DATA_DIR, load_instruments
from .depth import Book

SEED = 20251231
START, END = "2023-01-02", "2025-12-31"

# quotes: wide = chance of a spread wider than one tick; size = median contracts at the best bid
#   and offer; floor = the smallest; report = chance of a wide spread after the MCL report;
#   growth = how much each deeper level adds to the best level's size; volume = median per minute.
# vol: ticks per minute; drift_sd: ticks per minute; drift_hl: minutes;
# drive: share of opening-drive days by year; drive_ticks: extra ticks per minute for drive_minutes.
WORLD = {
    "MES": dict(start=4800.0, vol=4.0, drift_hl=60, drift_sd=0.40, drift_morning=0.3,
                drive={2023: 0.6, 2024: 0.6, 2025: 0.1}, drive_ticks=0.40, drive_minutes=90,
                quotes=dict(wide=0.02, size=150, floor=20, growth=0.6, volume=3000)),
    "MNQ": dict(start=17000.0, vol=16.0, drift_hl=60, drift_sd=1.4,
                quotes=dict(wide=0.08, size=15, floor=6, growth=0.4, volume=900)),
    "MGC": dict(start=2000.0, vol=5.0, drift_hl=90, drift_sd=0.45,
                quotes=dict(wide=0.15, size=8, floor=3, growth=0.3, volume=250)),
    "MCL": dict(start=75.00, vol=4.0, drift_hl=5, drift_sd=0.9,
                quotes=dict(wide=0.10, size=12, floor=4, report=0.7, growth=0.4, volume=600)),
}
SYMBOLS = tuple(WORLD)


@dataclass
class BarArray:
    """Column arrays for one contract. Iterating yields Bar objects."""
    symbol: str
    ts: np.ndarray
    open: np.ndarray
    high: np.ndarray
    low: np.ndarray
    close: np.ndarray
    volume: np.ndarray
    spread: np.ndarray
    size: np.ndarray

    def __len__(self) -> int:
        return len(self.ts)

    def __iter__(self):
        s = self.symbol
        for t, o, h, lo, c, v, sp, sz in zip(self.ts.tolist(), self.open.tolist(), self.high.tolist(),
                                             self.low.tolist(), self.close.tolist(), self.volume.tolist(),
                                             self.spread.tolist(), self.size.tolist()):
            yield Bar(s, t, o, h, lo, c, v, sp, sz)

    def between(self, start_ts: int | None = None, end_ts: int | None = None) -> "BarArray":
        lo = 0 if start_ts is None else int(np.searchsorted(self.ts, start_ts, "left"))
        hi = len(self.ts) if end_ts is None else int(np.searchsorted(self.ts, end_ts, "left"))
        return self.between_rows(lo, hi)

    def day(self, day_index: int) -> "BarArray":
        return self.between_rows(day_index * SESSION_BARS, (day_index + 1) * SESSION_BARS)

    def between_rows(self, lo: int, hi: int) -> "BarArray":
        return BarArray(self.symbol, self.ts[lo:hi], self.open[lo:hi], self.high[lo:hi],
                        self.low[lo:hi], self.close[lo:hi], self.volume[lo:hi], self.spread[lo:hi],
                        self.size[lo:hi])


def trading_days(start: str = START, end: str = END) -> list[date]:
    d, last, out = date.fromisoformat(start), date.fromisoformat(end), []
    while d <= last:
        if d.weekday() < 5:
            out.append(d)
        d += timedelta(days=1)
    return out


def _ou(rng: np.random.Generator, days: int, hl: float, sd: float) -> np.ndarray:
    """Drift path per day, shape (days, SESSION_BARS), in ticks per minute."""
    phi = 0.5 ** (1.0 / hl)
    shock = sd * np.sqrt(1.0 - phi * phi)
    out = np.empty((days, SESSION_BARS))
    mu = rng.normal(0.0, sd, days)
    z = rng.standard_normal((days, SESSION_BARS))
    for t in range(SESSION_BARS):
        mu = phi * mu + shock * z[:, t]
        out[:, t] = mu
    return out


def _opening_drive(rng: np.random.Generator, inc: np.ndarray, days: list[date], spec: dict) -> None:
    """On drive days, the first close outside the 30-minute range starts a move in that direction
    of drive_ticks per minute for drive_minutes. Edits ``inc`` in place."""
    share_by_year = {int(k): v for k, v in spec["drive"].items()}
    share = np.array([share_by_year.get(d.year, 0.0) for d in days])
    on = rng.random(len(days)) < share
    rng_minutes, length, size = 30, spec["drive_minutes"], spec["drive_ticks"]
    path = np.cumsum(inc, axis=1)
    hi = path[:, :rng_minutes].max(axis=1)
    lo = path[:, :rng_minutes].min(axis=1)
    level = path[:, rng_minutes - 1].copy()
    side = np.zeros(len(days))
    left = np.zeros(len(days), dtype=int)
    for t in range(rng_minutes, SESSION_BARS):
        level += inc[:, t]
        start = on & (side == 0) & ((level > hi) | (level < lo))
        side[start] = np.where(level[start] > hi[start], 1.0, -1.0)
        left[start] = length
        active = left > 0
        if t + 1 < SESSION_BARS:
            inc[active, t + 1] += side[active] * size
        left[active] -= 1


def _quotes(symbol: str, days: list[date], spec: dict, seed: int) -> tuple[np.ndarray, np.ndarray]:
    """Top of the book at each bar's open: spread in ticks and displayed size in contracts.

    Usually one tick wide; wider and thinner in the first ten minutes, a little wider in the
    last ten, and on MCL much wider and thinner in the five minutes after the Wednesday
    09:30 CT inventory report. Drawn from their own random stream, so prices don't change.
    """
    q = spec["quotes"]
    rng = np.random.default_rng([seed, SYMBOLS.index(symbol) if symbol in SYMBOLS else 99, 1])
    n = len(days)
    minute = np.arange(SESSION_BARS)
    wide = np.full((n, SESSION_BARS), q["wide"])
    thin = np.ones((n, SESSION_BARS))
    wide[:, minute < 10] *= 4.0
    thin[:, minute < 10] = 0.5
    wide[:, minute >= SESSION_BARS - 10] *= 1.5
    if q.get("report"):
        wed = np.array([d.weekday() == 2 for d in days])
        sl = (minute >= 60) & (minute < 65)
        wide[np.ix_(wed, sl)] = q["report"]
        thin[np.ix_(wed, sl)] = 0.35
    u = rng.random((n, SESSION_BARS))
    spread = 1 + (u < wide).astype(np.int32) + (u < wide * wide).astype(np.int32)
    size = np.exp(rng.normal(np.log(q["size"]), 0.5, (n, SESSION_BARS))) * thin
    size = np.maximum(np.round(size), q["floor"]).astype(np.int32)
    return spread.astype(np.int32), size


def generate(symbol: str, start: str = START, end: str = END, seed: int = SEED,
             world: dict | None = None) -> BarArray:
    spec = (world or WORLD)[symbol]
    inst = load_instruments()[symbol]
    rng = np.random.default_rng([seed, SYMBOLS.index(symbol) if symbol in SYMBOLS else 99])
    days = trading_days(start, end)
    n = len(days)
    minute = np.arange(SESSION_BARS)
    profile = 1.0 + 0.8 * np.exp(-minute / 30.0) + 0.4 * np.exp(-(SESSION_BARS - 1 - minute) / 20.0)
    profile /= profile.mean()
    day_vol = np.exp(rng.normal(0.0, 0.3, n) - 0.045)
    sigma = spec["vol"] * day_vol[:, None] * profile[None, :]
    inc = rng.standard_normal((n, SESSION_BARS)) * sigma
    drift = _ou(rng, n, spec["drift_hl"], spec["drift_sd"])
    if "drift_morning" in spec:
        ramp = np.clip((minute - 120) / 60.0, 0.0, 1.0)
        drift *= (spec["drift_morning"] + (1.0 - spec["drift_morning"]) * ramp)[None, :]
    inc += drift
    if "drive" in spec:
        _opening_drive(rng, inc, days, spec)
    gaps = rng.normal(0.0, 12.0 * spec["vol"], n)

    level = spec["start"] / inst.tick_size
    closes = np.empty((n, SESSION_BARS))
    opens = np.empty((n, SESSION_BARS))
    for i in range(n):
        day_open = np.round(level + gaps[i])
        path = np.round(day_open + np.cumsum(inc[i]))
        closes[i] = path
        opens[i, 0] = day_open
        opens[i, 1:] = path[:-1]
        level = path[-1]
    wick_hi = np.round(np.abs(rng.standard_normal((n, SESSION_BARS))) * 0.5 * sigma)
    wick_lo = np.round(np.abs(rng.standard_normal((n, SESSION_BARS))) * 0.5 * sigma)
    highs = np.maximum(opens, closes) + wick_hi
    lows = np.minimum(opens, closes) - wick_lo
    floor = 1.0
    lows = np.maximum(lows, floor)
    day_ts = np.array([parse_day(d.isoformat()) for d in days], dtype=np.int64)
    ts = (day_ts[:, None] + SESSION_OPEN + minute[None, :] * BAR_SECONDS).ravel()
    tick = inst.tick_size
    med = spec["quotes"]["volume"]
    vol = np.maximum(1, np.round(np.exp(rng.normal(np.log(med), 0.5, (n, SESSION_BARS))) * profile[None, :]))
    vol = vol.astype(np.int32).ravel()

    def px(a):
        return np.round(a.ravel() * tick, 10)

    spread, size = _quotes(symbol, days, spec, seed)
    return BarArray(symbol, ts, px(opens), px(highs), px(lows), px(closes), vol, spread.ravel(), size.ravel())


def write_all(out_dir: Path = DATA_DIR / "bars", start: str = START, end: str = END,
              seed: int = SEED) -> dict[str, int]:
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    counts = {}
    for sym in SYMBOLS:
        b = generate(sym, start, end, seed)
        np.savez_compressed(out_dir / f"{sym}.npz", ts=b.ts, open=b.open, high=b.high, low=b.low,
                            close=b.close, volume=b.volume, spread=b.spread, size=b.size)
        counts[sym] = len(b)
    return counts


def load(symbol: str, data_dir: Path = DATA_DIR / "bars") -> BarArray:
    path = Path(data_dir) / f"{symbol}.npz"
    if not path.exists():
        raise FileNotFoundError(f"{path} is missing: run `tradebot seed` first")
    z = np.load(path)
    return BarArray(symbol, z["ts"], z["open"], z["high"], z["low"], z["close"], z["volume"], z["spread"], z["size"])


_CODE = {s: i + 1 for i, s in enumerate(SYMBOLS)}


def depth_snapshot(bar: Bar, tick: float, levels: int = 10) -> Book:
    """Ten levels a side at the bar's open, generated from the bar alone so the backtester
    and the simulated gateway always see the same book. The open printed on the bid or the
    offer with equal odds; the best levels carry the bar's displayed size."""
    growth = WORLD.get(bar.symbol, {}).get("quotes", {}).get("growth", 0.5)
    rnd = random.Random(bar.ts * 16 + _CODE.get(bar.symbol, 0))
    if rnd.random() < 0.5:
        best_bid, best_ask = bar.open, bar.open + bar.spread * tick
    else:
        best_bid, best_ask = bar.open - bar.spread * tick, bar.open

    def levels_from(best: float, sign: int) -> tuple:
        out = [(round(best, 10), bar.size)]
        for k in range(1, levels):
            size = max(1, round(bar.size * (1 + growth * k) * math.exp(rnd.gauss(0.0, 0.35))))
            out.append((round(best + sign * k * tick, 10), size))
        return tuple(out)

    bids = levels_from(best_bid, -1)
    asks = levels_from(best_ask, 1)
    return Book(bids=bids, asks=asks)
