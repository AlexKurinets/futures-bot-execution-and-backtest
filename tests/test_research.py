"""Frozen parameters, the run-once final period, and the committed results."""
import dataclasses
import json

import pytest

from tradebot import research
from tradebot.orders import Trade
from conftest import ROOT

FROZEN = ROOT / "research" / "frozen-params.json"
LEDGER = ROOT / "research" / "holdout-ledger.jsonl"
REPORT = ROOT / "reports" / "final-12-months.md"


def test_hash_covers_params_costs_and_windows(cfg):
    p = {"index_trend": {"fast": 20, "slow": 60}}
    h = research.params_hash(cfg, p)
    assert h == research.params_hash(cfg, json.loads(json.dumps(p)))
    assert h != research.params_hash(cfg, {"index_trend": {"fast": 30, "slow": 60}})
    mes = dataclasses.replace(cfg.inst("MES"), commission=0.70)
    assert h != research.params_hash(dataclasses.replace(cfg, instruments={**cfg.instruments, "MES": mes}), p)
    lat = {**cfg.depth.latency, "MCL": {**cfg.depth.latency["MCL"], "report": 9.0}}
    assert h != research.params_hash(dataclasses.replace(cfg, depth=dataclasses.replace(cfg.depth, latency=lat)), p)


@pytest.mark.parametrize("train,final,label", [
    (10.0, 6.0, "Kept"), (10.0, 5.0, "Kept"), (10.0, 4.99, "Half size"), (10.0, 0.01, "Half size"),
    (10.0, 0.0, "Switched off"), (10.0, -3.0, "Switched off"), (-2.0, 1.0, "Kept")])
def test_label_rule(train, final, label):
    assert research.label(train, final) == label


def _frozen(tmp_path, cfg, params=None):
    params = params or {n: {} for n in cfg.bots}
    f = {"hash": research.params_hash(cfg, params), "params": params}
    p = tmp_path / "frozen.json"
    p.write_text(json.dumps(f))
    return p, f


def test_holdout_refuses_new_parameters_after_the_final_period_was_seen(tmp_path, cfg):
    frozen, _ = _frozen(tmp_path, cfg)
    ledger = tmp_path / "ledger.jsonl"
    ledger.write_text(json.dumps({"hash": "0" * 64, "result": {}}) + "\n")
    with pytest.raises(research.HoldoutAlreadyUsed):
        research.holdout(cfg, frozen, ledger)


def test_holdout_refuses_an_edited_frozen_file(tmp_path, cfg):
    frozen, f = _frozen(tmp_path, cfg)
    f["params"]["index_trend"] = {"fast": 99}
    frozen.write_text(json.dumps(f))
    with pytest.raises(research.HoldoutMismatch):
        research.holdout(cfg, frozen, tmp_path / "ledger.jsonl")


def test_holdout_records_once_then_must_reproduce(tmp_path, cfg, monkeypatch):
    frozen, f = _frozen(tmp_path, cfg)
    ledger = tmp_path / "ledger.jsonl"
    result = {"hash": f["hash"], "bots": {"index_trend": {"suggested": "Kept"}}}
    monkeypatch.setattr(research, "run_final", lambda *a, **k: result)
    assert research.holdout(cfg, frozen, ledger)[1] is True
    assert research.holdout(cfg, frozen, ledger)[1] is False
    assert len(research.read_ledger(ledger)) == 1
    monkeypatch.setattr(research, "run_final", lambda *a, **k: {**result, "bots": {}})
    with pytest.raises(research.HoldoutMismatch):
        research.holdout(cfg, frozen, ledger)


def test_selection_takes_the_best_training_total_and_folds_only_look_back(cfg, monkeypatch):
    q = research.quarter_starts(research.parse_day("2024-06-01"))

    def trades(nets_by_quarter):
        out = []
        for qs, nets in zip(q, nets_by_quarter):
            out += [Trade("gold_breakout", 1, 1, qs + 100 + i, qs + 200 + i, 0, 0, 0, n) for i, n in enumerate(nets)]
        return out

    a = trades([[5.0] * 40, [5.0] * 40, [-10.0] * 40, [-10.0] * 40])  # total -400, good early
    b = trades([[1.0] * 40, [1.0] * 40, [1.0] * 40, [1.0] * 40])     # total 160
    fake = [("gold_breakout", {"channel": 30}, a), ("gold_breakout", {"channel": 60}, b)]
    monkeypatch.setattr(research, "_pool_map", lambda fn, jobs, workers: fake)
    frozen = research.walkforward(cfg, bots=["gold_breakout"])
    assert frozen["params"]["gold_breakout"] == {"channel": 60}
    folds = frozen["walk_forward"]["gold_breakout"]["folds"]
    assert folds[1]["params"] == {"channel": 30}       # judged on Q1 only, where 30 looked better
    assert folds[2]["params"] == {"channel": 30}       # Q1 and Q2
    assert folds[3]["params"] == {"channel": 60}       # Q1 to Q3: 30's losses in Q3 now count


def test_committed_results_agree_with_each_other(cfg):
    frozen = json.loads(FROZEN.read_text())
    assert frozen["hash"] == research.params_hash(cfg, frozen["params"])
    (entry,) = research.read_ledger(LEDGER)
    assert entry["hash"] == frozen["hash"]
    labels = {n: r["suggested"] for n, r in entry["result"]["bots"].items()}
    assert sorted(labels.values()).count("Kept") == 3
    assert list(labels.values()).count("Half size") == 1
    assert list(labels.values()).count("Switched off") == 3
    report = REPORT.read_text()
    assert frozen["hash"][:16] in report
    for name, lab in labels.items():
        assert f"| {name} |" in report and lab in report
