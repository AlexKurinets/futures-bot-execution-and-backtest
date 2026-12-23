"""The simulated gateway as a service.

It replays one synthetic session for all four contracts and exposes the broker API the
execution service uses (``/gateway/*``), the market data feed (``/market/*``) and the
controls the smoke test uses to break things on purpose (``/admin/*``).

SIM_DAY        the session to replay (default 2025-03-04)
SIM_AUTO_SECONDS  seconds per simulated minute; 0 steps only on POST /admin/step
"""
from __future__ import annotations

import os
import threading
import time
from dataclasses import asdict

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

from .. import synthetic
from ..bars import SESSION_BARS, Bar, parse_day
from ..broker.base import BrokerDisconnected, OrderRequest
from ..broker.sim import SimBroker
from ..config import DATA_DIR, Config, load_config


class OrderBody(BaseModel):
    ref: str
    symbol: str
    side: int
    qty: int
    limit: float
    stop_ticks: int | None = None
    target_ticks: int | None = None


class ManualTrade(BaseModel):
    symbol: str
    qty: int


def session_bars(cfg: Config, day: str, data_dir=DATA_DIR / "bars") -> list[list[Bar]]:
    start = parse_day(day)
    cols = {s: list(synthetic.load(s, data_dir).between(start, start + 86400)) for s in synthetic.SYMBOLS}
    n = min(len(v) for v in cols.values())
    if n == 0:
        raise ValueError(f"no bars for {day}: it is not a trading day in the synthetic calendar")
    return [[cols[s][i] for s in synthetic.SYMBOLS] for i in range(n)]


class SimState:
    def __init__(self, cfg: Config, minutes: list[list[Bar]]):
        self.sim = SimBroker(cfg.instruments, cfg.depth)
        self.minutes = minutes
        self.emitted: list[Bar] = []
        self.lock = threading.Lock()

    def step(self, n: int = 1) -> int:
        done = 0
        with self.lock:
            for _ in range(n):
                i = self.sim.step_no
                if i >= len(self.minutes):
                    break
                self.sim.step(self.minutes[i])
                self.emitted.extend(self.minutes[i])
                done += 1
        return done


def create_app(cfg: Config, minutes: list[list[Bar]], auto_seconds: float = 0.0) -> FastAPI:
    st = SimState(cfg, minutes)
    app = FastAPI(title="Simulated gateway")
    app.state.sim = st

    def gw(fn, *a):
        with st.lock:
            try:
                return fn(*a)
            except BrokerDisconnected as e:
                raise HTTPException(status_code=503, detail=str(e))

    @app.get("/health")
    def health():
        return {"ok": True}

    @app.get("/clock")
    def clock():
        return {"step": st.sim.step_no, "now": st.sim.now, "minutes": len(st.minutes),
                "left": len(st.minutes) - st.sim.step_no, "gateway_up": st.sim.down_steps == 0}

    @app.get("/market/bars")
    def bars(after: int = 0):
        with st.lock:
            return [asdict(b) for b in st.emitted if b.ts > after]

    @app.get("/market/quotes")
    def quotes():
        with st.lock:
            return {s: asdict(q) for s, q in st.sim.quotes().items()}

    @app.post("/gateway/connect")
    def connect():
        gw(st.sim.connect)
        return {"connected": True}

    @app.post("/gateway/orders")
    def place(body: OrderBody):
        oid = gw(st.sim.place, OrderRequest(**body.model_dump()))
        return {"order_id": oid}

    @app.delete("/gateway/orders/{order_id}")
    def cancel(order_id: int):
        gw(st.sim.cancel, order_id)
        return {"cancelled": order_id}

    @app.get("/gateway/orders")
    def open_orders():
        return [asdict(o) for o in gw(st.sim.open_orders)]

    @app.get("/gateway/executions")
    def executions(since_seq: int = 0):
        return [asdict(e) for e in gw(st.sim.executions, since_seq)]

    @app.get("/gateway/positions")
    def positions():
        p = gw(st.sim.positions)
        return {"as_of_seq": p.as_of_seq, "positions": p.positions}

    @app.post("/admin/step")
    def step(n: int = 1):
        return {"stepped": st.step(n), "step": st.sim.step_no}

    @app.post("/admin/restart")
    def restart(down_steps: int = 1):
        with st.lock:
            st.sim.restart(down_steps)
        return {"down_steps": down_steps}

    @app.post("/admin/drop-next-ack")
    def drop_ack():
        with st.lock:
            st.sim.drop_next_ack()
        return {"armed": True}

    @app.post("/admin/manual-trade")
    def manual(body: ManualTrade):
        with st.lock:
            e = st.sim.manual_trade(body.symbol, body.qty)
        return asdict(e)

    @app.post("/admin/stall")
    def stall(steps: int = 1):
        with st.lock:
            st.sim.stall(steps)
        return {"stall_steps": steps}

    @app.get("/admin/placed")
    def placed():
        with st.lock:
            return [asdict(r) for r in st.sim.placed]

    @app.get("/admin/positions")
    def true_positions():
        with st.lock:
            return st.sim.true_positions()

    if auto_seconds > 0:
        def run():
            while st.sim.step_no < len(st.minutes):
                time.sleep(auto_seconds)
                st.step(1)
        threading.Thread(target=run, daemon=True).start()

    return app


def app_from_env() -> FastAPI:
    cfg = load_config()
    day = os.environ.get("SIM_DAY", "2025-03-04")
    minutes = session_bars(cfg, day)[: int(os.environ.get("SIM_MINUTES", SESSION_BARS))]
    return create_app(cfg, minutes, float(os.environ.get("SIM_AUTO_SECONDS", "0")))
