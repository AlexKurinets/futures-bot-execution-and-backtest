"""Backtest and live send the same orders; recorded sessions replay into the same orders."""
from collections import Counter

import pytest

from tradebot import synthetic
from tradebot.backtest import run
from tradebot.bars import SESSION_BARS
from tradebot.broker import SimBroker
from tradebot.execution import ExecutionService
from tradebot.live import LiveLoop
from tradebot.sessions import DISCONNECT_SESSIONS, N_SESSIONS, load_sessions, replay
from conftest import ROOT

DAYS = 5
SESSIONS = load_sessions(ROOT / "tests" / "fixtures" / "sessions")


@pytest.fixture(scope="module")
def week():
    start = synthetic.trading_days().index(synthetic.trading_days("2025-06-02", "2025-06-02")[0])
    return {s: synthetic.generate(s).between_rows(start * SESSION_BARS, (start + DAYS) * SESSION_BARS)
            for s in synthetic.SYMBOLS}


def test_backtest_and_live_send_the_same_orders_on_the_same_bars(loose_cfg, week):
    cfg = loose_cfg
    expected = {}
    for name, bot in cfg.bots.items():
        res = run(bot, cfg.inst(bot.contract), week[bot.contract])
        expected[name] = [(o.bar_ts, o.ref, o.side, o.qty, o.leg, o.limit) for o in res.orders]

    sim = SimBroker(cfg.instruments)
    svc = ExecutionService(cfg, sim)
    loop = LiveLoop(cfg, svc, python_bots=list(cfg.bots))      # Pine ports run here too
    cols = {s: list(week[s]) for s in synthetic.SYMBOLS}
    for i in range(DAYS * SESSION_BARS):
        minute = [cols[s][i] for s in synthetic.SYMBOLS]
        sim.step(minute)
        loop.on_minute(minute, sim.quotes())
    live = {n: [] for n in cfg.bots}
    for r in svc.journal["orders"]:
        assert r["status"] == "sent"
        live[r["strategy"]].append((r["bar_ts"], r["ref"], r["side"], r["qty"], r["leg"], r["limit_price"]))
    for name in cfg.bots:
        assert expected[name], f"{name} sent no orders: the comparison would be empty"
        assert live[name] == expected[name], name
    assert all(r["ok"] for r in svc.journal["reconciliations"])


def test_thirty_sessions_twelve_with_disconnects():
    assert len(SESSIONS) == N_SESSIONS == 30
    assert sum(s["has_disconnects"] for s in SESSIONS) == DISCONNECT_SESSIONS == 12
    for s in SESSIONS:
        if s["has_disconnects"]:
            assert s["expected"]["disconnects"] >= 1, s["id"]


@pytest.mark.parametrize("session", SESSIONS, ids=[s["id"] for s in SESSIONS])
def test_recorded_session_replays_into_the_same_orders(cfg, session):
    got = replay(cfg, session)
    assert got["orders"] == session["expected"]["orders"]
    dupes = [ref for ref, n in Counter(got["placed_refs"]).items() if n > 1]
    assert dupes == [], f"sent twice: {dupes}"
    assert got["connected_at_end"]
    # the broker and the bots agree unless someone traded by hand
    if not session["has_manual_trade"]:
        total = Counter()
        for name, pos in got["bot_positions"].items():
            total[cfg.bots[name].contract] += pos
        assert {k: v for k, v in total.items() if v} == got["broker_positions"]
