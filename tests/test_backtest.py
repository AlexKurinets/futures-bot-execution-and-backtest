"""The backtester: exact costs on a hand-made series, and a known edge planted in noise."""
import numpy as np
import pytest

from tradebot.backtest import run
from tradebot.bars import SESSION_BARS, Bar, session_minute
from tradebot.config import Bot
from tradebot.depth import Book
from tradebot.strategies.base import Strategy
from helpers import bar, ts

H = 20                                    # bars each planted move lasts
MARKERS = (60, 120, 180, 240, 300)        # minutes with a signal each session


class Scripted(Strategy):
    kind = "scripted"

    def reset_session(self):
        pass

    def decide(self, b, minute):
        return self.params["sides"].get(minute, self.side)


class Marker(Strategy):
    """Knows where the planted moves are: goes with each one for H bars."""
    kind = "marker"

    def reset_session(self):
        self.left = 0

    def decide(self, b, minute):
        d = self.params["markers"].get(b.ts)
        if d is not None:
            self.left = H
            return d
        if self.left > 0:
            self.left -= 1
            return self.side if self.left > 0 else 0
        return 0


def plain_bot(name="t", contract="MES", size=1):
    return Bot(name, contract, "python", "scripted", size, size, 1e12, {})


def ladder(b, tick, levels):
    """The open is the best bid, the offer one tick up, 10 * (k + 1) contracts on level k."""
    return Book(bids=tuple((b.open - k * tick, 10 * (k + 1)) for k in range(levels)),
                asks=tuple((b.open + (k + 1) * tick, 10 * (k + 1)) for k in range(levels)))


def test_costs_are_exact_on_a_hand_made_series(cfg):
    inst = cfg.inst("MES")
    prices = [5000, 5000, 5001, 5002, 5003, 5004, 5006, 5006]
    bars = [bar("MES", 30 + i, float(p)) for i, p in enumerate(prices)]
    res = run(plain_bot(size=2), inst, bars, Scripted(sides={31: 1, 35: 0}), cfg.depth, ladder)
    (t,) = res.trades
    # signal on minute 31: buy at minute 32's offer (one tick over the open) plus 0.5 ticks of latency;
    # exit signal on minute 35: sell at minute 36's bid (the open) less 0.5 ticks
    assert t.entry_price == pytest.approx(5001.375) and t.exit_price == pytest.approx(5005.875)
    assert t.gross_ticks == pytest.approx(18.0) and t.edge_ticks == pytest.approx(20.0)
    assert t.net_usd == pytest.approx(2 * 4.5 * 5.0 - 4 * 0.62)
    assert [o.leg for o in res.orders] == ["entry", "exit"]


def planted_world(edge_ticks: float, days: int = 200, noise_ticks: float = 2.0, seed: int = 11):
    rng = np.random.default_rng(seed)
    tick = 0.25
    day0 = ts(0) - ts(0) % 86400
    bars, markers, px = [], {}, 5000.0 / tick
    d = 0
    while len(bars) < days * SESSION_BARS:
        day = day0 + d * 86400
        d += 1
        inc = rng.normal(0.0, noise_ticks, SESSION_BARS)
        for m in MARKERS:
            side = int(rng.choice([-1, 1]))
            markers[ts(m, day)] = side
            inc[m + 1:m + 1 + H] += side * edge_ticks / H
        for m in range(SESSION_BARS):
            o = round(px)
            px += inc[m]
            c = round(px)
            bars.append(Bar("MES", ts(m, day), o * tick, max(o, c) * tick, min(o, c) * tick, c * tick, 100))
    return bars, markers


@pytest.mark.parametrize("planted", [6.0, 0.0])
def test_backtester_finds_a_planted_edge_and_nothing_more(cfg, planted):
    inst = cfg.inst("MES")
    bars, markers = planted_world(planted)
    st = run(plain_bot(), inst, bars, Marker(markers=markers), cfg.depth).stats()
    assert st.trades == 200 * len(MARKERS)
    se = 2.0 * H ** 0.5 / st.trades ** 0.5                       # noise in the mean move, ticks
    assert abs(st.edge_ticks - planted) < 4 * se                 # before costs: the planted edge
    # each side: half a one-tick spread on average (the open prints on the bid or the offer) and
    # half a tick of latency
    assert st.gross_ticks == pytest.approx(st.edge_ticks - 2.0, abs=0.1)
    expected_net = (planted - 2.0) * inst.tick_value - 2 * inst.commission
    assert abs(st.net_usd - expected_net) < 4 * se * inst.tick_value + 0.15


def test_no_trade_crosses_the_close(cfg):
    from tradebot import synthetic
    data = synthetic.generate("MES").between_rows(0, SESSION_BARS * 5)
    for name in ("index_trend", "index_opening_range", "pine_reversal"):
        res = run(cfg.bots[name], cfg.inst("MES"), data)
        assert res.trades, name
        for t in res.trades:
            assert t.entry_ts // 86400 == t.exit_ts // 86400
            assert session_minute(t.exit_ts) < SESSION_BARS


def test_stats_window_filters_by_entry_time(cfg):
    inst = cfg.inst("MES")
    prices = [5000.0] * 12
    bars = [bar("MES", i, p) for i, p in enumerate(prices)]
    res = run(plain_bot(), inst, bars, Scripted(sides={1: 1, 3: 0, 6: -1, 8: 0}), cfg.depth)
    assert res.stats().trades == 2
    assert res.stats(start_ts=ts(5)).trades == 1
