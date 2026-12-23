"""Pre-trade checks and loss limits. They live here, in one place, not in the strategies.

Pre-trade, in this order (the first that fails decides):
  kill switch        killed: reject everything
  halted             the bot is halted: reject
  data age           last trade older than stale_data_seconds: hold the order until data is fresh
  price collar       the order's limit is more than collar_ticks from the last trade: reject
  order rate         the bot already sent order_rate_per_minute orders in the last 60 s: halt the bot
  contract cap       an entry would take the bot past max_contracts: reject
  account cap        an entry would take gross contracts, open and working, past the account cap: reject

Loss limits, checked on every minute's mark to market and after fills:
  bot daily loss     realized plus open P&L for the session at or below -daily_loss_limit:
                     flatten the bot, halt it until the next session
  account daily loss the sum over bots at or below the account limit: flatten and halt everything
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import NamedTuple

from .broker.base import Quote
from .config import Config
from .orders import Leg

EPS = 1e-9


class Decision(NamedTuple):
    action: str          # ok | hold | reject | halt
    check: str = ""
    detail: str = ""

    @property
    def ok(self) -> bool:
        return self.action == "ok"


OK = Decision("ok")


@dataclass
class RiskContext:
    now: int
    quote: Quote | None
    position: int                    # this bot's position
    working: int                     # this bot's working parents, signed
    gross_others: int                # sum over other bots of |position + working|
    recent_order_ts: list[int] = field(default_factory=list)
    halted: bool = False
    killed: bool = False


class RiskEngine:
    def __init__(self, cfg: Config):
        self.cfg = cfg

    def pre_trade(self, leg: Leg, ctx: RiskContext) -> Decision:
        cfg, bot = self.cfg, self.cfg.bots[leg.strategy]
        inst = cfg.inst(leg.symbol)
        if ctx.killed:
            return Decision("reject", "kill_switch", "kill switch is on")
        if ctx.halted:
            return Decision("reject", "halted", "bot is halted")
        if ctx.quote is None:
            return Decision("hold", "data_age", "no market data yet")
        age = ctx.now - ctx.quote.ts
        if age > cfg.risk.stale_data_seconds + EPS:
            return Decision("hold", "data_age", f"last trade {age:.0f}s old")
        collar = inst.collar_ticks * inst.tick_size
        if abs(leg.limit - ctx.quote.price) > collar + EPS:
            return Decision("reject", "price_collar",
                            f"limit {leg.limit} is {abs(leg.limit - ctx.quote.price) / inst.tick_size:.0f} ticks "
                            f"from the last trade {ctx.quote.price}")
        window = [t for t in ctx.recent_order_ts if t > ctx.now - 60]
        if len(window) >= cfg.risk.order_rate_per_minute:
            return Decision("halt", "order_rate", f"{len(window)} orders in the last 60 s")
        if leg.leg == "entry":
            after = ctx.position + ctx.working + leg.side * leg.qty
            if abs(after) > bot.max_contracts:
                return Decision("reject", "contract_cap", f"{abs(after)} contracts against a cap of {bot.max_contracts}")
            gross = ctx.gross_others + abs(after)
            if gross > cfg.account.max_contracts:
                return Decision("reject", "account_cap",
                                f"{gross} gross contracts against an account cap of {cfg.account.max_contracts}")
        return OK

    def loss_breaches(self, daily_pnl: dict[str, float]) -> tuple[list[str], bool]:
        """Bots at or past their daily loss limit, and whether the account limit is breached."""
        bots = [n for n, pnl in daily_pnl.items() if pnl <= -self.cfg.bots[n].daily_loss_limit + EPS]
        account = sum(daily_pnl.values()) <= -self.cfg.account.daily_loss_limit + EPS
        return bots, account
