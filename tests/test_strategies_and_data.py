"""Strategy behaviour and the synthetic market."""
import numpy as np
import pytest

from tradebot import synthetic
from tradebot.bars import SESSION_BARS, session_minute
from tradebot.config import Bot
from tradebot.strategies import build
from tradebot.strategies.rules import PineReversal


@pytest.fixture(scope="module")
def two_days():
    return {s: list(synthetic.generate(s).between_rows(0, 2 * SESSION_BARS)) for s in synthetic.SYMBOLS}


def sides(bot, inst, bars):
    s = build(bot, inst)
    return [s.on_bar(b) for b in bars]


def test_every_bot_is_deterministic_and_flat_before_the_close(cfg, two_days):
    for name, bot in cfg.bots.items():
        bars = two_days[bot.contract]
        a = sides(bot, cfg.inst(bot.contract), bars)
        assert a == sides(bot, cfg.inst(bot.contract), bars), name
        assert set(a) <= {-1, 0, 1}
        assert all(s == 0 for s, b in zip(a, bars) if session_minute(b.ts) >= SESSION_BARS - 5), name
        assert any(a), f"{name} never trades"


def test_state_does_not_carry_across_sessions(cfg, two_days):
    for name, bot in cfg.bots.items():
        bars = two_days[bot.contract]
        both = sides(bot, cfg.inst(bot.contract), bars)
        second_alone = sides(bot, cfg.inst(bot.contract), bars[SESSION_BARS:])
        assert both[SESSION_BARS:] == second_alone, name


def test_pine_rsi_port_matches_wilder_rsi(two_days):
    closes = [b.close for b in two_days["MES"][:200]]
    n = 14
    ch = np.diff(closes)
    up, dn = np.maximum(ch, 0), np.maximum(-ch, 0)
    au, ad = up[:n].mean(), dn[:n].mean()
    ref = [100 - 100 / (1 + au / ad)]
    for u, d in zip(up[n:], dn[n:]):
        au, ad = (au * (n - 1) + u) / n, (ad * (n - 1) + d) / n
        ref.append(100 - 100 / (1 + au / ad))
    s = PineReversal(length=n, oversold=0)  # thresholds that never trigger: only the RSI matters
    s.reset_session()
    got = []
    for b in two_days["MES"][:200]:
        s.decide(b, 0)
        if s.up.value is not None and s.dn.value is not None and s.up.n >= n:
            got.append(100 - 100 / (1 + s.up.value / s.dn.value))
    assert np.allclose(got, ref)


def test_unknown_kind_is_an_error(cfg):
    with pytest.raises(ValueError, match="unknown strategy kind"):
        build(Bot("x", "MES", "python", "nope", 1, 1, 1.0, {}), cfg.inst("MES"))


def test_synthetic_bars_are_reproducible_and_well_formed(cfg):
    a = synthetic.generate("MGC", "2025-01-01", "2025-01-31")
    b = synthetic.generate("MGC", "2025-01-01", "2025-01-31")
    assert np.array_equal(a.close, b.close) and np.array_equal(a.ts, b.ts)
    assert len(a) == 23 * SESSION_BARS                              # weekdays in January 2025
    assert np.all(a.low <= np.minimum(a.open, a.close)) and np.all(a.high >= np.maximum(a.open, a.close))
    ticks = a.close / cfg.inst("MGC").tick_size
    assert np.allclose(ticks, np.round(ticks))


def test_calendar_is_weekdays_only():
    days = synthetic.trading_days("2025-01-01", "2025-12-31")
    assert len(days) == 261 and all(d.weekday() < 5 for d in days)


def test_opening_drive_share_drops_in_the_final_year():
    spec = synthetic.WORLD["MES"]
    assert spec["drive"][2023] == spec["drive"][2024] > spec["drive"][2025]
