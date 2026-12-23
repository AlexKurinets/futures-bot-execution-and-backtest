"""Recorded gateway sessions and their replay.

A session is 150 minutes of bars for the contracts involved, the targets the bots
produced, and the gateway events that hit the service: restarts, lost order
acknowledgements and trades placed by hand. ``record`` builds 30 of them from the
synthetic final year, 12 with disconnects, and stores the orders the execution service
sent as the expected result. ``replay`` feeds a session back through a fresh service and
returns what it sent, so a change to the execution layer that sends different orders, or
the same order twice, fails the replay test.
"""
from __future__ import annotations

import json
import random
from pathlib import Path

from . import synthetic
from .bars import SESSION_BARS, Bar, parse_day
from .broker.sim import SimBroker
from .config import Config
from .execution import ExecutionService
from .orders import Target
from .strategies import build

MINUTES = 150
N_SESSIONS = 30
DISCONNECT_SESSIONS = 12


def _session_specs(cfg: Config) -> list[dict]:
    rng = random.Random(7)
    names = list(cfg.bots)
    days = synthetic.trading_days(cfg.holdout.final_start, cfg.holdout.final_end)
    with_disconnects = set(rng.sample(range(N_SESSIONS), DISCONNECT_SESSIONS))
    manual = set(rng.sample(sorted(set(range(N_SESSIONS)) - with_disconnects), 3))
    specs = []
    for i in range(N_SESSIONS):
        bots = sorted(rng.sample(names, 3))
        specs.append({"id": f"session-{i + 1:02d}", "day": days[(i * 8 + 3) % len(days)].isoformat(), "bots": bots,
                      "disconnects": i in with_disconnects, "manual": i in manual,
                      "start_minute": rng.choice([0, 60, 120, 200])})
    return specs


def _events(spec: dict, cfg: Config, cols: dict[str, list[Bar]], rng: random.Random) -> list[dict]:
    events = []
    strategies = {n: build(cfg.bots[n], cfg.inst(cfg.bots[n].contract)) for n in spec["bots"]}
    prev = {n: 0 for n in spec["bots"]}
    change_minutes = []
    for k in range(MINUTES):
        for n, s in strategies.items():
            b = cfg.bots[n]
            side = s.on_bar(cols[b.contract][k])
            if side != prev[n]:
                prev[n] = side
                events.append({"minute": k, "type": "target", "strategy": n, "qty": side * b.size,
                               "signal_ts": cols[b.contract][k].ts})
                change_minutes.append(k)
    if spec["disconnects"]:
        # disconnect right after target changes, never in the last 10 minutes, so every session
        # ends connected and the service has read back the final fills
        candidates = [k for k in change_minutes if k <= MINUTES - 10] or [40]
        picks = sorted(set(rng.sample(candidates, min(3, len(candidates)))))
        for j, k in enumerate(picks):
            if j % 2 == 0:
                events.append({"minute": k, "type": "drop_ack"})
                events.append({"minute": min(k + 1, MINUTES - 1), "type": "restart", "down_steps": rng.randint(1, 3)})
            else:
                events.append({"minute": min(k + 1, MINUTES - 1), "type": "restart", "down_steps": rng.randint(1, 3)})
    if spec["manual"]:
        sym = cfg.bots[spec["bots"][0]].contract
        events.append({"minute": rng.randint(30, MINUTES - 30), "type": "manual_trade", "symbol": sym,
                       "qty": rng.choice([-1, 1])})
    order = {"restart": 0, "manual_trade": 1, "drop_ack": 2, "target": 3}
    return sorted(events, key=lambda e: (e["minute"], order[e["type"]], e.get("strategy", "")))


def replay(cfg: Config, session: dict) -> dict:
    syms = session["symbols"]
    bars = {s: [Bar(s, *row) for row in session["bars"][s]] for s in syms}
    sim = SimBroker(cfg.instruments, cfg.depth)
    svc = ExecutionService(cfg, sim)
    by_minute: dict[int, list[dict]] = {}
    for e in session["events"]:
        by_minute.setdefault(e["minute"], []).append(e)
    for k in range(len(bars[syms[0]])):
        minute = [bars[s][k] for s in syms]
        sim.step(minute)
        targets = []
        for e in by_minute.get(k, ()):
            if e["type"] == "restart":
                sim.restart(e["down_steps"])
            elif e["type"] == "manual_trade":
                sim.manual_trade(e["symbol"], e["qty"])
            elif e["type"] == "drop_ack":
                sim.drop_next_ack()
            elif e["type"] == "target":
                b = cfg.bots[e["strategy"]]
                targets.append(Target(e["strategy"], b.contract, e["qty"], e["signal_ts"], b.stop_ticks, b.target_ticks))
        svc.begin_minute(max(b.end for b in minute), minute[0].ts, sim.quotes())
        for t in targets:
            svc.submit_target(t)
        svc.end_minute()
    sent = [[r["bar_ts"], r["ref"], r["side"], r["qty"], r["leg"], r["limit_price"]]
            for r in svc.journal["orders"] if r["status"] == "sent"]
    return {"orders": sent, "placed_refs": [r.ref for r in sim.placed],
            "broker_positions": sim.true_positions(),
            "bot_positions": {n: st.tracker.position for n, st in svc.state.items() if st.tracker.position},
            "halted": sorted(n for n, st in svc.state.items() if st.halt),
            "connected_at_end": svc.connected,
            "disconnects": sum(1 for r in svc.journal["connection"] if r["event"] == "disconnected")}


def record(cfg: Config, out_dir: Path) -> list[Path]:
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    data = {s: synthetic.generate(s) for s in synthetic.SYMBOLS}
    rng = random.Random(11)
    paths = []
    for spec in _session_specs(cfg):
        syms = sorted({cfg.bots[n].contract for n in spec["bots"]})
        start = parse_day(spec["day"])
        cols = {}
        for s in syms:
            day = data[s].between(start, start + 86400)
            lo = spec["start_minute"]
            cols[s] = list(day.between_rows(lo, min(lo + MINUTES, SESSION_BARS)))
        events = _events(spec, cfg, cols, rng)
        session = {"id": spec["id"], "day": spec["day"], "bots": spec["bots"], "symbols": syms,
                   "has_disconnects": spec["disconnects"], "has_manual_trade": spec["manual"],
                   "bars": {s: [[b.ts, b.open, b.high, b.low, b.close, b.volume, b.spread, b.size] for b in cols[s]]
                            for s in syms},
                   "events": events}
        session["expected"] = replay(cfg, session)
        p = out_dir / f"{spec['id']}.json"
        p.write_text(json.dumps(session, separators=(",", ":")) + "\n")
        paths.append(p)
    return paths


def load_sessions(dir_: Path) -> list[dict]:
    return [json.loads(p.read_text()) for p in sorted(Path(dir_).glob("session-*.json"))]
