"""The pattern the audit found, kept so a test can show the failure it caused.

One of the original bots sent its own orders, kept its position and its last order only
in memory, and after every reconnect resent the last order "in case it was lost". After
the nightly IB Gateway restart that order had usually gone through already, so the
resend doubled the position. Nothing in the service uses this class.
"""
from __future__ import annotations

from .broker.base import Broker, BrokerDisconnected, OrderRequest
from .config import Instrument
from .orders import collar_price, sign


class LegacyBot:
    def __init__(self, broker: Broker, inst: Instrument, size: int):
        self.broker = broker
        self.inst = inst
        self.size = size
        self.position = 0
        self.last_order: OrderRequest | None = None

    def on_signal(self, side: int, last: float) -> None:
        want = side * self.size
        diff = want - self.position
        if diff == 0:
            return
        req = OrderRequest("", self.inst.symbol, sign(diff), abs(diff), collar_price(sign(diff), last, self.inst))
        self.last_order = req
        try:
            self.broker.place(req)
        except BrokerDisconnected:
            pass  # assumed sent; the reconnect handler resends it anyway
        self.position = want

    def on_reconnect(self) -> None:
        self.broker.connect()
        if self.last_order is not None:
            self.broker.place(self.last_order)
