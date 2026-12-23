"""The fill model shared by the backtester and the simulated broker."""
import dataclasses

import pytest

from tradebot.book import OrderBook
from helpers import bar, ts

TICK = 0.25          # MES
MES_COST = 0.9       # ticks a side in a normal minute: half a 1-tick spread plus 0.4 of delay


@pytest.fixture
def book(cfg):
    return OrderBook(cfg.instruments, cfg.costs)


def test_market_order_fills_next_bar_open_plus_its_cost(book):
    book.submit("b|20250304T1430Z|entry", "MES", 1, 2, 5005.0, step=0)
    assert book.process_bar(bar("MES", 30, 5000.0), step=0) == []          # not on the signal bar
    (f,) = book.process_bar(bar("MES", 31, 5000.0, 5003.0, 4999.0, 5002.0), step=1)
    assert f.price == pytest.approx(5000.0 + MES_COST * TICK) and f.qty == 2
    assert f.slip_ticks == pytest.approx(MES_COST)


def test_crude_pays_its_wider_delay(book):
    book.submit("c|20250304T1430Z|entry", "MCL", -1, 1, 74.80, step=0)
    (f,) = book.process_bar(bar("MCL", 31, 75.00), step=1)
    assert f.price == pytest.approx(75.00 - 1.9 * 0.01) and f.slip_ticks == pytest.approx(1.9)


def test_the_open_and_a_wide_spread_cost_more(book):
    book.submit("b|20250304T1430Z|entry", "MES", 1, 1, 5005.0, step=0)
    (f,) = book.process_bar(bar("MES", 0, 5000.0), step=1)              # the opening minute
    assert f.slip_ticks == pytest.approx(0.5 + 1.0)
    wide = dataclasses.replace(bar("MES", 30, 5000.0), spread=3)
    book.submit("b|20250304T1459Z|entry", "MES", 1, 1, 5005.0, step=1)
    (g,) = book.process_bar(wide, step=2)
    assert g.slip_ticks == pytest.approx(1.5 + 0.4)


def test_an_order_past_the_displayed_size_walks_the_book(book):
    from tradebot.bars import Bar
    b = Bar("MES", ts(30), 5000.0, 5001.0, 4999.0, 5000.0, 100, 1, 25)
    book.submit("b|20250304T1459Z|entry", "MES", 1, 40, 5005.0, step=0)
    (f,) = book.process_bar(b, step=1)
    # 25 at the touch, 15 one tick further: 15/40 = 0.375 extra ticks on average
    assert f.slip_ticks == pytest.approx(0.5 + 0.4 + 0.375)


def test_collar_rests_instead_of_filling_further_away(book):
    # last trade 5000, collar 20 ticks: buy limit 5005. The next bar opens at 5010.
    book.submit("b|20250304T1430Z|entry", "MES", 1, 1, 5005.0, step=0)
    assert book.process_bar(bar("MES", 31, 5010.0, 5012.0, 5006.0, 5011.0), step=1) == []
    assert len(book.open_orders()) == 1
    (f,) = book.process_bar(bar("MES", 32, 5009.0, 5009.0, 5004.0, 5005.0), step=2)
    assert f.price == 5005.0


def test_stop_rests_from_the_fill_and_pays_its_cost(book):
    book.submit("b|20250304T1430Z|entry", "MES", 1, 1, 5005.0, step=0, stop_ticks=8, target_ticks=16)
    (entry,) = book.process_bar(bar("MES", 31, 5000.0, 5001.0, 4999.0, 5000.0), step=1)
    stop = book.by_ref("b|20250304T1430Z|stop")
    tp = book.by_ref("b|20250304T1430Z|tp")
    assert entry.price == pytest.approx(5000.225)
    assert stop.active and stop.price == 4998.25                         # 8 ticks under the fill, on the grid
    assert tp.price == 5004.25
    (f,) = book.process_bar(bar("MES", 32, 4999.0, 4999.0, 4997.75, 4998.0), step=2)
    assert f.ref.endswith("|stop") and f.price == pytest.approx(4998.25 - MES_COST * TICK)
    assert book.open_orders() == []                                      # the target went with it


def test_stop_gap_fills_at_the_open_less_its_cost(book):
    book.submit("b|20250304T1430Z|entry", "MES", 1, 1, 5005.0, step=0, stop_ticks=8)
    book.process_bar(bar("MES", 31, 5000.0), step=1)
    (f,) = book.process_bar(bar("MES", 32, 4990.0), step=2)
    assert f.price == pytest.approx(4990.0 - MES_COST * TICK) and f.slip_ticks == pytest.approx(MES_COST)


def test_target_needs_a_trade_through_and_pays_nothing(book):
    book.submit("b|20250304T1430Z|entry", "MES", 1, 1, 5005.0, step=0, stop_ticks=40, target_ticks=8)
    book.process_bar(bar("MES", 31, 5000.0), step=1)                     # fill 5000.225, target 5002.25
    assert book.process_bar(bar("MES", 32, 5001.0, 5002.25, 5000.5, 5002.0), step=2) == []
    (f,) = book.process_bar(bar("MES", 33, 5002.0, 5002.5, 5001.0, 5002.0), step=3)
    assert f.ref.endswith("|tp") and f.price == 5002.25 and f.slip_ticks == 0.0


def test_stop_first_when_a_bar_reaches_both(book):
    book.submit("b|20250304T1430Z|entry", "MES", 1, 1, 5005.0, step=0, stop_ticks=4, target_ticks=4)
    book.process_bar(bar("MES", 31, 5000.0), step=1)
    (f,) = book.process_bar(bar("MES", 32, 5000.0, 5003.0, 4997.0, 5000.0), step=2)
    assert f.ref.endswith("|stop")


def test_cancelling_the_entry_cancels_its_children(book):
    oid = book.submit("b|20250304T1430Z|entry", "MES", 1, 1, 5005.0, step=0, stop_ticks=8, target_ticks=8)
    assert len(book.open_orders()) == 3
    book.cancel(oid)
    assert book.open_orders() == []


def test_children_wait_for_the_entry(book):
    book.submit("b|20250304T1430Z|entry", "MES", 1, 1, 5005.0, step=0, stop_ticks=1)
    assert book.process_bar(bar("MES", 30, 5000.0, 5000.0, 4990.0, 4995.0), step=0) == []
