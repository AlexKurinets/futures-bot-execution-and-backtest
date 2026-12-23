"""The per-side cost model and the synthetic quotes it reads."""
import numpy as np
import pytest

from tradebot import synthetic
from tradebot.bars import SESSION_BARS
from helpers import parse_wed, ts


def test_buckets(cfg):
    c = cfg.costs
    wed = parse_wed()
    assert c.bucket("MES", ts(0)) == "open" and c.bucket("MES", ts(9)) == "open"
    assert c.bucket("MES", ts(10)) == "normal"
    assert c.bucket("MES", ts(385)) == "close"
    assert c.bucket("MCL", ts(60, wed)) == "report"           # Wednesday 09:30 CT
    assert c.bucket("MCL", ts(60)) == "normal"                # a Tuesday
    assert c.bucket("MES", ts(60, wed)) == "normal"           # only crude has a report bucket


def test_per_side_cost_adds_spread_delay_and_size(cfg):
    c = cfg.costs
    assert c.per_side_ticks("MES", ts(30), 1, 150, 2) == pytest.approx(0.5 + 0.4)
    assert c.per_side_ticks("MES", ts(30), 2, 150, 2) == pytest.approx(1.0 + 0.4)
    assert c.per_side_ticks("MES", ts(2), 1, 150, 2) == pytest.approx(0.5 + 1.0)
    assert c.per_side_ticks("MCL", ts(61, parse_wed()), 2, 4, 1) == pytest.approx(1.0 + 2.6)


@pytest.mark.parametrize("qty,shown,extra", [(1, 5, 0.0), (5, 5, 0.0), (6, 5, 1 / 6), (10, 5, 0.5),
                                             (15, 5, 1.0), (40, 25, 15 / 40)])
def test_size_cost_walks_one_level_per_displayed_size(cfg, qty, shown, extra):
    assert cfg.costs.size_ticks(qty, shown) == pytest.approx(extra)


@pytest.fixture(scope="module")
def year():
    return {s: synthetic.generate(s, "2025-01-01", "2025-12-31") for s in synthetic.SYMBOLS}


def test_quotes_are_wider_and_thinner_at_the_open_and_after_the_crude_report(year):
    for s, b in year.items():
        spread = b.spread.reshape(-1, SESSION_BARS)
        size = b.size.reshape(-1, SESSION_BARS)
        assert spread.min() >= 1
        assert spread[:, :10].mean() > spread[:, 30:370].mean(), s
        assert np.median(size[:, :10]) < np.median(size[:, 30:370]), s
    mcl = year["MCL"]
    days = synthetic.trading_days("2025-01-01", "2025-12-31")
    wed = np.array([d.weekday() == 2 for d in days])
    spread = mcl.spread.reshape(-1, SESSION_BARS)
    assert spread[wed][:, 60:65].mean() > 2 * spread[~wed][:, 60:65].mean() - 0.5


def test_the_bots_never_outgrow_the_displayed_size(cfg, year):
    for bot in cfg.bots.values():
        assert year[bot.contract].size.min() >= bot.max_contracts, bot.name


def test_average_cost_is_about_a_tick_on_the_index_micros_and_two_on_crude(cfg, year):
    def mean_cost(sym, qty):
        b = year[sym]
        return np.mean([cfg.costs.per_side_ticks(sym, int(t), int(sp), int(sz), qty)
                        for t, sp, sz in zip(b.ts[::7], b.spread[::7], b.size[::7])])
    assert 0.8 < mean_cost("MES", 2) < 1.2
    assert 0.8 < mean_cost("MNQ", 4) < 1.2
    assert 1.8 < mean_cost("MCL", 1) < 2.2


def test_around_the_crude_report_costs_three_to_four_ticks(cfg, year):
    b = year["MCL"]
    days = synthetic.trading_days("2025-01-01", "2025-12-31")
    rows = [i * SESSION_BARS + m for i, d in enumerate(days) if d.weekday() == 2 for m in range(60, 65)]
    costs = [cfg.costs.per_side_ticks("MCL", int(b.ts[r]), int(b.spread[r]), int(b.size[r]), 1) for r in rows]
    assert 3.0 <= np.mean(costs) <= 4.0
