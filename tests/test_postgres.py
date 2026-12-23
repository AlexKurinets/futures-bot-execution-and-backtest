"""The Postgres journal and the webhook store. Skipped unless TEST_DATABASE_URL is set (CI sets it)."""
import psycopg
import pytest

from tradebot.apps.execution import Runner
from tradebot.apps.webhook import PgAlertStore
from tradebot.db import apply_schema, truncate_all
from tradebot.journal import PgJournal
from tradebot.orders import Target

pytestmark = pytest.mark.pg


@pytest.fixture
def conn(pg_url):
    c = psycopg.connect(pg_url)
    apply_schema(c)
    truncate_all(c)
    yield c
    c.close()


def test_schema_is_idempotent(conn):
    apply_schema(conn)
    apply_schema(conn)


def test_journal_rows_land_in_their_tables(conn):
    j = PgJournal(conn)
    j.record("orders", {"ref": "index_trend|20250304T1431Z|entry", "strategy": "index_trend", "contract": "MES",
                        "side": 1, "qty": 2, "leg": "entry", "limit_price": 5005.0, "status": "sent", "reason": "",
                        "broker_order_id": 7, "bar_ts": 1741098660})
    exe = {"seq": 1, "order_id": 7, "ref": "index_trend|20250304T1431Z|entry", "strategy": "index_trend",
           "contract": "MES", "side": 1, "qty": 2, "price": 5000.25, "commission": 1.24, "ts": 1741098720}
    j.record("executions", exe)
    j.record("executions", exe)                     # replayed after a reconnect: kept once
    j.record("reconciliations", {"ts": 1, "contract": "MES", "broker_qty": 2, "ledger_qty": 2, "in_flight": 0,
                                 "ok": True})
    with conn.cursor() as cur:
        cur.execute("SELECT count(*) FROM orders")
        assert cur.fetchone()[0] == 1
        cur.execute("SELECT count(*), sum(qty) FROM executions")
        assert cur.fetchone() == (1, 2)


def test_webhook_store_dedupes_on_alert_id_and_runner_reads_targets(cfg, conn):
    store = PgAlertStore(conn)
    assert store.add_alert("a-1", "pine_trend", {"target": 1}) is True
    assert store.add_alert("a-1", "pine_trend", {"target": 1}) is False
    store.add_target(Target("pine_trend", "MNQ", 4, 1741098660, 60, 160, "webhook"))
    store.add_target(Target("pine_reversal", "MES", -1, 1741098720, 24, 24, "webhook"))
    runner = Runner(cfg, broker=None, service=None, loop=None, conn=conn)
    got = runner.webhook_targets()
    assert [(t.strategy, t.qty, t.source) for t in got] == [("pine_trend", 4, "webhook"), ("pine_reversal", -1, "webhook")]
    assert runner.webhook_targets() == []           # each target is picked up once
