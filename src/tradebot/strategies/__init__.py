"""Strategy registry: build a bot's strategy object from its kind and params."""
from __future__ import annotations

from ..config import Bot, Instrument
from .base import Strategy
from .rules import KINDS


def build(bot: Bot, inst: Instrument) -> Strategy:
    try:
        cls = KINDS[bot.kind]
    except KeyError as e:
        raise ValueError(f"{bot.name}: unknown strategy kind {bot.kind}") from e
    params = {k: v for k, v in bot.params.items() if k not in ("stop_ticks", "target_ticks")}
    params["_tick"] = inst.tick_size
    return cls(**params)


__all__ = ["Strategy", "build", "KINDS"]
