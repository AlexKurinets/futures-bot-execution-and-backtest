"""The fill model shared by the backtester and the simulated broker."""
import pytest

from tradebot.book import OrderBook
from helpers import bar

TICK = 0.25  # MES


@pytest.fixture
def book(cfg):
    return OrderBook(cfg.instruments)


def test_market_order_fills_next_bar_open_plus_one_tick(book):
    book.submit("b|20250304T1430Z|entry", "MES", 1, 2, 5005.0, step=0)
    assert book.process_bar(bar("MES", 0, 5000.0), step=0) == []          # not on the signal bar
    (f,) = book.process_bar(bar("MES", 1, 5000.0, 5003.0, 4999.0, 5002.0), step=1)
    assert (f.price, f.qty, f.slip_ticks) == (5000.25, 2, 1.0)


def test_crude_pays_two_ticks_a_side(book):
    book.submit("c|20250304T1430Z|entry", "MCL", -1, 1, 74.80, step=0)
    (f,) = book.process_bar(bar("MCL", 1, 75.00), step=1)
    assert f.price == pytest.approx(74.98) and f.slip_ticks == 2.0


def test_collar_rests_instead_of_filling_further_away(book):
    # last trade 5000, collar 20 ticks: buy limit 5005. The next bar opens at 5010.
    book.submit("b|20250304T1430Z|entry", "MES", 1, 1, 5005.0, step=0)
    assert book.process_bar(bar("MES", 1, 5010.0, 5012.0, 5006.0, 5011.0), step=1) == []
    assert len(book.open_orders()) == 1
    (f,) = book.process_bar(bar("MES", 2, 5009.0, 5009.0, 5004.0, 5005.0), step=2)
    assert f.price == 5005.0


def test_stop_rests_from_the_fill_and_fills_with_slippage(book):
    book.submit("b|20250304T1430Z|entry", "MES", 1, 1, 5005.0, step=0, stop_ticks=8, target_ticks=16)
    (entry,) = book.process_bar(bar("MES", 1, 5000.0, 5001.0, 4999.0, 5000.0), step=1)
    stop = book.by_ref("b|20250304T1430Z|stop")
    tp = book.by_ref("b|20250304T1430Z|tp")
    assert entry.price == 5000.25
    assert stop.active and stop.price == 5000.25 - 8 * TICK
    assert tp.price == 5000.25 + 16 * TICK
    (f,) = book.process_bar(bar("MES", 2, 4999.0, 4999.0, 4997.75, 4998.0), step=2)
    assert f.ref.endswith("|stop") and f.price == 4998.25 - TICK
    assert book.open_orders() == []                                      # the target went with it


def test_stop_gap_fills_at_the_open(book):
    book.submit("b|20250304T1430Z|entry", "MES", 1, 1, 5005.0, step=0, stop_ticks=8)
    book.process_bar(bar("MES", 1, 5000.0), step=1)
    (f,) = book.process_bar(bar("MES", 2, 4990.0), step=2)
    assert f.price == 4990.0 - TICK and f.slip_ticks == 1.0


def test_target_needs_a_trade_through_not_a_touch(book):
    book.submit("b|20250304T1430Z|entry", "MES", 1, 1, 5005.0, step=0, stop_ticks=40, target_ticks=8)
    book.process_bar(bar("MES", 1, 5000.0), step=1)                     # fill 5000.25, target 5002.25
    assert book.process_bar(bar("MES", 2, 5001.0, 5002.25, 5000.5, 5002.0), step=2) == []
    (f,) = book.process_bar(bar("MES", 3, 5002.0, 5002.5, 5001.0, 5002.0), step=3)
    assert f.ref.endswith("|tp") and f.price == 5002.25 and f.slip_ticks == 0.0


def test_stop_first_when_a_bar_reaches_both(book):
    book.submit("b|20250304T1430Z|entry", "MES", 1, 1, 5005.0, step=0, stop_ticks=4, target_ticks=4)
    book.process_bar(bar("MES", 1, 5000.0), step=1)
    (f,) = book.process_bar(bar("MES", 2, 5000.0, 5003.0, 4997.0, 5000.0), step=2)
    assert f.ref.endswith("|stop")


def test_cancelling_the_entry_cancels_its_children(book):
    oid = book.submit("b|20250304T1430Z|entry", "MES", 1, 1, 5005.0, step=0, stop_ticks=8, target_ticks=8)
    assert len(book.open_orders()) == 3
    book.cancel(oid)
    assert book.open_orders() == []


def test_children_wait_for_the_entry(book):
    book.submit("b|20250304T1430Z|entry", "MES", 1, 1, 5005.0, step=0, stop_ticks=1)
    # a bar that would hit any stop does nothing before the entry has filled
    assert book.process_bar(bar("MES", 0, 5000.0, 5000.0, 4990.0, 4995.0), step=0) == []
