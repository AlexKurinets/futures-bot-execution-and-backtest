"""Working orders and the fill model, shared by the backtester and the simulated broker.

Orders fill against order book depth (depth.py):

* Entries and exits are sent as limits ``collar_ticks`` through the last trade. On the
  first bar after submission they walk the book at that bar's open for their full size,
  moved against them by the latency for the contract and minute. If that average is beyond
  the collar, they fill at the collar price if the bar trades there, or keep resting.
* A protective stop fires when the bar trades through it and walks a book anchored at its
  price; if the bar gaps through, it walks the book at the open.
* A profit target joins the back of the queue at its price. It fills at its price when the
  bar trades a tick through it or when the volume traded at its price clears the queue
  ahead of it, and at the open if the bar opens beyond it.
* Stops and targets are children of the entry. They are created with the entry, become
  active when it fills and are priced from its fill price, so the position is protected at
  the broker from the first bar. They are one-cancels-other. If a bar reaches both, the
  stop is taken first.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

from .bars import Bar
from .config import Instrument, default_depth
from .depth import Book, DepthModel, anchored, walk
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
    queue_ahead: float | None = None   # a resting target's place in the queue, in contracts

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


def _default_source(bar: Bar, tick: float, levels: int) -> Book:
    from .synthetic import depth_snapshot
    return depth_snapshot(bar, tick, levels)


class OrderBook:
    def __init__(self, instruments: dict[str, Instrument], depth: DepthModel | None = None,
                 book_source: Callable[[Bar, float, int], Book] | None = None, first_id: int = 1):
        self.instruments = instruments
        self.depth = depth or default_depth()
        self.book_source = book_source or _default_source
        self.orders: dict[int, Order] = {}
        self._next = first_id

    # ---------------------------------------------------------------- the fill model
    def book_at(self, bar: Bar) -> Book:
        return self.book_source(bar, self.instruments[bar.symbol].tick_size, self.depth.levels)

    def market_price(self, side: int, qty: int, bar: Bar, book: Book) -> float:
        tick = self.instruments[bar.symbol].tick_size
        lat = self.depth.latency_ticks(bar.symbol, bar.ts) * tick
        return walk(book.side_for(side), qty, side, tick) + side * lat

    def market_fill(self, o: Order, bar: Bar, book: Book) -> float | None:
        inst = self.instruments[bar.symbol]
        px = self.market_price(o.side, o.qty, bar, book)
        if o.side * (px - o.price) <= EPS:
            return _px(px)
        reached = bar.low <= o.price + EPS if o.side > 0 else bar.high >= o.price - EPS
        return inst.round_price(o.price) if reached else None

    def stop_fill(self, c: Order, bar: Bar, book: Callable[[], Book], gap_allowed: bool) -> tuple[float, float] | None:
        """Returns (fill price, reference price) or None. ``book`` builds the book only if the stop fires."""
        tick = self.instruments[bar.symbol].tick_size
        if gap_allowed and c.side * (bar.open - c.price) >= -EPS:
            return _px(self.market_price(c.side, c.qty, bar, book())), bar.open
        hit = bar.low <= c.price + EPS if c.side < 0 else bar.high >= c.price - EPS
        if not hit:
            return None
        at_stop = anchored(book(), c.side, c.price, tick)
        return _px(self.market_price(c.side, c.qty, bar, at_stop)), c.price

    def queue_at(self, side: int, price: float, bar: Bar, book: Book) -> float:
        """Size queued ahead of a new resting order at ``price``: the size on that level of the
        book, or the deepest level's size if the price is beyond the book."""
        tick = self.instruments[bar.symbol].tick_size
        levels = book.bids if side > 0 else book.asks        # a resting buy joins the bids
        k = round(abs(price - levels[0][0]) / tick)
        return float(levels[min(k, len(levels) - 1)][1])

    def target_fill(self, c: Order, bar: Bar, gap_allowed: bool) -> float | None:
        tick = self.instruments[bar.symbol].tick_size
        if c.side < 0:
            if gap_allowed and bar.open >= c.price - EPS:
                return _px(bar.open)
            through, touched = bar.high >= c.price + tick - EPS, bar.high >= c.price - EPS
        else:
            if gap_allowed and bar.open <= c.price + EPS:
                return _px(bar.open)
            through, touched = bar.low <= c.price - tick + EPS, bar.low <= c.price + EPS
        if through:
            return c.price
        if touched:
            levels_traded = round((bar.high - bar.low) / tick) + 1
            c.queue_ahead -= bar.volume / levels_traded
            if c.queue_ahead <= 0:
                return c.price
        return None

    # ---------------------------------------------------------------- orders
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
        mine = [o for o in self.orders.values() if o.symbol == bar.symbol]
        if not mine:
            return []
        built: list[Book] = []

        def book() -> Book:            # built only when a fill is attempted
            if not built:
                built.append(self.book_at(bar))
            return built[0]

        fills: list[Fill] = []
        activated: set[int] = set()
        for o in sorted((o for o in mine if o.kind == "mkt" and o.step < step), key=lambda o: o.order_id):
            px = self.market_fill(o, bar, book())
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
                    if c.kind == "lmt":
                        c.queue_ahead = self.queue_at(c.side, c.price, bar, book())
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
                    got = self.stop_fill(c, bar, book, gap)
                    if got is None:
                        continue
                    px, ref_px = got
                    slip = _slip(c.side, px, ref_px, inst)
                else:
                    px = self.target_fill(c, bar, gap)
                    if px is None:
                        continue
                    slip = 0.0
                fills.append(Fill(c.order_id, c.ref, c.symbol, c.side, c.qty, px, c.kind, bar.ts, slip))
                for k in groups[pid]:
                    self.orders.pop(k.order_id, None)
                break
        return fills
