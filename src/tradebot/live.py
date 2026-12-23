"""The live loop: one minute of bars in, targets to the execution service, orders out.

The running service drives it from the simulated gateway over HTTP; the parity test and
the replay sessions drive it in process. Either way the strategies are the same classes
the backtester runs.
"""
from __future__ import annotations

from .bars import Bar
from .broker.base import Quote
from .config import Config
from .execution import ExecutionService
from .orders import Target
from .strategies import build


class LiveLoop:
    def __init__(self, cfg: Config, service: ExecutionService, python_bots: list[str] | None = None):
        self.cfg = cfg
        self.service = service
        names = python_bots if python_bots is not None else [n for n, b in cfg.bots.items() if b.source == "python"]
        self.strategies = {n: build(cfg.bots[n], cfg.inst(cfg.bots[n].contract)) for n in names}
        self.prev = {n: 0 for n in names}
        self.by_symbol: dict[str, list[str]] = {}
        for n in names:
            self.by_symbol.setdefault(cfg.bots[n].contract, []).append(n)
        self.last_bar_ts = 0

    def on_minute(self, bars: list[Bar], quotes: dict[str, Quote], targets: list[Target] = ()) -> None:
        if not bars:
            return
        now = max(b.end for b in bars)
        bar_ts = max(b.ts for b in bars)
        svc = self.service
        svc.begin_minute(now, bar_ts, quotes)
        for t in targets:
            svc.submit_target(t)
        for bar in bars:
            for name in self.by_symbol.get(bar.symbol, ()):
                side = self.strategies[name].on_bar(bar)
                if side != self.prev[name]:
                    self.prev[name] = side
                    bot = self.cfg.bots[name]
                    svc.submit_target(Target(name, bot.contract, side * bot.size, bar.ts, bot.stop_ticks,
                                             bot.target_ticks))
        svc.end_minute()
        self.last_bar_ts = bar_ts
