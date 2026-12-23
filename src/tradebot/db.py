"""Postgres connection and schema."""
from __future__ import annotations

import os
import time
from importlib import resources

import psycopg

TABLES = ("targets", "webhook_alerts", "orders", "executions", "risk_events", "halts", "reconciliations",
          "notifications", "connection")


def database_url() -> str:
    return os.environ.get("DATABASE_URL", "postgresql://tradebot:tradebot@localhost:5432/tradebot")


def connect(url: str | None = None, retries: int = 30) -> psycopg.Connection:
    last = None
    for _ in range(retries):
        try:
            return psycopg.connect(url or database_url())
        except psycopg.OperationalError as e:
            last = e
            time.sleep(1)
    raise last


def apply_schema(conn: psycopg.Connection) -> None:
    sql = resources.files("tradebot").joinpath("schema.sql").read_text()
    with conn.cursor() as cur:
        cur.execute(sql)
    conn.commit()


def truncate_all(conn: psycopg.Connection) -> None:
    with conn.cursor() as cur:
        cur.execute(f"TRUNCATE {', '.join(TABLES)} RESTART IDENTITY")
    conn.commit()
