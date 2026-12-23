"""Walk-forward selection, frozen parameters and the run-once final period.

1. ``walkforward``: for every bot, run every grid point over the training years only.
   The frozen choice is the grid point with the highest total net P&L over the whole
   training span (at least MIN_TRADES trades). An anchored walk-forward over the four
   quarters of the last training year is reported alongside it: for each quarter, the
   point picked on all data before that quarter, scored on that quarter.
2. The chosen parameters are written to research/frozen-params.json with a SHA-256 hash
   of the parameters, the fill model (depth.yaml, commissions, collars) and the date windows.
3. ``holdout``: run the frozen parameters over the final 12 months. The first run is
   appended to research/holdout-ledger.jsonl. A later run with the same hash must
   reproduce that result exactly; a run with a different hash is refused, because the
   final period has already been looked at.
"""
from __future__ import annotations

import hashlib
import itertools
import json
import os
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from . import synthetic
from .backtest import run, stats
from .bars import parse_day
from .config import DATA_DIR, REPORTS_DIR, RESEARCH_DIR, Config, load_config

MIN_TRADES = 100
HALF_SIZE_BELOW = 0.5   # final-period profit per trade under half of training's: half size


class HoldoutAlreadyUsed(RuntimeError):
    pass


class HoldoutMismatch(RuntimeError):
    pass


def combos(grid: dict) -> list[dict]:
    keys = sorted(grid)
    return [dict(zip(keys, vals)) for vals in itertools.product(*[grid[k] for k in keys])]


def _window(cfg: Config) -> tuple[int, int, int, int]:
    h = cfg.holdout
    return (parse_day(h.train_start), parse_day(h.train_end) + 86400,
            parse_day(h.final_start), parse_day(h.final_end) + 86400)


def _run_combo(args) -> tuple[str, dict, list]:
    bot_name, params, data_dir, config_dir, start, end = args
    cfg = load_config(Path(config_dir) if config_dir else None)
    bot = cfg.bots[bot_name].with_params(params)
    bars = synthetic.load(bot.contract, Path(data_dir)).between(start, end)
    res = run(bot, cfg.inst(bot.contract), bars, depth=cfg.depth)
    return bot_name, params, res.trades


def _pool_map(fn, jobs, workers):
    if workers <= 1:
        return [fn(j) for j in jobs]
    with ProcessPoolExecutor(max_workers=workers) as ex:
        return list(ex.map(fn, jobs))


def params_hash(cfg: Config, params: dict) -> str:
    costs = {"instruments": {s: {"commission": i.commission, "collar_ticks": i.collar_ticks}
                             for s, i in sorted(cfg.instruments.items())},
             "fills": cfg.depth.as_dict()}
    h = cfg.holdout
    blob = json.dumps({"params": params, "costs": costs,
                       "windows": [h.train_start, h.train_end, h.final_start, h.final_end]},
                      sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(blob.encode()).hexdigest()


def quarter_starts(year_start: int) -> list[int]:
    y = datetime.fromtimestamp(year_start, timezone.utc).year
    return [int(datetime(y, m, 1, tzinfo=timezone.utc).timestamp()) for m in (1, 4, 7, 10)]


@dataclass
class Selection:
    bot: str
    params: dict
    train: dict
    walk_forward: dict
    folds: list


def walkforward(cfg: Config | None = None, data_dir: Path = DATA_DIR / "bars", config_dir: Path | None = None,
                workers: int | None = None, bots: list[str] | None = None) -> dict:
    cfg = cfg or load_config(config_dir)
    tr_start, tr_end, _, _ = _window(cfg)
    names = bots or list(cfg.bots)
    jobs = [(n, c, str(data_dir), str(config_dir) if config_dir else None, tr_start, tr_end)
            for n in names for c in combos(cfg.bots[n].grid)]
    workers = workers if workers is not None else min(4, os.cpu_count() or 1)
    results = _pool_map(_run_combo, jobs, workers)
    by_bot: dict[str, list[tuple[dict, list]]] = {}
    for name, params, trades in results:
        by_bot.setdefault(name, []).append((params, trades))

    last_year = quarter_starts(tr_end - 86400)
    selections = {}
    for name in names:
        runs = by_bot[name]

        def best(upto: int | None):
            scored = []
            for params, trades in runs:
                sub = [t for t in trades if upto is None or t.entry_ts < upto]
                if len(sub) >= MIN_TRADES or upto is not None:
                    scored.append((sum(t.net_usd for t in sub), json.dumps(params, sort_keys=True), params, trades))
            scored.sort(key=lambda s: (-s[0], s[1]))
            return scored[0]

        _, _, chosen, chosen_trades = best(None)
        oos, folds = [], []
        for i, qs in enumerate(last_year):
            qe = last_year[i + 1] if i + 1 < len(last_year) else tr_end
            _, _, p, trades = best(qs)
            fold_trades = [t for t in trades if qs <= t.entry_ts < qe]
            oos.extend(fold_trades)
            folds.append({"quarter": f"Q{i + 1}", "params": p, **stats(fold_trades).as_dict()})
        selections[name] = Selection(name, chosen, stats(chosen_trades).as_dict(), stats(oos).as_dict(), folds)

    params = {n: s.params for n, s in selections.items()}
    frozen = {
        "hash": params_hash(cfg, params),
        "selection": f"highest total net P&L over the training span, at least {MIN_TRADES} trades",
        "train": [cfg.holdout.train_start, cfg.holdout.train_end],
        "params": params,
        "train_stats": {n: s.train for n, s in selections.items()},
        "walk_forward": {n: {"oos": s.walk_forward, "folds": s.folds} for n, s in selections.items()},
    }
    return frozen


def write_frozen(frozen: dict, path: Path = RESEARCH_DIR / "frozen-params.json") -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(frozen, indent=2, sort_keys=True) + "\n")
    return path


