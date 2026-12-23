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
  falls from 60% in 2023-24 to 10% in the final year.

Nothing here is fitted to real prices. Prices are integer ticks times the tick size.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

import numpy as np

from .bars import BAR_SECONDS, SESSION_BARS, SESSION_OPEN, Bar, parse_day
from .config import DATA_DIR, load_instruments

SEED = 20251231
START, END = "2023-01-02", "2025-12-31"

# vol: ticks per minute; drift_sd: ticks per minute; drift_hl: minutes;
# drive: share of opening-drive days by year; drive_ticks: extra ticks per minute for drive_minutes.
WORLD = {
    "MES": dict(start=4800.0, vol=4.0, drift_hl=60, drift_sd=0.40, drift_morning=0.3,
                drive={2023: 0.6, 2024: 0.6, 2025: 0.1}, drive_ticks=0.40, drive_minutes=90),
    "MNQ": dict(start=17000.0, vol=16.0, drift_hl=60, drift_sd=1.4),
    "MGC": dict(start=2000.0, vol=5.0, drift_hl=90, drift_sd=0.45),
    "MCL": dict(start=75.00, vol=4.0, drift_hl=5, drift_sd=0.9),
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

    def __len__(self) -> int:
        return len(self.ts)

    def __iter__(self):
        s = self.symbol
        for t, o, h, lo, c, v in zip(self.ts.tolist(), self.open.tolist(), self.high.tolist(),
                                     self.low.tolist(), self.close.tolist(), self.volume.tolist()):
            yield Bar(s, t, o, h, lo, c, v)

    def between(self, start_ts: int | None = None, end_ts: int | None = None) -> "BarArray":
        lo = 0 if start_ts is None else int(np.searchsorted(self.ts, start_ts, "left"))
        hi = len(self.ts) if end_ts is None else int(np.searchsorted(self.ts, end_ts, "left"))
        return BarArray(self.symbol, self.ts[lo:hi], self.open[lo:hi], self.high[lo:hi],
                        self.low[lo:hi], self.close[lo:hi], self.volume[lo:hi])

    def day(self, day_index: int) -> "BarArray":
        return self.between_rows(day_index * SESSION_BARS, (day_index + 1) * SESSION_BARS)

    def between_rows(self, lo: int, hi: int) -> "BarArray":
        return BarArray(self.symbol, self.ts[lo:hi], self.open[lo:hi], self.high[lo:hi],
                        self.low[lo:hi], self.close[lo:hi], self.volume[lo:hi])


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
    vol = rng.integers(200, 4000, n * SESSION_BARS).astype(np.int32)

    def px(a):
        return np.round(a.ravel() * tick, 10)

    return BarArray(symbol, ts, px(opens), px(highs), px(lows), px(closes), vol)


def write_all(out_dir: Path = DATA_DIR / "bars", start: str = START, end: str = END,
              seed: int = SEED) -> dict[str, int]:
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    counts = {}
    for sym in SYMBOLS:
        b = generate(sym, start, end, seed)
        np.savez_compressed(out_dir / f"{sym}.npz", ts=b.ts, open=b.open, high=b.high, low=b.low,
                            close=b.close, volume=b.volume)
        counts[sym] = len(b)
    return counts


def load(symbol: str, data_dir: Path = DATA_DIR / "bars") -> BarArray:
    path = Path(data_dir) / f"{symbol}.npz"
    if not path.exists():
        raise FileNotFoundError(f"{path} is missing: run `tradebot seed` first")
    z = np.load(path)
    return BarArray(symbol, z["ts"], z["open"], z["high"], z["low"], z["close"], z["volume"])
