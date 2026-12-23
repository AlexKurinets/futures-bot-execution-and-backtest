"""Command line: research, the service controls and the servers.

  tradebot seed                         write synthetic bars to data/bars
  tradebot backtest BOT [--start --end] [--params JSON]
  tradebot walkforward                  choose and freeze parameters on the training years
  tradebot holdout                      run the final 12 months once with the frozen parameters
  tradebot record-sessions              rebuild tests/fixtures/sessions
  tradebot init-db                      create the tables
  tradebot status | kill | halt BOT | resume BOT   talk to the running execution service
  tradebot serve simbroker|execution|webhook [--port N]
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from . import research, synthetic
from .bars import parse_day
from .config import DATA_DIR, REPORTS_DIR, RESEARCH_DIR, ROOT, frozen_path, load_config


def _print(obj) -> None:
    print(json.dumps(obj, indent=2, sort_keys=True))


def cmd_seed(a) -> int:
    counts = synthetic.write_all(Path(a.out))
    print(f"wrote {sum(counts.values()):,} bars to {a.out}: " + ", ".join(f"{s} {n:,}" for s, n in counts.items()))
    return 0


def cmd_backtest(a) -> int:
    from .backtest import run
    cfg = load_config(frozen=frozen_path() if a.frozen else None)
    bot = cfg.bots[a.bot]
    if a.params:
        bot = bot.with_params(json.loads(a.params))
    bars = synthetic.load(bot.contract, Path(a.data))
    start = parse_day(a.start) if a.start else None
    end = parse_day(a.end) + 86400 if a.end else None
    res = run(bot, cfg.inst(bot.contract), bars.between(start, end), depth=cfg.depth)
    _print({"bot": bot.name, "params": bot.params, **res.stats().as_dict()})
    return 0


def cmd_walkforward(a) -> int:
    cfg = load_config()
    frozen = research.walkforward(cfg, Path(a.data), workers=a.workers)
    path = research.write_frozen(frozen, Path(a.out))
    print(f"froze parameters to {path} (hash {frozen['hash'][:16]})")
    for n, p in frozen["params"].items():
        t = frozen["train_stats"][n]
        print(f"  {n:22s} {json.dumps(p, sort_keys=True):60s} training net/trade {t['net_usd_per_trade']:8.2f} "
              f"over {t['trades']} trades")
    return 0


def cmd_holdout(a) -> int:
    cfg = load_config()
    try:
        result, first = research.holdout(cfg, Path(a.frozen), Path(a.ledger), Path(a.data), workers=a.workers)
    except research.HoldoutAlreadyUsed as e:
        print(f"refused: {e}", file=sys.stderr)
        return 2
    except research.HoldoutMismatch as e:
        print(f"failed: {e}", file=sys.stderr)
        return 3
    frozen = json.loads(Path(a.frozen).read_text())
    path = research.write_report(cfg, frozen, result, Path(a.report))
    print(("first run, recorded in " + a.ledger) if first else "reproduced the recorded run exactly")
    for n, r in result["bots"].items():
        f = r["final"]
        print(f"  {n:22s} final trades {f['trades']:5d}  net/trade {f['net_usd_per_trade']:8.2f}  "
              f"t {f['t_stat']:6.2f}  {r['suggested']}")
    print(f"report: {path}")
    return 0


def cmd_record(a) -> int:
    from .sessions import record
    paths = record(load_config(), Path(a.out))
    print(f"wrote {len(paths)} sessions to {a.out}")
    return 0


def cmd_init_db(a) -> int:
    from .db import apply_schema, connect
    conn = connect()
    apply_schema(conn)
    print("schema applied")
    return 0


def _exec_url() -> str:
    return os.environ.get("EXEC_URL", "http://localhost:8371")


def cmd_status(a) -> int:
    import httpx
    _print(httpx.get(_exec_url() + "/status", timeout=5).json())
    return 0


def cmd_kill(a) -> int:
    import httpx
    r = httpx.post(_exec_url() + "/kill", params={"reason": a.reason}, timeout=5)
    r.raise_for_status()
    print("kill switch on: working orders cancelled, flatten orders sent, every bot halted")
    return 0


def cmd_halt(a) -> int:
    import httpx
    r = httpx.post(_exec_url() + f"/halt/{a.bot}", params={"reason": a.reason}, timeout=5)
    print(json.dumps(r.json()))
    return 0 if r.status_code == 200 else 1


def cmd_resume(a) -> int:
    import httpx
    r = httpx.post(_exec_url() + f"/resume/{a.bot}", timeout=5)
    body = r.json()
    print(json.dumps(body))
    return 0 if r.status_code == 200 and body.get("resumed") else 1


def cmd_serve(a) -> int:
    import uvicorn
    target = {"simbroker": "tradebot.apps.simbroker:app_from_env",
              "execution": "tradebot.apps.execution:app_from_env",
              "webhook": "tradebot.apps.webhook:app_from_env"}[a.service]
    uvicorn.run(target, factory=True, host="0.0.0.0", port=a.port, log_level="info")
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="tradebot", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    data = str(DATA_DIR / "bars")

    s = sub.add_parser("seed", help="write synthetic bars")
    s.add_argument("--out", default=data)
    s.set_defaults(fn=cmd_seed)

    s = sub.add_parser("backtest", help="backtest one bot")
    s.add_argument("bot")
    s.add_argument("--start")
    s.add_argument("--end")
    s.add_argument("--params", help="JSON object overriding the bot's params")
    s.add_argument("--frozen", action="store_true", help="use research/frozen-params.json")
    s.add_argument("--data", default=data)
    s.set_defaults(fn=cmd_backtest)

    s = sub.add_parser("walkforward", help="choose and freeze parameters on the training years")
    s.add_argument("--data", default=data)
    s.add_argument("--out", default=str(RESEARCH_DIR / "frozen-params.json"))
    s.add_argument("--workers", type=int, default=None)
    s.set_defaults(fn=cmd_walkforward)

    s = sub.add_parser("holdout", help="run the final 12 months once")
    s.add_argument("--data", default=data)
    s.add_argument("--frozen", default=str(RESEARCH_DIR / "frozen-params.json"))
    s.add_argument("--ledger", default=str(RESEARCH_DIR / "holdout-ledger.jsonl"))
    s.add_argument("--report", default=str(REPORTS_DIR / "final-12-months.md"))
    s.add_argument("--workers", type=int, default=None)
    s.set_defaults(fn=cmd_holdout)

    s = sub.add_parser("record-sessions", help="rebuild the recorded replay sessions")
    s.add_argument("--out", default=str(ROOT / "tests" / "fixtures" / "sessions"))
    s.set_defaults(fn=cmd_record)

    s = sub.add_parser("init-db", help="create the tables")
    s.set_defaults(fn=cmd_init_db)

    s = sub.add_parser("status", help="execution service status")
    s.set_defaults(fn=cmd_status)
    s = sub.add_parser("kill", help="kill switch: cancel, flatten, halt everything")
    s.add_argument("--reason", default="kill switch from the command line")
    s.set_defaults(fn=cmd_kill)
    s = sub.add_parser("halt", help="halt one bot: it keeps its position and resting stop, sends nothing new")
    s.add_argument("bot")
    s.add_argument("--reason", default="halted by hand")
    s.set_defaults(fn=cmd_halt)
    s = sub.add_parser("resume", help="clear a bot's halt")
    s.add_argument("bot")
    s.set_defaults(fn=cmd_resume)

    s = sub.add_parser("serve", help="run a service")
    s.add_argument("service", choices=["simbroker", "execution", "webhook"])
    s.add_argument("--port", type=int, default=8000)
    s.set_defaults(fn=cmd_serve)

    a = p.parse_args(argv)
    return a.fn(a)


if __name__ == "__main__":
    sys.exit(main())
