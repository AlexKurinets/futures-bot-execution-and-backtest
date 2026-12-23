"""A simulated gateway in front of a simulated exchange.

The exchange side (resting orders, fills) keeps running while the gateway is down, as it
does at the CME during an IB Gateway restart: a stop placed before the restart can fill
while the client is disconnected, and the client learns about it from the executions
when it reconnects.

Behaviours used by the tests and the replay sessions:
* ``restart(down_steps)``: drop the client session; reconnecting fails for that many steps.
* ``drop_next_ack()``: the next order reaches the exchange but the reply is lost and the
  session drops, so the client can't tell whether it was placed.
* ``manual_trade(symbol, qty)``: a trade placed by hand (a phone app), with no reference.
* ``stall(steps)``: the market data feed stops updating for that many steps.
* Positions lag executions by one step, as IB's position updates trail its execution
  reports, so a reconciliation that ignores fills in flight would see false mismatches.
"""
from __future__ import annotations

from ..bars import Bar
from ..book import OrderBook
from ..config import Instrument
from ..depth import DepthModel
from .base import BrokerDisconnected, BrokerOrder, Execution, OrderRequest, PositionSnapshot, Quote


class SimBroker:
    def __init__(self, instruments: dict[str, Instrument], depth: DepthModel | None = None,
                 position_lag: bool = True):
        self.instruments = instruments
        self.book = OrderBook(instruments, depth)
        self.position_lag = position_lag
        self.step_no = 0
        self.now = 0
        self._execs: list[Execution] = []
        self._seq = 0
        self._pos: dict[str, int] = {}
        self._snapshot = PositionSnapshot(0, {})
        self._quotes: dict[str, Quote] = {}
        self._stall = 0
        self.down_steps = 0
        self.client_connected = False
        self._drop_ack = False
        self.placed: list[OrderRequest] = []   # every request that reached the exchange

    # ---------------------------------------------------------------- gateway API
    def _check(self) -> None:
        if not self.client_connected:
            raise BrokerDisconnected("not connected to the gateway")

    def connect(self) -> None:
        if self.down_steps > 0:
            raise BrokerDisconnected("gateway restarting")
        self.client_connected = True

    def place(self, req: OrderRequest) -> int:
        self._check()
        oid = self.book.submit(req.ref, req.symbol, req.side, req.qty, req.limit, self.step_no,
                               req.stop_ticks, req.target_ticks)
        self.placed.append(req)
        if self._drop_ack:
            self._drop_ack = False
            self.client_connected = False
            raise BrokerDisconnected("connection lost before the order was acknowledged")
        return oid

    def cancel(self, order_id: int) -> None:
        self._check()
        self.book.cancel(order_id)

    def open_orders(self) -> list[BrokerOrder]:
        self._check()
        return [BrokerOrder(o.order_id, o.ref, o.symbol, o.side, o.qty, o.kind, o.price, o.parent_id, o.active)
                for o in sorted(self.book.orders.values(), key=lambda o: o.order_id)]

    def executions(self, since_seq: int = 0) -> list[Execution]:
        self._check()
        return [e for e in self._execs if e.seq > since_seq]

    def positions(self) -> PositionSnapshot:
        self._check()
        return self._snapshot

    # ---------------------------------------------------------------- market side
    def quote(self, symbol: str) -> Quote | None:
        return self._quotes.get(symbol)

    def quotes(self) -> dict[str, Quote]:
        return dict(self._quotes)

    def step(self, bars: list[Bar]) -> list[Execution]:
        """Advance one minute: fill resting orders against these bars, update quotes."""
        self.step_no += 1
        if self.position_lag:
            self._snapshot = PositionSnapshot(self._seq, {s: q for s, q in self._pos.items() if q})
        new: list[Execution] = []
        for bar in bars:
            inst = self.instruments[bar.symbol]
            for f in self.book.process_bar(bar, self.step_no):
                new.append(self._record(f.order_id, f.ref, f.symbol, f.side, f.qty, f.price,
                                        f.qty * inst.commission, f.ts, f.slip_ticks))
            if self._stall == 0:
                self._quotes[bar.symbol] = Quote(bar.close, bar.end)
            self.now = max(self.now, bar.end)
        if self._stall > 0:
            self._stall -= 1
        if self.down_steps > 0:
            self.down_steps -= 1
        if not self.position_lag:
            self._snapshot = PositionSnapshot(self._seq, {s: q for s, q in self._pos.items() if q})
        return new

    def _record(self, order_id, ref, symbol, side, qty, price, commission, ts, slip=0.0) -> Execution:
        self._seq += 1
        e = Execution(self._seq, order_id, ref, symbol, side, qty, price, commission, ts, slip)
        self._execs.append(e)
        self._pos[symbol] = self._pos.get(symbol, 0) + side * qty
        return e

    # ---------------------------------------------------------------- test controls
    def restart(self, down_steps: int = 1) -> None:
        self.client_connected = False
        self.down_steps = down_steps

    def drop_next_ack(self) -> None:
        self._drop_ack = True

    def manual_trade(self, symbol: str, qty: int, price: float | None = None) -> Execution:
        q = self._quotes.get(symbol)
        px = price if price is not None else (q.price if q else 0.0)
        inst = self.instruments[symbol]
        return self._record(0, "", symbol, 1 if qty > 0 else -1, abs(qty), px, abs(qty) * inst.commission,
                            self.now)

    def stall(self, steps: int) -> None:
        self._stall = steps

    def true_positions(self) -> dict[str, int]:
        return {s: q for s, q in self._pos.items() if q}
