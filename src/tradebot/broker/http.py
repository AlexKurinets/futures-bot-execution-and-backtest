"""Broker adapter for the simulated gateway service (``tradebot.apps.simbroker``)."""
from __future__ import annotations

import httpx

from ..bars import Bar
from .base import BrokerDisconnected, BrokerOrder, Execution, OrderRequest, PositionSnapshot, Quote


class HttpBroker:
    def __init__(self, base_url: str, timeout: float = 5.0, client: httpx.Client | None = None):
        self.client = client or httpx.Client(base_url=base_url, timeout=timeout)

    def _req(self, method: str, path: str, **kw):
        try:
            r = self.client.request(method, path, **kw)
        except httpx.TransportError as e:
            raise BrokerDisconnected(str(e)) from e
        if r.status_code == 503:
            raise BrokerDisconnected(r.json().get("detail", "gateway unavailable"))
        r.raise_for_status()
        return r.json()

    # gateway
    def connect(self) -> None:
        self._req("POST", "/gateway/connect")

    def place(self, req: OrderRequest) -> int:
        body = {"ref": req.ref, "symbol": req.symbol, "side": req.side, "qty": req.qty, "limit": req.limit,
                "stop_ticks": req.stop_ticks, "target_ticks": req.target_ticks}
        return int(self._req("POST", "/gateway/orders", json=body)["order_id"])

    def cancel(self, order_id: int) -> None:
        self._req("DELETE", f"/gateway/orders/{order_id}")

    def open_orders(self) -> list[BrokerOrder]:
        return [BrokerOrder(**o) for o in self._req("GET", "/gateway/orders")]

    def executions(self, since_seq: int = 0) -> list[Execution]:
        return [Execution(**e) for e in self._req("GET", "/gateway/executions", params={"since_seq": since_seq})]

    def positions(self) -> PositionSnapshot:
        p = self._req("GET", "/gateway/positions")
        return PositionSnapshot(p["as_of_seq"], p["positions"])

    # market data (separate from the gateway session)
    def bars_after(self, ts: int) -> list[Bar]:
        return [Bar(**b) for b in self._req("GET", "/market/bars", params={"after": ts})]

    def quotes(self) -> dict[str, Quote]:
        return {s: Quote(**q) for s, q in self._req("GET", "/market/quotes").items()}
