"""Order references.

Every order carries a reference built from the bot, the signal bar and the leg, sent to
the broker as the order's reference field (IBKR's orderRef). The same target always
produces the same reference, so after a reconnect the service can ask the broker which
references already exist and skip them instead of sending them again.

    index_trend|20250314T1431Z|entry     the entry for the signal on the 14:31 bar
    index_trend|20250314T1431Z|stop      its protective stop, resting at the broker
    index_trend|20250314T1431Z|tp        its profit target
    index_trend|20250314T1431Z|exit      the exit sent when a later signal changes the target
    index_trend|20250314T1907Z|flatten   a risk flatten (daily loss limit)
    index_trend|20250314T1907Z|kill      the kill switch
"""
from __future__ import annotations

from typing import NamedTuple

from .bars import fmt_ts

SEP = "|"
LEGS = ("entry", "exit", "stop", "tp", "flatten", "kill")
PARENT_LEGS = ("entry", "exit", "flatten", "kill")
CHILD_LEGS = ("stop", "tp")


class Ref(NamedTuple):
    strategy: str
    signal: str
    leg: str


def make_ref(strategy: str, signal_ts: int, leg: str) -> str:
    if leg not in LEGS:
        raise ValueError(f"unknown leg {leg}")
    if SEP in strategy:
        raise ValueError("strategy names may not contain '|'")
    return f"{strategy}{SEP}{fmt_ts(signal_ts)}{SEP}{leg}"


def parse_ref(ref: str | None) -> Ref | None:
    """None for an order this service didn't send (no reference, or a foreign one)."""
    if not ref:
        return None
    parts = ref.split(SEP)
    if len(parts) != 3 or parts[2] not in LEGS:
        return None
    return Ref(*parts)


def child_ref(parent_ref: str, leg: str) -> str:
    strategy, signal, _ = parent_ref.split(SEP)
    return f"{strategy}{SEP}{signal}{SEP}{leg}"
