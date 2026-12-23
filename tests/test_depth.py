"""Depth: walking the book, the latency buckets, and the synthetic ten-level books."""
import numpy as np
import pytest

from tradebot import synthetic
from tradebot.bars import SESSION_BARS
from tradebot.book import OrderBook
from tradebot.depth import Book, anchored, walk
from helpers import parse_wed, ts

LEVELS = ((100.0, 10), (101.0, 20), (102.0, 30))


def test_walk_takes_each_level_in_turn():
    assert walk(LEVELS, 5, 1, 1.0) == 100.0
    assert walk(LEVELS, 25, 1, 1.0) == pytest.approx((10 * 100 + 15 * 101) / 25)
    # past the last level the rest fills a tick further out
    assert walk(LEVELS, 70, 1, 1.0) == pytest.approx((1000 + 2020 + 3060 + 10 * 103) / 70)


def test_a_stop_walks_the_same_shape_from_its_own_price():
    book = Book(bids=((99.0, 5), (98.0, 7)), asks=LEVELS[:2])
    moved = anchored(book, -1, 95.0, 1.0)
    assert moved.bids == ((95.0, 5), (94.0, 7)) and moved.asks == book.asks


def test_latency_buckets(cfg):
    d = cfg.depth
    wed = parse_wed()
    assert d.bucket("MES", ts(0)) == "open" and d.bucket("MES", ts(10)) == "normal"
    assert d.bucket("MES", ts(385)) == "close"
    assert d.bucket("MCL", ts(60, wed)) == "report" and d.bucket("MCL", ts(60)) == "normal"
    assert d.bucket("MES", ts(60, wed)) == "normal"
    assert d.latency_ticks("MCL", ts(61, wed)) == 2.8


@pytest.fixture(scope="module")
def year():
    return {s: synthetic.generate(s, "2025-01-01", "2025-12-31") for s in synthetic.SYMBOLS}


def test_synthetic_books_are_reproducible_and_well_formed(cfg, year):
    for s, bars in year.items():
        tick = cfg.inst(s).tick_size
        for b in list(bars.between_rows(1000, 1003)):
            book = synthetic.depth_snapshot(b, tick)
            assert book == synthetic.depth_snapshot(b, tick)
            assert len(book.bids) == len(book.asks) == 10
            assert book.bids[0][1] == book.asks[0][1] == b.size
            assert round((book.asks[0][0] - book.bids[0][0]) / tick) == b.spread
            assert b.open in (book.bids[0][0], book.asks[0][0])
            prices = [p for p, _ in book.bids + book.asks]
            assert np.allclose(np.array(prices) / tick, np.round(np.array(prices) / tick))


def test_deeper_levels_are_thicker_than_the_best(cfg, year):
    b = list(year["MES"].between_rows(5000, 5200))
    books = [synthetic.depth_snapshot(x, 0.25) for x in b]
    assert np.mean([bk.asks[5][1] / bk.asks[0][1] for bk in books]) > 2


def test_quotes_are_wider_and_thinner_at_the_open_and_after_the_crude_report(year):
    for s, b in year.items():
        spread = b.spread.reshape(-1, SESSION_BARS)
        size = b.size.reshape(-1, SESSION_BARS)
        assert spread[:, :10].mean() > spread[:, 30:370].mean(), s
        assert np.median(size[:, :10]) < np.median(size[:, 30:370]), s
    days = synthetic.trading_days("2025-01-01", "2025-12-31")
    wed = np.array([d.weekday() == 2 for d in days])
    spread = year["MCL"].spread.reshape(-1, SESSION_BARS)
    assert spread[wed][:, 60:65].mean() > spread[~wed][:, 60:65].mean() + 0.8


def test_the_bots_fit_inside_the_best_level(cfg, year):
    for bot in cfg.bots.values():
        assert year[bot.contract].size.min() >= bot.max_contracts, bot.name


def _mean_cost(cfg, b, sym, qty, rows):
    ob = OrderBook(cfg.instruments, cfg.depth)
    tick = cfg.inst(sym).tick_size
    out = []
    for r in rows:
        bar = next(iter(b.between_rows(r, r + 1)))
        for side in (1, -1):
            px = ob.market_price(side, qty, bar, ob.book_at(bar))
            out.append((px - bar.open) * side / tick)
    return float(np.mean(out))


def test_average_cost_is_about_a_tick_on_the_index_micros_and_two_on_crude(cfg, year):
    rows = range(0, len(year["MES"]), 37)
    assert 0.8 < _mean_cost(cfg, year["MES"], "MES", 2, rows) < 1.2
    assert 0.8 < _mean_cost(cfg, year["MNQ"], "MNQ", 4, rows) < 1.2
    assert 1.8 < _mean_cost(cfg, year["MCL"], "MCL", 1, rows) < 2.3


def test_around_the_crude_report_costs_three_to_four_ticks(cfg, year):
    days = synthetic.trading_days("2025-01-01", "2025-12-31")
    rows = [i * SESSION_BARS + m for i, d in enumerate(days) if d.weekday() == 2 for m in range(60, 65)]
    assert 3.0 <= _mean_cost(cfg, year["MCL"], "MCL", 1, rows) <= 4.0
