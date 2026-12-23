"""Every risk check at its boundary."""
import pytest

from tradebot.broker.base import Quote
from tradebot.orders import Leg
from tradebot.risk import RiskContext, RiskEngine

NOW = 1_741_100_000


def leg(kind="entry", side=1, qty=1, limit=5005.0, bot="index_trend"):
    return Leg(f"{bot}|20250304T1440Z|{kind}", bot, "MES", side, qty, kind, limit)


def ctx(**kw):
    base = dict(now=NOW, quote=Quote(5000.0, NOW), position=0, working=0, gross_others=0)
    base.update(kw)
    return RiskContext(**base)


@pytest.fixture
def risk(cfg):
    return RiskEngine(cfg)


def test_clean_order_passes(risk):
    assert risk.pre_trade(leg(), ctx()).ok


@pytest.mark.parametrize("age,action", [(0, "ok"), (5, "ok"), (6, "hold")])
def test_data_age_boundary(risk, age, action):
    assert risk.pre_trade(leg(), ctx(quote=Quote(5000.0, NOW - age))).action == action


def test_no_quote_holds(risk):
    assert risk.pre_trade(leg(), ctx(quote=None)).action == "hold"


@pytest.mark.parametrize("ticks,action", [(20, "ok"), (21, "reject")])
def test_price_collar_boundary(risk, ticks, action):
    d = risk.pre_trade(leg(limit=5000.0 + ticks * 0.25), ctx())
    assert d.action == action
    if action == "reject":
        assert d.check == "price_collar"


@pytest.mark.parametrize("sent,action", [(4, "ok"), (5, "halt")])
def test_order_rate_boundary(risk, sent, action):
    d = risk.pre_trade(leg(), ctx(recent_order_ts=[NOW - 10] * sent))
    assert d.action == action


def test_orders_older_than_a_minute_do_not_count(risk):
    assert risk.pre_trade(leg(), ctx(recent_order_ts=[NOW - 60] * 9)).ok


@pytest.mark.parametrize("qty,action", [(2, "ok"), (3, "reject")])
def test_bot_contract_cap_boundary(risk, qty, action):
    # index_trend: max_contracts 2
    assert risk.pre_trade(leg(qty=qty), ctx()).action == action


def test_working_orders_count_toward_the_cap(risk):
    assert risk.pre_trade(leg(qty=1), ctx(working=2)).check == "contract_cap"


def test_reversal_after_an_exit_fits_the_cap(risk):
    # long 2, exit of 2 working, new short entry of 2: projected -2
    assert risk.pre_trade(leg(side=-1, qty=2, limit=4995.0), ctx(position=2, working=-2)).ok


@pytest.mark.parametrize("others,action", [(8, "ok"), (9, "reject")])
def test_account_cap_boundary(risk, others, action):
    # account max_contracts 10; this entry adds 2
    d = risk.pre_trade(leg(qty=2), ctx(gross_others=others))
    assert d.action == action
    if action == "reject":
        assert d.check == "account_cap"


def test_exits_skip_the_caps(risk):
    assert risk.pre_trade(leg("exit", side=-1, qty=2, limit=4995.0), ctx(position=2, gross_others=50)).ok


def test_halted_and_killed_reject(risk):
    assert risk.pre_trade(leg(), ctx(halted=True)).check == "halted"
    assert risk.pre_trade(leg(), ctx(killed=True)).check == "kill_switch"


def test_bot_daily_loss_boundary(risk):
    # index_trend: 300
    assert risk.loss_breaches({"index_trend": -299.99}) == ([], False)
    assert risk.loss_breaches({"index_trend": -300.0}) == (["index_trend"], False)


def test_account_daily_loss_boundary(risk, cfg):
    near = {n: 0.0 for n in cfg.bots}
    near.update(index_trend=-290.0, gold_breakout=-190.0, pine_trend=-290.0, index_opening_range=-290.0,
                crude_intraday=-190.0, index_mean_reversion=-140.0, pine_reversal=-109.99)
    assert sum(near.values()) == pytest.approx(-1499.99)
    assert risk.loss_breaches(near)[1] is False
    near["pine_reversal"] = -110.0
    assert risk.loss_breaches(near)[1] is True
