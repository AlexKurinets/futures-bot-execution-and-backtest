"""The fill model shared by the backtester and the simulated broker, on a hand-built book.

The book: the bar's open is the best bid, the best offer is one tick above, and level k
on each side shows 10 * (k + 1) contracts.
"""
import pytest

from tradebot.bars import Bar
from tradebot.book import OrderBook
from tradebot.depth import Book
from helpers import bar, ts

TICK = 0.25          # MES
LAT = 0.5            # MES latency in a normal minute, ticks


def ladder(b, tick, levels):
    return Book(bids=tuple((b.open - k * tick, 10 * (k + 1)) for k in range(levels)),
                asks=tuple((b.open + (k + 1) * tick, 10 * (k + 1)) for k in range(levels)))


@pytest.fixture
def book(cfg):
    return OrderBook(cfg.instruments, cfg.depth, book_source=ladder)


def vol_bar(minute, o, h, lo, c, volume):
    return Bar("MES", ts(minute), o, h, lo, c, volume)


def test_a_buy_takes_the_offer_after_the_latency_move(book):
    book.submit("b|20250304T1500Z|entry", "MES", 1, 2, 5005.0, step=0)
    assert book.process_bar(bar("MES", 30, 5000.0), step=0) == []          # not on the signal bar
    (f,) = book.process_bar(bar("MES", 31, 5000.0, 5003.0, 4999.0, 5002.0), step=1)
    assert f.price == pytest.approx(5000.25 + LAT * TICK) and f.slip_ticks == pytest.approx(1.0 + LAT)


def test_a_sell_takes_the_bid_and_crude_pays_its_longer_latency(book):
    book.submit("c|20250304T1500Z|entry", "MCL", -1, 1, 74.80, step=0)
    (f,) = book.process_bar(bar("MCL", 31, 75.00), step=1)
    assert f.price == pytest.approx(75.00 - 1.6 * 0.01) and f.slip_ticks == pytest.approx(1.6)


def test_an_order_bigger_than_the_best_level_walks_the_book(book):
    book.submit("b|20250304T1500Z|entry", "MES", 1, 25, 5010.0, step=0)
    (f,) = book.process_bar(bar("MES", 31, 5000.0), step=1)
    vwap = (10 * 5000.25 + 15 * 5000.50) / 25
    assert f.price == pytest.approx(vwap + LAT * TICK)


def test_the_opening_minutes_have_a_longer_latency(book):
    book.submit("b|20250304T1430Z|entry", "MES", 1, 1, 5005.0, step=0)
    (f,) = book.process_bar(bar("MES", 0, 5000.0), step=1)
    assert f.slip_ticks == pytest.approx(1.0 + 1.1)


def test_collar_rests_instead_of_filling_further_away(book):
    book.submit("b|20250304T1500Z|entry", "MES", 1, 1, 5005.0, step=0)
    assert book.process_bar(bar("MES", 31, 5010.0, 5012.0, 5006.0, 5011.0), step=1) == []
    assert len(book.open_orders()) == 1
    (f,) = book.process_bar(bar("MES", 32, 5009.0, 5009.0, 5004.0, 5005.0), step=2)
    assert f.price == 5005.0


def test_stop_rests_from_the_fill_and_walks_the_book_at_its_price(book, cfg):
    book.submit("b|20250304T1500Z|entry", "MES", 1, 1, 5005.0, step=0, stop_ticks=8, target_ticks=16)
    (entry,) = book.process_bar(bar("MES", 31, 5000.0), step=1)
    stop = book.by_ref("b|20250304T1500Z|stop")
    assert stop.active and stop.price == cfg.inst("MES").round_price(entry.price - 8 * TICK)
    (f,) = book.process_bar(bar("MES", 32, 4999.0, 4999.0, 4997.75, 4998.0), step=2)
    assert f.ref.endswith("|stop") and f.price == pytest.approx(stop.price - LAT * TICK)
    assert f.slip_ticks == pytest.approx(LAT)
    assert book.open_orders() == []                                         # the target went with it


def test_stop_that_gaps_walks_the_book_at_the_open(book):
    book.submit("b|20250304T1500Z|entry", "MES", 1, 1, 5005.0, step=0, stop_ticks=8)
    book.process_bar(bar("MES", 31, 5000.0), step=1)
    (f,) = book.process_bar(bar("MES", 32, 4990.0), step=2)
    assert f.price == pytest.approx(4990.0 - LAT * TICK)


def test_target_waits_for_the_queue_ahead_of_it(book, cfg):
    book.submit("b|20250304T1500Z|entry", "MES", 1, 1, 5005.0, step=0, stop_ticks=40, target_ticks=8)
    book.process_bar(bar("MES", 31, 5000.0), step=1)
    tp = book.by_ref("b|20250304T1500Z|tp")
    level = round((tp.price - 5000.25) / TICK)
    assert tp.queue_ahead == 10 * (level + 1)                                # its level of the book
    touch = round((tp.price - 5001.0) / TICK) + 1                           # price levels the touching bar spans
    per_bar = tp.queue_ahead / 2 + 1                                        # a bar clears a bit over half the queue
    assert book.process_bar(vol_bar(32, 5001.0, tp.price, 5001.0, 5002.0, per_bar * touch), step=2) == []
    (f,) = book.process_bar(vol_bar(33, 5001.0, tp.price, 5001.0, 5002.0, per_bar * touch), step=3)
    assert f.ref.endswith("|tp") and f.price == tp.price and f.slip_ticks == 0.0


def test_target_fills_at_once_when_price_trades_through(book):
    book.submit("b|20250304T1500Z|entry", "MES", 1, 1, 5005.0, step=0, stop_ticks=40, target_ticks=8)
    book.process_bar(bar("MES", 31, 5000.0), step=1)
    tp = book.by_ref("b|20250304T1500Z|tp")
    (f,) = book.process_bar(vol_bar(32, 5001.0, tp.price + TICK, 5001.0, 5002.0, 1), step=2)
    assert f.price == tp.price


def test_stop_first_when_a_bar_reaches_both(book):
    book.submit("b|20250304T1500Z|entry", "MES", 1, 1, 5005.0, step=0, stop_ticks=4, target_ticks=4)
    book.process_bar(bar("MES", 31, 5000.0), step=1)
    (f,) = book.process_bar(bar("MES", 32, 5000.0, 5003.0, 4997.0, 5000.0), step=2)
    assert f.ref.endswith("|stop")


def test_cancelling_the_entry_cancels_its_children(book):
    oid = book.submit("b|20250304T1500Z|entry", "MES", 1, 1, 5005.0, step=0, stop_ticks=8, target_ticks=8)
    assert len(book.open_orders()) == 3
    book.cancel(oid)
    assert book.open_orders() == []


def test_children_wait_for_the_entry(book):
    book.submit("b|20250304T1500Z|entry", "MES", 1, 1, 5005.0, step=0, stop_ticks=1)
    assert book.process_bar(bar("MES", 30, 5000.0, 5000.0, 4990.0, 4995.0), step=0) == []
