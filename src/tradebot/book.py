"""Working orders and the fill model, shared by the backtester and the simulated broker.

Fill rules. ``cost`` is the per-side cost from costs.py for that contract, minute, quote and
order size: half the quoted spread, a delay by time of day, and a size cost past the
displayed size. Fill prices are expected-cost prices, so they can sit between ticks.

* Entries and exits are sent as limits ``collar_ticks`` through the last trade. On the
  first bar after submission they fill at that bar's open plus cost, unless that is beyond
  the collar; then they fill at the collar price if the bar trades there, or keep resting.
* A protective stop that was already resting fills at the open minus cost if the bar
  gaps through it, otherwise at the stop minus cost when the bar trades through it.
* A profit target fills at the open if the bar opens beyond it, otherwise at its price
  only if the bar trades at least one tick through it (touching is not a fill).
* Stops and targets are children of the entry. They are created with the entry, become
  active when it fills and are priced from its fill price, so the position is protected at
  the broker from the first bar. They are one-cancels-other. If a bar reaches both, the
  stop is taken first.
"""
from __future__ import annotations

from dataclasses import dataclass

from .bars import Bar
from .config import Instrument, default_costs
from .costs import CostModel
from .tags import child_ref

EPS = 1e-9


@dataclass
class Order:
    order_id: int
    ref: str
    symbol: str
    side: int
    qty: int
    kind: str                  # "mkt" (collared limit), "stp" or "lmt"
    price: float | None        # collar limit for mkt; trigger for stp; limit for lmt
    step: int                  # submitted at this step; can fill from the next one
    parent_id: int | None = None
    stop_ticks: int | None = None
    target_ticks: int | None = None
    active: bool = True

    @property
    def is_child(self) -> bool:
        return self.parent_id is not None


@dataclass(frozen=True)
class Fill:
    order_id: int
    ref: str
    symbol: str
    side: int
    qty: int
    price: float
    kind: str
    ts: int
    slip_ticks: float = 0.0     # cost against the bar's open (or the stop price), per contract


def _px(x: float) -> float:
    return round(x, 8)


def _slip(side: int, px: float, ref: float, inst: Instrument) -> float:
    return round((px - ref) * side / inst.tick_size, 6)


def market_fill(side: int, limit: float, bar: Bar, inst: Instrument, cost_ticks: float) -> float | None:
    px = bar.open + side * cost_ticks * inst.tick_size
    if side > 0:
        if px <= limit + EPS:
            return _px(px)
        if bar.low <= limit + EPS:
            return inst.round_price(limit)
    else:
        if px >= limit - EPS:
            return _px(px)
        if bar.high >= limit - EPS:
            return inst.round_price(limit)
    return None


def stop_fill(side: int, stop: float, bar: Bar, inst: Instrument, gap_allowed: bool,
              cost_ticks: float) -> float | None:
    """``side`` is the stop order's side: -1 sells (protects a long), +1 buys."""
    cost = cost_ticks * inst.tick_size
    if side < 0:
        if gap_allowed and bar.open <= stop + EPS:
            return _px(bar.open - cost)
        if bar.low <= stop + EPS:
            return _px(stop - cost)
    else:
        if gap_allowed and bar.open >= stop - EPS:
            return _px(bar.open + cost)
        if bar.high >= stop - EPS:
            return _px(stop + cost)
    return None


def limit_fill(side: int, limit: float, bar: Bar, inst: Instrument, gap_allowed: bool) -> float | None:
    if side < 0:
        if gap_allowed and bar.open >= limit - EPS:
            return inst.round_price(bar.open)
        if bar.high >= limit + inst.tick_size - EPS:
            return inst.round_price(limit)
    else:
        if gap_allowed and bar.open <= limit + EPS:
            return inst.round_price(bar.open)
        if bar.low <= limit - inst.tick_size + EPS:
            return inst.round_price(limit)
    return None


