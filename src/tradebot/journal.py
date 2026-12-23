"""The event log: every target, order, fill, risk event, halt, reconciliation and alert.

``MemoryJournal`` keeps rows in lists (tests, the backtest harness). ``PgJournal`` writes
them to Postgres (the running service). Production sent ``notifications`` rows to the
partners on Telegram; here they stay in the table and the log.
"""
from __future__ import annotations

import json
import logging
from collections import defaultdict

log = logging.getLogger("tradebot")

TABLES = {
    "targets": ("strategy", "contract", "qty", "signal_ts", "stop_ticks", "target_ticks", "source"),
    "orders": ("ref", "strategy", "contract", "side", "qty", "leg", "limit_price", "status", "reason",
               "broker_order_id", "bar_ts"),
    "executions": ("seq", "order_id", "ref", "strategy", "contract", "side", "qty", "price", "commission", "ts"),
    "risk_events": ("strategy", "check_name", "action", "detail", "ts"),
    "halts": ("strategy", "scope", "reason", "ts"),
    "reconciliations": ("ts", "contract", "broker_qty", "ledger_qty", "in_flight", "ok"),
    "notifications": ("ts", "level", "message"),
    "connection": ("ts", "event", "detail"),
}


class MemoryJournal:
    def __init__(self):
        self.rows: dict[str, list[dict]] = defaultdict(list)

    def record(self, table: str, row: dict) -> None:
        if table not in TABLES:
            raise ValueError(f"unknown journal table {table}")
        self.rows[table].append(dict(row))

    def __getitem__(self, table: str) -> list[dict]:
        return self.rows[table]


class PgJournal:
    def __init__(self, conn):
        self.conn = conn

    def record(self, table: str, row: dict) -> None:
        cols = TABLES[table]
        vals = [json.dumps(row[c]) if isinstance(row.get(c), (dict, list)) else row.get(c) for c in cols]
        conflict = " ON CONFLICT DO NOTHING" if table == "executions" else ""
        with self.conn.cursor() as cur:
            cur.execute(f"INSERT INTO {table} ({', '.join(cols)}) VALUES ({', '.join(['%s'] * len(cols))}){conflict}",
                        vals)
        self.conn.commit()


class Notifier:
    def __init__(self, journal):
        self.journal = journal

    def send(self, ts: int, level: str, message: str) -> None:
        self.journal.record("notifications", {"ts": ts, "level": level, "message": message})
        (log.warning if level != "info" else log.info)("%s %s", level.upper(), message)
