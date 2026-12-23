"""The execution service against the simulated gateway, one minute at a time."""
import dataclasses
from collections import Counter

import pytest

from tradebot.bars import parse_day
from tradebot.broker import SimBroker
from tradebot.config import Account
from tradebot.execution import ExecutionService
from tradebot.legacy import LegacyBot
from tradebot.orders import Target
from helpers import DAY, bar, ts


class Harness:
    def __init__(self, cfg, sim=None):
        self.cfg = cfg
        self.sim = sim or SimBroker(cfg.instruments)
        self.svc = ExecutionService(cfg, self.sim)
        self.minute = 30                     # past the opening ten minutes, where latency is longer
        self.day = DAY

    def bars(self, prices):
        out = []
        for sym, p in prices.items():
            o, h, lo, c = (p, None, None, None) if isinstance(p, (int, float)) else p
            out.append(bar(sym, self.minute, o, h, lo, c, day=self.day))
        return out

    def step(self, prices=None, targets=(), svc=True):
        bars = self.bars(prices or {"MES": 5000.0})
        self.sim.step(bars)
        if svc:
            self.svc.begin_minute(max(b.end for b in bars), bars[0].ts, self.sim.quotes())
            for t in targets:
                self.svc.submit_target(t)
            self.svc.end_minute()
        self.minute += 1
        return bars

    def sent(self, bot=None):
        return [r for r in self.svc.journal["orders"] if r["status"] == "sent" and (bot is None or r["strategy"] == bot)]


def tgt(qty, minute, bot="index_trend", sym="MES", stop=24, tp=72, day=DAY):
    return Target(bot, sym, qty, ts(minute, day), stop, tp)


def test_target_becomes_a_tagged_bracket_resting_at_the_broker(cfg):
    h = Harness(cfg)
    h.step()
    h.step(targets=[tgt(2, 1)])
    (row,) = h.sent()
    assert row["ref"] == "index_trend|20250304T1431Z|entry" and row["qty"] == 2 and row["limit_price"] == 5005.0
    h.step({"MES": 5001.0})
    assert h.svc.state["index_trend"].tracker.position == 2
    kinds = {o.ref.split("|")[2]: (o.kind, o.active, o.price) for o in h.sim.open_orders()}
    fill = h.sim.executions()[0].price
    mes = cfg.inst("MES")
    assert 5001.0 < fill < 5001.75                           # the offer plus latency, walked from the book
    assert kinds == {"stop": ("stp", True, mes.round_price(fill - 24 * 0.25)),
                     "tp": ("lmt", True, mes.round_price(fill + 72 * 0.25))}


def test_nightly_restart_legacy_bot_doubles_the_position(cfg):
    """The bug from the audit, reproduced. This test documents the failure; it must keep failing to hold 1."""
    sim = SimBroker(cfg.instruments)
    sim.connect()
    sim.step([bar("MES", 0, 5000.0)])
    bot = LegacyBot(sim, cfg.inst("MES"), size=1)
    bot.on_signal(1, 5000.0)
    sim.step([bar("MES", 1, 5000.0)])
    assert sim.true_positions() == {"MES": 1}
    sim.restart(down_steps=1)
    sim.step([bar("MES", 2, 5000.0)])
    bot.on_reconnect()                       # resends its last order "in case it was lost"
    sim.step([bar("MES", 3, 5000.0)])
    assert sim.true_positions() == {"MES": 2}
    assert bot.position == 1                 # and it doesn't know


def test_nightly_restart_service_reads_back_and_sends_nothing_twice(cfg):
    h = Harness(cfg)
    h.step()
    t = tgt(1, 1)
    h.step(targets=[t])
    h.step()
    h.sim.restart(down_steps=2)
    h.step(targets=[t])                      # gateway down: nothing can go out
    h.step(targets=[t])
    h.step(targets=[t])                      # back: reads executions and open orders first
    h.step(targets=[t])
    assert h.sim.true_positions() == {"MES": 1}
    assert Counter(r.ref for r in h.sim.placed)["index_trend|20250304T1431Z|entry"] == 1
    events = [r["event"] for r in h.svc.journal["connection"]]
    assert events == ["connected", "disconnected", "connected"]


def test_lost_acknowledgement_is_found_on_reconnect_not_resent(cfg):
    h = Harness(cfg)
    h.step()
    h.sim.drop_next_ack()
    h.step(targets=[tgt(2, 1)])              # the order reaches the exchange; the reply is lost
    assert not h.svc.connected
    h.step()                                 # it filled meanwhile; reconnect finds it
    h.step()
    assert h.sim.true_positions() == {"MES": 2}
    assert [r.ref for r in h.sim.placed] == ["index_trend|20250304T1431Z|entry"]