def label(train_net: float, final_net: float) -> str:
    if final_net <= 0:
        return "Switched off"
    if train_net > 0 and final_net < HALF_SIZE_BELOW * train_net:
        return "Half size"
    return "Kept"


def run_final(cfg: Config, frozen: dict, data_dir: Path = DATA_DIR / "bars",
              config_dir: Path | None = None, workers: int | None = None) -> dict:
    tr_start, tr_end, fi_start, fi_end = _window(cfg)
    jobs = []
    for name in cfg.bots:
        p = frozen["params"][name]
        jobs.append((name, p, str(data_dir), str(config_dir) if config_dir else None, tr_start, tr_end))
        jobs.append((name, p, str(data_dir), str(config_dir) if config_dir else None, fi_start, fi_end))
    workers = workers if workers is not None else min(4, os.cpu_count() or 1)
    out = _pool_map(_run_combo, jobs, workers)
    rows = {}
    for i, name in enumerate(cfg.bots):
        tr = stats(out[2 * i][2]).as_dict()
        fi = stats(out[2 * i + 1][2]).as_dict()
        rows[name] = {"contract": cfg.bots[name].contract, "params": frozen["params"][name], "train": tr,
                      "final": fi, "suggested": label(tr["net_usd_per_trade"], fi["net_usd_per_trade"])}
    return {"hash": frozen["hash"], "final": [cfg.holdout.final_start, cfg.holdout.final_end], "bots": rows}


