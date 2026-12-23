"""Small builders for hand-made bars and scenarios."""
from tradebot.bars import SESSION_OPEN, Bar, parse_day

DAY = parse_day("2025-03-04")          # a Tuesday


def parse_wed() -> int:
    return parse_day("2025-03-05")


def ts(minute: int, day: int = DAY) -> int:
    return day + SESSION_OPEN + minute * 60


def bar(symbol: str, minute: int, o: float, h: float | None = None, lo: float | None = None,
        c: float | None = None, day: int = DAY) -> Bar:
    c = o if c is None else c
    h = max(o, c) if h is None else h
    lo = min(o, c) if lo is None else lo
    return Bar(symbol, ts(minute, day), o, h, lo, c, 100)


def flat_bars(symbol: str, price: float, n: int, start: int = 0, day: int = DAY) -> list[Bar]:
    return [bar(symbol, start + i, price, day=day) for i in range(n)]