def test_lost_acknowledgement_legacy_bot_resends(cfg):
    sim = SimBroker(cfg.instruments)
    sim.connect()
    sim.step([bar("MES", 0, 5000.0)])
    bot = LegacyBot(sim, cfg.inst("MES"), size=2)
    sim.drop_next_ack()
    bot.on_signal(1, 5000.0)
    bot.on_reconnect()
    sim.step([bar("MES", 1, 5000.0)])
    assert sim.true_positions() == {"MES": 4}


def test_disconnect_longer_than_30_seconds_alerts_once(cfg):
    h = Harness(cfg)
    h.step()
    h.sim.restart(down_steps=4)
    for _ in range(5):
        h.step()
    alerts = [n for n in h.svc.journal["notifications"] if "disconnected for more than 30 s" in n["message"]]
    assert len(alerts) == 1 and h.svc.connected


def test_daily_loss_limit_flattens_and_halts_until_the_next_session(cfg):
    h = Harness(cfg)
    h.step()
    h.step(targets=[tgt(2, 1, stop=None, tp=None)])
    h.step({"MES": 5000.0})                                  # long 2 at 5000.25
    h.step({"MES": (5000.0, 5000.0, 4970.0, 4970.0)})       # 30.25 points: -302.50 plus commission
    st = h.svc.state["index_trend"]
    assert st.halt == "session" and "daily loss limit" in st.halt_reason
    assert [r["leg"] for r in h.sent("index_trend")] == ["entry", "flatten"]
    h.step({"MES": 4970.0})
    assert st.tracker.position == 0
    h.day = parse_day("2025-03-05")
    h.minute = 0
    h.step({"MES": 4970.0})
    assert st.halt is None


def test_account_loss_limit_flattens_and_halts_every_bot(cfg):
    # an account limit of 500 with three bots each still inside its own limit
    tight = dataclasses.replace(cfg, account=Account(cfg.account.max_contracts, 500.0))
    h = Harness(tight)
    prices = {"MES": 5000.0, "MNQ": 20000.0}
    h.step(prices)
    h.step(prices, targets=[tgt(2, 1, stop=None, tp=None), tgt(2, 1, "index_opening_range", stop=None, tp=None),
                            tgt(4, 1, "pine_trend", "MNQ", stop=None, tp=None)])
    h.step(prices)
    h.step({"MES": (5000.0, 5000.0, 4972.0, 4972.0), "MNQ": (20000.0, 20000.0, 19970.0, 19970.0)})
    daily = {n: h.svc.daily_pnl(n) for n in ("index_trend", "index_opening_range", "pine_trend")}
    assert all(-tight.bots[n].daily_loss_limit < v < 0 for n, v in daily.items())
    assert sum(daily.values()) < -500
    assert all(st.halt == "session" and st.halt_reason.startswith("account daily loss limit")
               for st in h.svc.state.values())
    assert sorted(r["strategy"] for r in h.sent() if r["leg"] == "flatten") == [
        "index_opening_range", "index_trend", "pine_trend"]


def test_kill_switch_cancels_flattens_and_halts(cfg):
    h = Harness(cfg)
    h.step()
    h.step(targets=[tgt(2, 1)])
    h.step()
    assert len(h.sim.open_orders()) == 2                    # stop and target resting
    h.svc.kill("test")
    assert [o.ref.split("|")[2] for o in h.sim.open_orders()] == ["kill"]
    h.step(targets=[tgt(-2, 4)])
    assert h.sim.true_positions() == {}
    assert all(st.halt == "kill" for st in h.svc.state.values())
    assert h.svc.resume("index_trend") == (False, "the kill switch is on")
    assert [r["leg"] for r in h.sent()] == ["entry", "kill"]


def test_stale_data_holds_orders_until_the_feed_is_back(cfg):
    h = Harness(cfg)
    h.step()
    h.sim.stall(2)
    h.step(targets=[tgt(2, 1)])
    h.step()
    assert h.sent() == []
    assert any(r["status"] == "held" and "old" in r["reason"] for r in h.svc.journal["orders"])
    assert sum("stale data on MES" in n["message"] for n in h.svc.journal["notifications"]) == 1
    h.step()
    assert len(h.sent()) == 1


def test_targets_inside_one_minute_share_a_reference_and_send_once(cfg):
    h = Harness(cfg)
    h.step()
    for i in range(6):
        h.svc.submit_target(Target("index_trend", "MES", 1 if i % 2 == 0 else -1, ts(1) + i, None, None))
        h.svc.act("index_trend")
    assert len(h.sent("index_trend")) == 1