def read_ledger(path: Path) -> list[dict]:
    path = Path(path)
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def holdout(cfg: Config | None = None, frozen_file: Path = RESEARCH_DIR / "frozen-params.json",
            ledger: Path = RESEARCH_DIR / "holdout-ledger.jsonl", data_dir: Path = DATA_DIR / "bars",
            config_dir: Path | None = None, workers: int | None = None) -> tuple[dict, bool]:
    """Run the final period once. Returns (result, first_run)."""
    cfg = cfg or load_config(config_dir)
    frozen = json.loads(Path(frozen_file).read_text())
    expected = params_hash(cfg, frozen["params"])
    if frozen["hash"] != expected:
        raise HoldoutMismatch("frozen-params.json was edited after freezing: its hash no longer matches "
                              "its parameters, costs and windows")
    entries = read_ledger(ledger)
    others = [e for e in entries if e["hash"] != frozen["hash"]]
    if others:
        raise HoldoutAlreadyUsed(
            f"the final period was already run with parameters {others[0]['hash'][:12]}; running it again "
            "with different parameters would tune them to the final period. Keep the recorded result, or "
            "set aside a new untouched period.")
    result = run_final(cfg, frozen, data_dir, config_dir, workers)
    same = [e for e in entries if e["hash"] == frozen["hash"]]
    if same:
        if same[0]["result"] != result:
            raise HoldoutMismatch("same frozen parameters, different result: the data, the fill model or the "
                                  "code changed since the recorded run")
        return result, False
    Path(ledger).parent.mkdir(parents=True, exist_ok=True)
    with Path(ledger).open("a") as f:
        f.write(json.dumps({"hash": frozen["hash"], "run_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                            "result": result}, sort_keys=True) + "\n")
    return result, True


def _money(x: float) -> str:
    return f"-${abs(x):,.2f}" if x < 0 else f"${x:,.2f}"


def report_markdown(cfg: Config, frozen: dict, result: dict) -> str:
    h = cfg.holdout
    lines = [
        "# Final 12 months, run once",
        "",
        f"Frozen parameters: `research/frozen-params.json`, hash `{frozen['hash'][:16]}`. Chosen on "
        f"{h.train_start} to {h.train_end}; the final period {h.final_start} to {h.final_end} was run once with "
        "them and recorded in `research/holdout-ledger.jsonl`. Synthetic data from `tradebot seed`.",
        "",
        "Edge is ticks per contract per trade before trading costs. Cost per side is what the depth replay charged "
        "each fill on average, in ticks against the bar's open or the stop price: the spread crossed, any levels "
        "walked and the latency move (config/depth.yaml); targets fill at their price. Net is USD per trade after "
        "those costs and commission, for the bot's full size. t is the mean net per trade over its standard error.",
        "",
        "| Bot | Contract | Frozen parameters | Training net/trade | Final trades | Final edge (ticks) | "
        "Cost per side (ticks) | Final net/trade | Final net | t | Suggested |",
        "|---|---|---|---:|---:|---:|---:|---:|---:|---:|---|",
    ]
    for name, r in result["bots"].items():
        p = ", ".join(f"{k}={v}" for k, v in sorted(r["params"].items()))
        f, t = r["final"], r["train"]
        cost = (f["edge_ticks_per_trade"] - f["gross_ticks_per_trade"]) / 2
        lines.append(f"| {name} | {r['contract']} | {p} | {_money(t['net_usd_per_trade'])} | {f['trades']} | "
                     f"{f['edge_ticks_per_trade']:.2f} | {cost:.2f} | {_money(f['net_usd_per_trade'])} | "
                     f"{_money(f['net_usd_total'])} | {f['t_stat']:.2f} | {r['suggested']} |")
    kept = sum(r["suggested"] == "Kept" for r in result["bots"].values())
    half = sum(r["suggested"] == "Half size" for r in result["bots"].values())
    off = sum(r["suggested"] == "Switched off" for r in result["bots"].values())
    lines += [
        "",
        f"Suggested: {kept} kept, {half} half size, {off} switched off. The rule: switched off if the final "
        "period lost money after costs; half size if it made money but less than half of its training profit "
        "per trade; kept otherwise. It is a suggestion for the people who own the capital, not an automatic "
        "switch.",
        "",
        "## Walk-forward inside the training span",
        "",
        "For each quarter of the last training year, the grid point picked on everything before that quarter, "
        "scored on that quarter. It checks the selection procedure, not the final parameters.",
        "",
        "| Bot | Out-of-sample trades | Net/trade | t | Picks by quarter |",
        "|---|---:|---:|---:|---|",
    ]
    for name in cfg.bots:
        wf = frozen["walk_forward"][name]
        o = wf["oos"]
        picks = "; ".join(f"{q['quarter']}: " + ", ".join(f"{k}={v}" for k, v in sorted(q["params"].items()))
                          for q in wf["folds"])
        lines.append(f"| {name} | {o['trades']} | {_money(o['net_usd_per_trade'])} | {o['t_stat']:.2f} | {picks} |")
    return "\n".join(lines) + "\n"


def write_report(cfg: Config, frozen: dict, result: dict, path: Path = REPORTS_DIR / "final-12-months.md") -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(report_markdown(cfg, frozen, result))
    return path
