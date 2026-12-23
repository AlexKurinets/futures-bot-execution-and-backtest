"""Target positions, order planning and position tracking.

Strategies publish targets; ``plan_orders`` turns a target and the current state into the
orders still needed. The backtester and the live execution service both call it, which is
what the parity test relies on.

Rules:
* The latest target wins. Sending the same target twice plans nothing the second time.
* A stop or profit target that closes the position ends that signal: the bot is not put
  back in until its strategy produces a new signal.
* A working entry or exit that no longer matches the target is cancelled.
* Changing side or size exits the whole position, then enters the new one as a bracket.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from functools import cached_property

from .bars import fmt_ts
from .config import Instrument
from .tags import make_ref, parse_ref


@dataclass(frozen=True)
class Target:
    strategy: str
    symbol: str
    qty: int
    signal_ts: int
    stop_ticks: int | None = None
    target_ticks: int | None = None
    source: str = "python"

    @cached_property
    def signal_id(self) -> str:
        return fmt_ts(self.signal_ts)


@dataclass(frozen=True)
class Leg:
    ref: str
    strategy: str
    symbol: str
    side: int
    qty: int
    leg: str
    limit: float
    stop_ticks: int | None = None
    target_ticks: int | None = None


@dataclass
class Plan:
    cancel: list[int] = field(default_factory=list)
    legs: list[Leg] = field(default_factory=list)


def collar_price(side: int, last: float, inst: Instrument) -> float:
    return inst.round_price(last + side * inst.collar_ticks * inst.tick_size)


def sign(x: int) -> int:
    return (x > 0) - (x < 0)


def plan_orders(target: Target | None, position: int, closed_signal: str | None,
                working_parents: dict[str, int], children: list[int], last: float,
                inst: Instrument) -> Plan:
    """Orders needed to move from ``position`` (plus working parents) to the target.

    working_parents: ref -> order id of entries and exits not yet filled.
    children: order ids of the stop and target protecting the current position.
    """
    plan = Plan()
    if target is None:
        return plan
    desired = 0 if closed_signal == target.signal_id else target.qty
    wanted: list[Leg] = []
    if desired != position:
        if position != 0:
            side = -sign(position)
            wanted.append(Leg(make_ref(target.strategy, target.signal_ts, "exit"), target.strategy,
                              target.symbol, side, abs(position), "exit", collar_price(side, last, inst)))
        if desired != 0:
            side = sign(desired)
            wanted.append(Leg(make_ref(target.strategy, target.signal_ts, "entry"), target.strategy,
                              target.symbol, side, abs(desired), "entry", collar_price(side, last, inst),
                              target.stop_ticks, target.target_ticks))
    wanted_refs = {leg.ref for leg in wanted}
    for ref, oid in working_parents.items():
        if ref not in wanted_refs:
            plan.cancel.append(oid)
    if position != 0 and desired != position:
        plan.cancel.extend(children)
    plan.legs = [leg for leg in wanted if leg.ref not in working_parents]
    return plan


@dataclass(frozen=True)
class Trade:
    strategy: str
    side: int
    qty: int
    entry_ts: int
    exit_ts: int
    entry_price: float
    exit_price: float
    gross_ticks: float      # per contract, from fill prices (after slippage, before commission)
    net_usd: float          # after commissions and slippage, all contracts
    edge_ticks: float = 0.0  # per contract, before slippage and commission


class PositionTracker:
    """Position, average price and P&L for one bot, built only from its own fills."""

    def __init__(self, strategy: str, inst: Instrument):
        self.strategy = strategy
        self.inst = inst
        self.position = 0
        self.avg = 0.0
        self.realized = 0.0           # USD, net of commissions
        self.closed_signal: str | None = None
        self.trades: list[Trade] = []
        self._open: tuple | None = None
        self._exit_value = 0.0
        self._closed_qty = 0
        self._slip_cost = 0.0

    def apply(self, ref: str, side: int, qty: int, price: float, ts: int, slip_ticks: float = 0.0) -> None:
        inst = self.inst
        r = parse_ref(ref)
        q = side * qty
        self.realized -= qty * inst.commission
        if self.position == 0:
            self._open = (ts, price, sign(q), self.realized + qty * inst.commission)
            self._exit_value = 0.0
            self._closed_qty = 0
            self._slip_cost = 0.0
        self._slip_cost += slip_ticks * qty
        if self.position == 0 or sign(self.position) == sign(q):
            total = abs(self.position) + qty
            self.avg = (self.avg * abs(self.position) + price * qty) / total
            self.position += q
        else:
            closing = min(abs(self.position), qty)
            self.realized += closing * (price - self.avg) * sign(self.position) * inst.point_value
            self._exit_value += closing * price
            self._closed_qty += closing
            entry_side = sign(self.position)
            self.position += q
            if self.position == 0:
                self.avg = 0.0
                ets, epx, _, before = self._open
                xpx = self._exit_value / self._closed_qty
                gross = (xpx - epx) * entry_side / inst.tick_size
                self.trades.append(Trade(self.strategy, entry_side, self._closed_qty, ets, ts, epx, xpx,
                                         gross, self.realized - before,
                                         gross + self._slip_cost / self._closed_qty))
                self._open = None
            elif sign(self.position) != entry_side:
                self.avg = price
        if r is not None and r.leg in ("stop", "tp") and self.position == 0:
            self.closed_signal = r.signal

    def unrealized(self, last: float) -> float:
        if self.position == 0:
            return 0.0
        return (last - self.avg) * self.position * self.inst.point_value
