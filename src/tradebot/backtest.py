"""The backtester.

It imports the same strategy classes the execution service runs, plans orders with the
same ``plan_orders`` and fills them with the same order book the simulated broker uses:
orders walk ten levels of depth at the next bar's open after the measured latency, collared,
brackets resting from the fill, targets filled by queue position, real commissions.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

from .bars import Bar
from .book import OrderBook
from .config import Bot, Instrument
from .depth import DepthModel
from .orders import PositionTracker, Target, Trade, plan_orders
from .strategies import Strategy, build
from .tags import CHILD_LEGS, parse_ref


@dataclass(frozen=True)
class OrderRecord:
    bar_ts: int
    ref: str
    side: int
    qty: int
    leg: str
    limit: float


@dataclass
class Stats:
    trades: int
    edge_ticks: float           # mean per contract per trade, before slippage and commission
    gross_ticks: float          # mean per contract per trade, after slippage
    net_usd: float              # mean per trade
    net_total: float
    t_stat: float
    win_rate: float

    def as_dict(self) -> dict:
        return {"trades": self.trades, "edge_ticks_per_trade": round(self.edge_ticks, 2),
                "gross_ticks_per_trade": round(self.gross_ticks, 2),
                "net_usd_per_trade": round(self.net_usd, 2), "net_usd_total": round(self.net_total, 2),
                "t_stat": round(self.t_stat, 2), "win_rate": round(self.win_rate, 3)}


def stats(trades: list[Trade]) -> Stats:
    n = len(trades)
    if n == 0:
        return Stats(0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0)
    nets = [t.net_usd for t in trades]
    mean = sum(nets) / n
    var = sum((x - mean) ** 2 for x in nets) / (n - 1) if n > 1 else 0.0
    t = mean / math.sqrt(var / n) if var > 0 else 0.0
    return Stats(n, sum(t.edge_ticks for t in trades) / n, sum(t.gross_ticks for t in trades) / n, mean,
                 sum(nets), t,
                 sum(x > 0 for x in nets) / n)


@dataclass
class BacktestResult:
    bot: str
    orders: list[OrderRecord] = field(default_factory=list)
    trades: list[Trade] = field(default_factory=list)

    def stats(self, start_ts: int | None = None, end_ts: int | None = None) -> Stats:
        return stats([t for t in self.trades
                      if (start_ts is None or t.entry_ts >= start_ts) and (end_ts is None or t.entry_ts < end_ts)])


def run(bot: Bot, inst: Instrument, bars, strategy: Strategy | None = None,
        depth: DepthModel | None = None, book_source=None) -> BacktestResult:
    strategy = strategy or build(bot, inst)
    book = OrderBook({inst.symbol: inst}, depth, book_source)
    trk = PositionTracker(bot.name, inst)
    res = BacktestResult(bot.name)
    parents: dict[str, int] = {}
    children: dict[str, int] = {}
    target: Target | None = None
    prev = 0
    for step, bar in enumerate(bars):
        fills = book.process_bar(bar, step)
        for f in fills:
            trk.apply(f.ref, f.side, f.qty, f.price, f.ts, f.slip_ticks)
            parents.pop(f.ref, None)
            r = parse_ref(f.ref)
            if r.leg in CHILD_LEGS:
                children.clear()
            elif r.leg == "entry":
                children = {o.ref: o.order_id for o in book.open_orders(bar.symbol)
                            if o.parent_id == f.order_id}
        side = strategy.on_bar(bar)
        changed = side != prev
        if changed:
            prev = side
            target = Target(bot.name, inst.symbol, side * bot.size, bar.ts, bot.stop_ticks, bot.target_ticks)
        if target is None or not (changed or fills or parents):
            continue  # nothing new: planning again would return an empty plan
        plan = plan_orders(target, trk.position, trk.closed_signal, parents, list(children.values()),
                           bar.close, inst)
        for oid in plan.cancel:
            book.cancel(oid)
            parents = {r: o for r, o in parents.items() if o != oid}
            children = {r: o for r, o in children.items() if o != oid}
        for leg in plan.legs:
            oid = book.submit(leg.ref, leg.symbol, leg.side, leg.qty, leg.limit, step,
                              leg.stop_ticks, leg.target_ticks)
            parents[leg.ref] = oid
            res.orders.append(OrderRecord(bar.ts, leg.ref, leg.side, leg.qty, leg.leg, leg.limit))
    res.trades = trk.trades
    return res