def test_burst_of_alerts_trips_the_order_rate_limit(cfg):
    h = Harness(cfg)
    h.step()
    svc = h.svc
    # a burst of six alerts for different bars, all arriving inside one minute (a replayed alert queue)
    for i in range(6):
        svc.submit_target(Target("index_trend", "MES", 1 if i % 2 == 0 else -1, ts(1 + i), None, None))
        svc.act("index_trend")
    assert len(h.sent("index_trend")) == 5
    assert svc.state["index_trend"].halt == "manual"
    assert any(e["check_name"] == "order_rate" for e in svc.journal["risk_events"])


def test_position_lag_is_not_a_mismatch_though_a_naive_check_would_say_so(cfg):
    h = Harness(cfg)
    h.step()
    naive = 0
    for k, side in enumerate([2, 2, -2, -2, 0, 0, 2, 2, 0, 0], start=1):
        h.step(targets=[tgt(side, k, stop=None, tp=None)])
        broker = h.sim.positions().positions.get("MES", 0)
        mine = h.svc.state["index_trend"].tracker.position
        naive += broker != mine
    assert naive > 0
    assert all(r["ok"] for r in h.svc.journal["reconciliations"])
    assert h.svc.state["index_trend"].halt is None


def test_manual_trade_halts_the_bots_on_that_contract_only(cfg):
    h = Harness(cfg)
    prices = {"MES": 5000.0, "MGC": 2000.0}
    h.step(prices)
    h.sim.manual_trade("MES", 1)                             # a trade placed by hand on a phone
    h.step(prices)
    halted = sorted(n for n, st in h.svc.state.items() if st.halt)
    assert halted == ["index_opening_range", "index_trend", "pine_reversal"]
    assert any("position mismatch on MES" in n["message"] for n in h.svc.journal["notifications"])
    assert h.svc.resume("index_trend") == (False, "position on MES still disagrees with the broker")
    h.sim.manual_trade("MES", -1)                            # flattened by hand
    h.step(prices)
    h.step(prices)
    assert h.svc.journal["reconciliations"][-1]["ok"]
    assert all(h.svc.resume(n)[0] for n in halted)


def test_the_broker_holds_the_stop_after_the_service_dies(cfg):
    h = Harness(cfg)
    h.step()
    h.step(targets=[tgt(2, 1)])
    h.step()
    del h.svc                                                # the process is gone
    h.svc = None
    h.step({"MES": (4999.0, 4999.0, 4990.0, 4991.0)}, svc=False)
    assert h.sim.true_positions() == {}


def test_a_restarted_service_rebuilds_its_state_from_the_broker(cfg):
    h = Harness(cfg)
    h.step()
    t = tgt(2, 1)
    h.step(targets=[t])
    h.step()
    fresh = ExecutionService(cfg, h.sim)                     # new process, empty memory
    h.svc = fresh
    h.step(targets=[t])
    st = fresh.state["index_trend"]
    assert st.tracker.position == 2 and len(st.active_children()) == 2
    assert fresh.journal["orders"] == []


@pytest.mark.parametrize("bot,sym", [("index_trend", "MES"), ("gold_breakout", "MGC")])
def test_exit_cancels_the_bracket_before_sending(cfg, bot, sym):
    h = Harness(cfg)
    p = {sym: 5000.0 if sym == "MES" else 2000.0}
    h.step(p)
    h.step(p, targets=[tgt(1, 1, bot, sym)])
    h.step(p)
    h.step(p, targets=[tgt(0, 3, bot, sym)])
    assert [o.ref.split("|")[2] for o in h.sim.open_orders()] == ["exit"]
    h.step(p)
    assert h.sim.true_positions() == {} and h.sim.open_orders() == []


def test_stop_that_fills_during_a_restart_is_read_back_and_not_reentered(cfg):
    h = Harness(cfg)
    h.step()
    t = tgt(2, 1, stop=8, tp=400)
    h.step(targets=[t])
    h.step()                                                 # long 2, stop 8 ticks below
    h.sim.restart(down_steps=2)
    h.step({"MES": (4999.0, 4999.0, 4990.0, 4991.0)}, targets=[t])   # the stop fills while we're away
    h.step({"MES": 4991.0}, targets=[t])
    h.step({"MES": 4991.0}, targets=[t])                     # reconnected: reads the stop fill back
    st = h.svc.state["index_trend"]
    assert st.tracker.position == 0 and st.tracker.closed_signal == t.signal_id
    assert [r["leg"] for r in h.sent()] == ["entry"]        # no re-entry on the same signal
