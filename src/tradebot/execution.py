"""The execution service: the only code that talks to the broker.

Strategies (and the TradingView webhook) hand it target positions. Once a minute it:

1. connects if it isn't connected, and on every (re)connect reads executions and open
   orders back from the broker before it does anything else;
2. applies new executions to each bot's position, by order reference;
3. marks every bot to market and applies the daily loss limits;
4. for every bot, plans the orders still needed for its target and sends each one that
   passes the risk checks and whose reference the broker doesn't already have;
5. every reconcile_seconds, and after every reconnect, compares the broker's positions
   with the bots' own, counting fills the broker's position report doesn't include yet;
   a difference halts every bot on that contract and sends an alert.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field

from .bars import session_day
from .broker.base import Broker, BrokerDisconnected, BrokerOrder, OrderRequest, Quote
from .config import Bot, Config
from .journal import MemoryJournal, Notifier
from .orders import PositionTracker, Target, collar_price, plan_orders, sign
from .risk import RiskContext, RiskEngine
from .tags import CHILD_LEGS, PARENT_LEGS, make_ref, parse_ref


@dataclass
class BotState:
    bot: Bot
    tracker: PositionTracker
    target: Target | None = None
    halt: str | None = None            # None, "session", "manual" or "kill"
    halt_reason: str = ""
    working: dict[str, BrokerOrder] = field(default_factory=dict)
    sent_ts: list[int] = field(default_factory=list)
    session_realized: float = 0.0
    last_hold: str | None = None

    def parents(self) -> dict[str, int]:
        return {r: o.order_id for r, o in self.working.items() if parse_ref(r).leg in PARENT_LEGS}

    def active_children(self) -> list[int]:
        return [o.order_id for r, o in self.working.items() if parse_ref(r).leg in CHILD_LEGS and o.active]

    def working_signed(self) -> int:
        return sum(o.side * o.qty for r, o in self.working.items() if parse_ref(r).leg in PARENT_LEGS)


class ExecutionService:
    def __init__(self, cfg: Config, broker: Broker, journal=None, notifier: Notifier | None = None):
        self.cfg = cfg
        self.broker = broker
        self.risk = RiskEngine(cfg)
        self.journal = journal or MemoryJournal()
        self.notifier = notifier or Notifier(self.journal)
        self.state = {n: BotState(b, PositionTracker(n, cfg.inst(b.contract))) for n, b in cfg.bots.items()}
        self.connected = False
        self.disconnected_since: int | None = None
        self.disconnect_alerted = False
        self.exec_seq = 0
        self.exec_log: list = []
        self.known_refs: set[str] = set()
        self.untagged: list = []
        self.quotes: dict[str, Quote] = {}
        self.now = 0
        self.bar_ts = 0
        self.session: int | None = None
        self.last_reconcile: int | None = None
        self.reconcile_due = True
        self.killed = False
        self.mismatched: set[str] = set()

    # ---------------------------------------------------------------- connection
    def _lost(self, why: str) -> None:
        if self.connected or self.disconnected_since is None:
            self.journal.record("connection", {"ts": self.now, "event": "disconnected", "detail": why})
        self.connected = False
        if self.disconnected_since is None:
            self.disconnected_since = self.now

    def ensure_connected(self) -> bool:
        if self.connected:
            return True
        try:
            self.broker.connect()
            self.connected = True
            self.refresh()
        except BrokerDisconnected as e:
            self._lost(str(e))
            limit = self.cfg.risk.disconnect_alert_seconds
            if (self.disconnected_since is not None and not self.disconnect_alerted
                    and self.now - self.disconnected_since > limit):
                self.disconnect_alerted = True
                self.notifier.send(self.now, "alert", f"broker disconnected for more than {limit} s")
            return False
        self.journal.record("connection", {"ts": self.now, "event": "connected",
                                           "detail": f"synced to execution {self.exec_seq}"})
        self.disconnected_since = None
        self.disconnect_alerted = False
        self.reconcile_due = True
        return True

    def refresh(self) -> None:
        """Read executions and open orders back from the broker."""
        for e in sorted(self.broker.executions(self.exec_seq), key=lambda e: e.seq):
            if e.seq <= self.exec_seq:
                continue
            self.exec_seq = e.seq
            r = parse_ref(e.ref)
            mine = r is not None and r.strategy in self.state
            self.exec_log.append((e.seq, e.symbol, e.side * e.qty, mine))
            self.journal.record("executions", {"seq": e.seq, "order_id": e.order_id, "ref": e.ref,
                                               "strategy": r.strategy if mine else None, "contract": e.symbol,
                                               "side": e.side, "qty": e.qty, "price": e.price,
                                               "commission": e.commission, "ts": e.ts})
            if not mine:
                self.untagged.append(e)
                continue
            self.known_refs.add(e.ref)
            self.state[r.strategy].tracker.apply(e.ref, e.side, e.qty, e.price, e.ts, e.slip_ticks)
        for st in self.state.values():
            st.working = {}
        for o in self.broker.open_orders():
            r = parse_ref(o.ref)
            if r is not None and r.strategy in self.state:
                self.state[r.strategy].working[o.ref] = o
                self.known_refs.add(o.ref)

    # ---------------------------------------------------------------- the minute
    def begin_minute(self, now: int, bar_ts: int, quotes: dict[str, Quote]) -> None:
        self.now, self.bar_ts = now, bar_ts
        self.quotes.update(quotes)
        day = session_day(bar_ts)
        if day != self.session:
            self.session = day
            for name, st in self.state.items():
                st.session_realized = st.tracker.realized
                if st.halt == "session":
                    self._clear_halt(name, "new session")
        if not self.ensure_connected():
            return
        try:
            self.refresh()
            self.check_losses()
        except BrokerDisconnected as e:
            self._lost(str(e))

    def submit_target(self, target: Target) -> None:
        st = self.state[target.strategy]
        if st.target == target:
            return
        st.target = target
        self.journal.record("targets", {"strategy": target.strategy, "contract": target.symbol, "qty": target.qty,
                                        "signal_ts": target.signal_ts, "stop_ticks": target.stop_ticks,
                                        "target_ticks": target.target_ticks, "source": target.source})

    def end_minute(self) -> None:
        if not self.connected:
            return
        try:
            for name in self.state:
                self.act(name)
            if self.reconcile_due or self.last_reconcile is None or \
                    self.now - self.last_reconcile >= self.cfg.risk.reconcile_seconds:
                self.reconcile()
        except BrokerDisconnected as e:
            self._lost(str(e))

    # ---------------------------------------------------------------- orders
    def daily_pnl(self, name: str) -> float:
        st = self.state[name]
        q = self.quotes.get(st.bot.contract)
        open_pnl = st.tracker.unrealized(q.price) if q else 0.0
        return st.tracker.realized - st.session_realized + open_pnl

    def _context(self, name: str) -> RiskContext:
        st = self.state[name]
        gross_others = sum(abs(o.tracker.position + o.working_signed()) for n, o in self.state.items() if n != name)
        return RiskContext(now=self.now, quote=self.quotes.get(st.bot.contract), position=st.tracker.position,
                           working=st.working_signed(), gross_others=gross_others, recent_order_ts=st.sent_ts,
                           halted=st.halt is not None, killed=self.killed)

    def _order_row(self, leg, status: str, reason: str = "", oid: int | None = None) -> None:
        self.journal.record("orders", {"ref": leg.ref, "strategy": leg.strategy, "contract": leg.symbol,
                                       "side": leg.side, "qty": leg.qty, "leg": leg.leg, "limit_price": leg.limit,
                                       "status": status, "reason": reason, "broker_order_id": oid,
                                       "bar_ts": self.bar_ts})

    def act(self, name: str) -> None:
        st = self.state[name]
        if self.killed or st.halt is not None or st.target is None:
            return
        inst = self.cfg.inst(st.bot.contract)
        q = self.quotes.get(st.bot.contract)
        if q is None:
            return
        plan = plan_orders(st.target, st.tracker.position, st.tracker.closed_signal, st.parents(),
                           st.active_children(), q.price, inst)
        for oid in plan.cancel:
            self.broker.cancel(oid)
            st.working = {r: o for r, o in st.working.items() if o.order_id != oid and o.parent_id != oid}
        for leg in plan.legs:
            if leg.ref in self.known_refs:
                continue  # the broker already has it: sent before a disconnect, or filled
            d = self.risk.pre_trade(leg, self._context(name))
            if d.action == "hold":
                if st.last_hold != leg.ref + d.check:
                    st.last_hold = leg.ref + d.check
                    self._order_row(leg, "held", d.detail)
                    self.notifier.send(self.now, "alert", f"{name}: order held, stale data on {leg.symbol} ({d.detail})")
                return
            if d.action in ("reject", "halt"):
                if st.last_hold == leg.ref + d.check:
                    return
                st.last_hold = leg.ref + d.check
                self._order_row(leg, "rejected", f"{d.check}: {d.detail}")
                self.journal.record("risk_events", {"strategy": name, "check_name": d.check, "action": d.action,
                                                    "detail": d.detail, "ts": self.now})
                if d.action == "halt":
                    self.halt(name, "manual", f"{d.check}: {d.detail}")
                return
            st.last_hold = None
            oid = self.broker.place(OrderRequest(leg.ref, leg.symbol, leg.side, leg.qty, leg.limit,
                                                 leg.stop_ticks, leg.target_ticks))
            self.known_refs.add(leg.ref)
            st.sent_ts.append(self.now)
            st.sent_ts[:] = [t for t in st.sent_ts if t > self.now - 60]
            st.working[leg.ref] = BrokerOrder(oid, leg.ref, leg.symbol, leg.side, leg.qty, "mkt", leg.limit, None, True)
            self._order_row(leg, "sent", oid=oid)

    def flatten(self, name: str, leg_name: str) -> None:
        """Cancel the bot's working orders and send a collared order for its whole position."""
        st = self.state[name]
        for o in list(st.working.values()):
            if o.parent_id is None:
                self.broker.cancel(o.order_id)
        for o in list(st.working.values()):
            if o.parent_id is not None and o.active:
                self.broker.cancel(o.order_id)
        st.working = {}
        pos = st.tracker.position
        q = self.quotes.get(st.bot.contract)
        if pos == 0 or q is None:
            return
        inst = self.cfg.inst(st.bot.contract)
        side = -sign(pos)
        ref = make_ref(name, self.bar_ts, leg_name)
        if ref in self.known_refs:
            return
        limit = collar_price(side, q.price, inst)
        oid = self.broker.place(OrderRequest(ref, st.bot.contract, side, abs(pos), limit))
        self.known_refs.add(ref)
        st.working[ref] = BrokerOrder(oid, ref, st.bot.contract, side, abs(pos), "mkt", limit, None, True)
        self.journal.record("orders", {"ref": ref, "strategy": name, "contract": st.bot.contract, "side": side,
                                       "qty": abs(pos), "leg": leg_name, "limit_price": limit, "status": "sent",
                                       "reason": "", "broker_order_id": oid, "bar_ts": self.bar_ts})

    def check_losses(self) -> None:
        daily = {n: self.daily_pnl(n) for n in self.state}
        bots, account = self.risk.loss_breaches(daily)
        if account:
            reason = f"account daily loss limit: {sum(daily.values()):.2f}"
            for n, st in self.state.items():
                if st.halt in (None, "manual"):
                    self.flatten(n, "flatten")
                if st.halt is None:
                    self.halt(n, "session", reason)
            return
        for n in bots:
            if self.state[n].halt is None:
                self.journal.record("risk_events", {"strategy": n, "check_name": "daily_loss", "action": "flatten",
                                                    "detail": f"{daily[n]:.2f}", "ts": self.now})
                self.flatten(n, "flatten")
                self.halt(n, "session", f"daily loss limit: {daily[n]:.2f}")

    # ---------------------------------------------------------------- halts and the kill switch
    def halt(self, name: str, scope: str, reason: str) -> None:
        st = self.state[name]
        st.halt, st.halt_reason = scope, reason
        self.journal.record("halts", {"strategy": name, "scope": scope, "reason": reason, "ts": self.now})
        self.notifier.send(self.now, "alert", f"{name} halted: {reason}")

    def _clear_halt(self, name: str, why: str) -> None:
        st = self.state[name]
        st.halt, st.halt_reason = None, ""
        self.journal.record("halts", {"strategy": name, "scope": "cleared", "reason": why, "ts": self.now})

    def resume(self, name: str) -> tuple[bool, str]:
        """Clear a bot's halt by hand. Refused under the kill switch, and while its contract's
        position still disagrees with the broker: flatten the difference first."""
        st = self.state[name]
        if st.halt == "kill" or self.killed:
            return False, "the kill switch is on"
        if st.bot.contract in self.mismatched:
            return False, f"position on {st.bot.contract} still disagrees with the broker"
        if st.halt in ("manual", "session"):
            self._clear_halt(name, "resumed by hand")
            return True, "resumed"
        return False, "not halted"

    def kill(self, reason: str = "kill switch") -> None:
        self.killed = True
        if self.connected:
            try:
                for n in self.state:
                    self.flatten(n, "kill")
            except BrokerDisconnected as e:
                self._lost(str(e))
        for n, st in self.state.items():
            st.halt, st.halt_reason = "kill", reason
        self.journal.record("halts", {"strategy": "*", "scope": "kill", "reason": reason, "ts": self.now})
        self.notifier.send(self.now, "alert", f"kill switch: {reason}; working orders cancelled, positions flattened")

    # ---------------------------------------------------------------- reconciliation
    def reconcile(self) -> dict[str, tuple[int, int, int]]:
        snap = self.broker.positions()
        ledger: dict[str, int] = defaultdict(int)
        flight: dict[str, int] = defaultdict(int)
        for seq, sym, qty, mine in self.exec_log:
            if not mine:
                continue
            if seq <= snap.as_of_seq:
                ledger[sym] += qty
            else:
                flight[sym] += qty
        contracts = {b.contract for b in self.cfg.bots.values()} | set(snap.positions)
        out = {}
        for sym in sorted(contracts):
            b, led = snap.positions.get(sym, 0), ledger.get(sym, 0)
            ok = b == led
            out[sym] = (b, led, flight.get(sym, 0))
            self.journal.record("reconciliations", {"ts": self.now, "contract": sym, "broker_qty": b,
                                                    "ledger_qty": led, "in_flight": flight.get(sym, 0), "ok": ok})
            if ok:
                self.mismatched.discard(sym)
                continue
            if sym not in self.mismatched:
                self.mismatched.add(sym)
                for n, st in self.state.items():
                    if st.bot.contract == sym and st.halt != "kill":
                        st.halt, st.halt_reason = "manual", f"position mismatch on {sym}"
                        self.journal.record("halts", {"strategy": n, "scope": "manual",
                                                      "reason": f"position mismatch on {sym}: broker {b}, bots {led}",
                                                      "ts": self.now})
                self.notifier.send(self.now, "alert", f"position mismatch on {sym}: broker {b}, bots {led}; "
                                                      f"bots on {sym} halted")
        self.last_reconcile = self.now
        self.reconcile_due = False
        return out

    # ---------------------------------------------------------------- status
    def status(self) -> dict:
        return {
            "connected": self.connected, "killed": self.killed, "now": self.now, "bar_ts": self.bar_ts,
            "exec_seq": self.exec_seq, "last_reconcile": self.last_reconcile,
            "bots": {n: {"contract": st.bot.contract, "position": st.tracker.position,
                         "target": st.target.qty if st.target else None,
                         "signal": st.target.signal_id if st.target else None,
                         "halt": st.halt, "halt_reason": st.halt_reason,
                         "working": sorted(st.working), "daily_pnl": round(self.daily_pnl(n), 2)}
                     for n, st in self.state.items()},
        }
