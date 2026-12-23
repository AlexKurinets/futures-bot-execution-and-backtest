"""The broker adapter interface.

Production implemented this against Interactive Brokers with ib_async over IB Gateway:
``place`` is placeOrder with the reference in orderRef (a bracket is a parent plus two
children with the parent's id), ``open_orders`` is reqAllOpenOrders, ``executions`` is
reqExecutions, ``positions`` is reqPositions. Here the same calls go to a simulated
gateway, in process (``SimBroker``) or over HTTP (``HttpBroker``).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol


class BrokerDisconnected(ConnectionError):
    """The gateway is unreachable. Whether the last request reached it is unknown."""


@dataclass(frozen=True)
class OrderRequest:
    ref: str
    symbol: str
    side: int
    qty: int
    limit: float
    stop_ticks: int | None = None
    target_ticks: int | None = None


@dataclass(frozen=True)
class BrokerOrder:
    order_id: int
    ref: str
    symbol: str
    side: int
    qty: int
    kind: str
    price: float | None
    parent_id: int | None
    active: bool


@dataclass(frozen=True)
class Execution:
    seq: int
    order_id: int
    ref: str
    symbol: str
    side: int
    qty: int
    price: float
    commission: float
    ts: int
    slip_ticks: float = 0.0


@dataclass(frozen=True)
class PositionSnapshot:
    as_of_seq: int                       # executions up to this sequence number are included
    positions: dict[str, int] = field(default_factory=dict)


@dataclass(frozen=True)
class Quote:
    price: float
    ts: int                              # time of the last trade


class Broker(Protocol):
    def connect(self) -> None: ...
    def place(self, req: OrderRequest) -> int: ...
    def cancel(self, order_id: int) -> None: ...
    def open_orders(self) -> list[BrokerOrder]: ...
    def executions(self, since_seq: int = 0) -> list[Execution]: ...
    def positions(self) -> PositionSnapshot: ...
