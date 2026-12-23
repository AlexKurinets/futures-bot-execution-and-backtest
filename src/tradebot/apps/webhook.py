"""TradingView webhook gateway.

TradingView posts each alert's message to this endpoint. The Pine strategies in pine/
build that message as JSON. An alert becomes a target position on the same path as the
Python bots only if all of these hold:

* ``secret`` matches TV_WEBHOOK_SECRET (compared in constant time);
* ``strategy`` is a webhook bot in config/bots.yaml and ``symbol`` is its contract;
* ``bar_close`` is true: the alert fired on a confirmed bar, not intrabar;
* ``alert_id`` hasn't been seen before. TradingView retries and duplicate alerts are
  answered 200 with status "duplicate" and change nothing.
"""
from __future__ import annotations

import hmac
import json
import logging
import os
import threading

from fastapi import FastAPI, HTTPException, Request

from ..config import Config, load_config, frozen_path
from ..orders import Target

log = logging.getLogger("tradebot.webhook")


class MemoryAlertStore:
    def __init__(self):
        self.alerts: dict[str, dict] = {}
        self.targets: list[Target] = []
        self._lock = threading.Lock()

    def add_alert(self, alert_id: str, strategy: str, payload: dict) -> bool:
        with self._lock:
            if alert_id in self.alerts:
                return False
            self.alerts[alert_id] = payload
            return True

    def add_target(self, t: Target) -> None:
        self.targets.append(t)


class PgAlertStore:
    def __init__(self, conn):
        self.conn = conn
        self._lock = threading.Lock()

    def add_alert(self, alert_id: str, strategy: str, payload: dict) -> bool:
        with self._lock, self.conn.cursor() as cur:
            cur.execute("INSERT INTO webhook_alerts (alert_id, strategy, status, payload) VALUES (%s, %s, 'accepted', %s) "
                        "ON CONFLICT (alert_id) DO NOTHING RETURNING alert_id",
                        (alert_id, strategy, json.dumps(payload)))
            row = cur.fetchone()
            self.conn.commit()
            return row is not None

    def add_target(self, t: Target) -> None:
        with self._lock, self.conn.cursor() as cur:
            cur.execute("INSERT INTO targets (strategy, contract, qty, signal_ts, stop_ticks, target_ticks, source) "
                        "VALUES (%s, %s, %s, %s, %s, %s, 'webhook')",
                        (t.strategy, t.symbol, t.qty, t.signal_ts, t.stop_ticks, t.target_ticks))
            self.conn.commit()


def create_app(cfg: Config, store, secret: str) -> FastAPI:
    if not secret:
        raise ValueError("TV_WEBHOOK_SECRET is empty: refusing to start an open webhook")
    app = FastAPI(title="TradingView webhook gateway")
    webhook_bots = {n: b for n, b in cfg.bots.items() if b.source == "webhook"}

    def refuse(status: int, why: str):
        log.warning("alert refused: %s", why)
        raise HTTPException(status_code=status, detail=why)

    @app.get("/health")
    def health():
        return {"ok": True, "bots": sorted(webhook_bots)}

    @app.post("/tradingview/alert")
    async def alert(request: Request):
        raw = await request.body()
        try:
            body = json.loads(raw)
        except ValueError:
            refuse(422, "body is not JSON")
        if not isinstance(body, dict):
            refuse(422, "body is not a JSON object")
        if not hmac.compare_digest(str(body.get("secret", "")).encode(), secret.encode()):
            refuse(401, "bad secret")
        alert_id = body.get("alert_id")
        if not isinstance(alert_id, str) or not alert_id:
            refuse(422, "alert_id missing")
        bot = webhook_bots.get(body.get("strategy"))
        if bot is None:
            refuse(422, f"unknown webhook strategy {body.get('strategy')!r}")
        if body.get("symbol") != bot.contract:
            refuse(422, f"{bot.name} trades {bot.contract}, not {body.get('symbol')!r}")
        if body.get("bar_close") is not True:
            refuse(422, "intrabar alert refused: only bar-close alerts are traded")
        side = body.get("target")
        if side not in (-1, 0, 1) or isinstance(side, bool):
            refuse(422, "target must be -1, 0 or 1")
        bar_time = body.get("bar_time")
        if not isinstance(bar_time, int) or isinstance(bar_time, bool) or bar_time % 60000:
            refuse(422, "bar_time must be the bar's open time in epoch milliseconds")
        payload = {k: v for k, v in body.items() if k != "secret"}
        if not store.add_alert(alert_id, bot.name, payload):
            return {"status": "duplicate", "alert_id": alert_id}
        t = Target(bot.name, bot.contract, side * bot.size, bar_time // 1000, bot.stop_ticks, bot.target_ticks,
                   "webhook")
        store.add_target(t)
        return {"status": "accepted", "alert_id": alert_id, "strategy": bot.name, "qty": t.qty,
                "signal": t.signal_id}

    return app


def app_from_env() -> FastAPI:
    from ..db import apply_schema, connect
    cfg = load_config(frozen=frozen_path())
    conn = connect()
    apply_schema(conn)
    return create_app(cfg, PgAlertStore(conn), os.environ.get("TV_WEBHOOK_SECRET", ""))
