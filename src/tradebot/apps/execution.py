"""The execution service as a process: a runner thread plus a small control API.

The runner polls the gateway's market data for new minutes, picks up webhook targets
from Postgres, and passes both to the live loop. The API reports status and carries the
kill switch and the resume command.

SIMBROKER_URL   the gateway (default http://simbroker:8000)
POLL_SECONDS    how often the runner polls (default 0.2)
"""
from __future__ import annotations

import logging
import os
import threading
import time
from itertools import groupby

from fastapi import FastAPI, HTTPException

from ..broker.http import HttpBroker
from ..config import Config, frozen_path, load_config
from ..execution import ExecutionService
from ..journal import PgJournal
from ..live import LiveLoop
from ..orders import Target

log = logging.getLogger("tradebot.execution")


class Runner:
    def __init__(self, cfg: Config, broker: HttpBroker, service: ExecutionService, loop: LiveLoop, conn,
                 poll_seconds: float = 0.2):
        self.cfg, self.broker, self.service, self.loop, self.conn = cfg, broker, service, loop, conn
        self.poll = poll_seconds
        self.lock = threading.Lock()
        self.last_ts = 0
        self.last_target_id = 0
        self.minutes = 0
        self.stop = threading.Event()

    def webhook_targets(self) -> list[Target]:
        if self.conn is None:
            return []
        with self.conn.cursor() as cur:
            cur.execute("SELECT id, strategy, contract, qty, signal_ts, stop_ticks, target_ticks FROM targets "
                        "WHERE source = 'webhook' AND id > %s ORDER BY id", (self.last_target_id,))
            rows = cur.fetchall()
        self.conn.commit()
        out = []
        for rid, strategy, contract, qty, signal_ts, stop, tp in rows:
            self.last_target_id = rid
            out.append(Target(strategy, contract, qty, signal_ts, stop, tp, "webhook"))
        return out

    def tick(self) -> int:
        bars = self.broker.bars_after(self.last_ts)
        if not bars:
            return 0
        quotes = self.broker.quotes()
        n = 0
        for ts, group in groupby(sorted(bars, key=lambda b: (b.ts, b.symbol)), key=lambda b: b.ts):
            group = list(group)
            with self.lock:
                self.loop.on_minute(group, quotes, self.webhook_targets())
            self.last_ts = ts
            self.minutes += 1
            n += 1
        return n

    def run(self) -> None:
        while not self.stop.is_set():
            try:
                self.tick()
            except Exception:  # keep the runner alive; the error is in the log
                log.exception("runner tick failed")
            time.sleep(self.poll)


def create_app(runner: Runner, start_thread: bool = True) -> FastAPI:
    app = FastAPI(title="Execution service")
    app.state.runner = runner
    svc = runner.service

    @app.get("/health")
    def health():
        return {"ok": True}

    @app.get("/status")
    def status():
        with runner.lock:
            s = svc.status()
        s["last_bar_ts"] = runner.last_ts
        s["minutes_processed"] = runner.minutes
        return s

    @app.post("/kill")
    def kill(reason: str = "kill switch from the API"):
        with runner.lock:
            svc.kill(reason)
            return svc.status()

    @app.post("/halt/{bot}")
    def halt(bot: str, reason: str = "halted by hand"):
        if bot not in svc.state:
            raise HTTPException(404, f"unknown bot {bot}")
        with runner.lock:
            svc.halt(bot, "manual", reason)
            return {"bot": bot, "halted": True}

    @app.post("/resume/{bot}")
    def resume(bot: str):
        if bot not in svc.state:
            raise HTTPException(404, f"unknown bot {bot}")
        with runner.lock:
            if svc.killed:
                raise HTTPException(409, "the kill switch is on: restart the service to trade again")
            ok, why = svc.resume(bot)
            return {"bot": bot, "resumed": ok, "why": why}

    if start_thread:
        threading.Thread(target=runner.run, daemon=True).start()
    return app


def app_from_env() -> FastAPI:
    from ..db import apply_schema, connect
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    cfg = load_config(frozen=frozen_path())
    conn = connect()
    apply_schema(conn)
    journal_conn = connect()
    broker = HttpBroker(os.environ.get("SIMBROKER_URL", "http://simbroker:8000"))
    service = ExecutionService(cfg, broker, PgJournal(journal_conn))
    loop = LiveLoop(cfg, service)
    runner = Runner(cfg, broker, service, loop, conn, float(os.environ.get("POLL_SECONDS", "0.2")))
    return create_app(runner)
