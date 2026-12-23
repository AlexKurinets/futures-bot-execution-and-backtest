"""Target positions to orders, and positions from fills."""
import pytest

from tradebot.orders import PositionTracker, Target, collar_price, plan_orders
from helpers import ts


def tgt(qty, minute=10, stop=24, tp=72):
    return Target("index_trend", "MES", qty, ts(minute), stop, tp)


def test_flat_to_long_is_one_bracketed_entry(cfg):
    plan = plan_orders(tgt(2), 0, None, {}, [], 5000.0, cfg.inst("MES"))
    (leg,) = plan.legs
    assert (leg.leg, leg.side, leg.qty, leg.stop_ticks, leg.target_ticks) == ("entry", 1, 2, 24, 72)
    assert leg.limit == 5005.0 == collar_price(1, 5000.0, cfg.inst("MES"))
    assert leg.ref == "index_trend|20250304T1440Z|entry"


def test_same_target_twice_plans_nothing_new(cfg):
    first = plan_orders(tgt(2), 0, None, {}, [], 5000.0, cfg.inst("MES"))
    working = {first.legs[0].ref: 41}
    again = plan_orders(tgt(2), 0, None, working, [], 5001.0, cfg.inst("MES"))
    assert again.legs == [] and again.cancel == []


def test_filled_target_plans_nothing(cfg):
    assert plan_orders(tgt(2), 2, None, {}, [7, 8], 5001.0, cfg.inst("MES")).legs == []


def test_reversal_exits_then_enters(cfg):
    plan = plan_orders(tgt(-2, minute=30), 2, None, {}, [7, 8], 5000.0, cfg.inst("MES"))
    assert [(leg.leg, leg.side, leg.qty) for leg in plan.legs] == [("exit", -1, 2), ("entry", -1, 2)]
    assert sorted(plan.cancel) == [7, 8]                     # the old stop and target go first
    assert plan.legs[0].limit == 4995.0


def test_going_flat_sends_only_the_exit(cfg):
    plan = plan_orders(tgt(0, minute=30), -2, None, {}, [7, 8], 5000.0, cfg.inst("MES"))
    assert [(leg.leg, leg.side, leg.qty) for leg in plan.legs] == [("exit", 1, 2)]
    assert sorted(plan.cancel) == [7, 8]


def test_no_reentry_after_a_stop_until_a_new_signal(cfg):
    t = tgt(2, minute=10)
    assert plan_orders(t, 0, t.signal_id, {}, [], 5000.0, cfg.inst("MES")).legs == []
    fresh = tgt(2, minute=50)
    assert [leg.leg for leg in plan_orders(fresh, 0, t.signal_id, {}, [], 5000.0, cfg.inst("MES")).legs] == ["entry"]


def test_unwanted_working_entry_is_cancelled(cfg):
    old = plan_orders(tgt(2, minute=10), 0, None, {}, [], 5000.0, cfg.inst("MES")).legs[0]
    plan = plan_orders(tgt(0, minute=11), 0, None, {old.ref: 99}, [], 5000.0, cfg.inst("MES"))
    assert plan.cancel == [99] and plan.legs == []


def test_tracker_pnl_with_commission(cfg):
    trk = PositionTracker("index_trend", cfg.inst("MES"))
    trk.apply("index_trend|20250304T1440Z|entry", 1, 2, 5000.25, ts(11), slip_ticks=1)
    assert trk.unrealized(5001.25) == pytest.approx(2 * 1.0 * 5.0)
    trk.apply("index_trend|20250304T1510Z|exit", -1, 2, 5002.0, ts(41), slip_ticks=1)
    (t,) = trk.trades
    assert trk.position == 0
    assert t.net_usd == pytest.approx(2 * 1.75 * 5.0 - 4 * 0.62)    # 1.75 points, $5 a point, 4 commissions
    assert t.gross_ticks == pytest.approx(7.0) and t.edge_ticks == pytest.approx(9.0)


def test_stop_fill_marks_the_signal_closed(cfg):
    trk = PositionTracker("index_trend", cfg.inst("MES"))
    trk.apply("index_trend|20250304T1440Z|entry", -1, 1, 5000.0, ts(11))
    trk.apply("index_trend|20250304T1440Z|stop", 1, 1, 5006.25, ts(15))
    assert trk.closed_signal == "20250304T1440Z"
    assert trk.trades[0].net_usd == pytest.approx(-6.25 * 5.0 - 2 * 0.62)


def test_strategy_exit_does_not_mark_the_signal_closed(cfg):
    trk = PositionTracker("index_trend", cfg.inst("MES"))
    trk.apply("index_trend|20250304T1440Z|entry", 1, 1, 5000.0, ts(11))
    trk.apply("index_trend|20250304T1500Z|exit", -1, 1, 5001.0, ts(31))
    assert trk.closed_signal is None