class OrderBook:
    def __init__(self, instruments: dict[str, Instrument], costs: CostModel | None = None, first_id: int = 1):
        self.instruments = instruments
        self.costs = costs or default_costs()
        self.orders: dict[int, Order] = {}
        self._next = first_id

    def _new_id(self) -> int:
        oid = self._next
        self._next += 1
        return oid

    def submit(self, ref: str, symbol: str, side: int, qty: int, limit: float, step: int,
               stop_ticks: int | None = None, target_ticks: int | None = None) -> int:
        if qty <= 0 or side not in (1, -1):
            raise ValueError("qty must be positive and side +1 or -1")
        oid = self._new_id()
        self.orders[oid] = Order(oid, ref, symbol, side, qty, "mkt", limit, step,
                                 stop_ticks=stop_ticks, target_ticks=target_ticks)
        if stop_ticks:
            cid = self._new_id()
            self.orders[cid] = Order(cid, child_ref(ref, "stop"), symbol, -side, qty, "stp", None, step,
                                     parent_id=oid, active=False)
        if target_ticks:
            cid = self._new_id()
            self.orders[cid] = Order(cid, child_ref(ref, "tp"), symbol, -side, qty, "lmt", None, step,
                                     parent_id=oid, active=False)
        return oid

    def cancel(self, order_id: int) -> bool:
        o = self.orders.pop(order_id, None)
        if o is None:
            return False
        if not o.is_child:
            for cid in [c.order_id for c in self.orders.values() if c.parent_id == order_id]:
                self.orders.pop(cid, None)
        return True

    def open_orders(self, symbol: str | None = None) -> list[Order]:
        return [o for o in self.orders.values() if symbol is None or o.symbol == symbol]

    def by_ref(self, ref: str) -> Order | None:
        for o in self.orders.values():
            if o.ref == ref:
                return o
        return None

    def process_bar(self, bar: Bar, step: int) -> list[Fill]:
        if not self.orders:
            return []
        inst = self.instruments[bar.symbol]
        fills: list[Fill] = []
        mine = sorted((o for o in self.orders.values() if o.symbol == bar.symbol and o.step < step),
                      key=lambda o: o.order_id)
        activated: set[int] = set()
        for o in mine:
            if o.kind != "mkt":
                continue
            cost = self.costs.per_side_ticks(bar.symbol, bar.ts, bar.spread, bar.size, o.qty)
            px = market_fill(o.side, o.price, bar, inst, cost)
            if px is None:
                continue
            del self.orders[o.order_id]
            fills.append(Fill(o.order_id, o.ref, o.symbol, o.side, o.qty, px, "mkt", bar.ts,
                              _slip(o.side, px, bar.open, inst)))
            for c in self.orders.values():
                if c.parent_id == o.order_id:
                    ticks = o.stop_ticks if c.kind == "stp" else o.target_ticks
                    sign = -1 if c.kind == "stp" else 1
                    c.price = inst.round_price(px + o.side * sign * ticks * inst.tick_size)
                    c.active = True
                    activated.add(c.order_id)
        groups: dict[int, list[Order]] = {}
        for o in self.orders.values():
            if o.symbol == bar.symbol and o.is_child and o.active:
                groups.setdefault(o.parent_id, []).append(o)
        for pid in sorted(groups):
            kids = sorted(groups[pid], key=lambda c: 0 if c.kind == "stp" else 1)
            for c in kids:
                gap = c.order_id not in activated
                if c.kind == "stp":
                    cost = self.costs.per_side_ticks(bar.symbol, bar.ts, bar.spread, bar.size, c.qty)
                    px = stop_fill(c.side, c.price, bar, inst, gap, cost)
                else:
                    px = limit_fill(c.side, c.price, bar, inst, gap)
                if px is None:
                    continue
                slip = 0.0
                if c.kind == "stp":
                    gapped = gap and ((c.side < 0 and bar.open <= c.price + EPS)
                                      or (c.side > 0 and bar.open >= c.price - EPS))
                    slip = _slip(c.side, px, bar.open if gapped else c.price, inst)
                fills.append(Fill(c.order_id, c.ref, c.symbol, c.side, c.qty, px, c.kind, bar.ts, slip))
                for k in groups[pid]:
                    self.orders.pop(k.order_id, None)
                break
        return fills
