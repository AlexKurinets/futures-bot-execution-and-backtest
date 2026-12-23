import shutil

import pytest
import yaml

from tradebot.config import CONFIG_DIR, load_config
from tradebot.tags import child_ref, make_ref, parse_ref
from helpers import ts


def test_ref_round_trip():
    ref = make_ref("index_trend", ts(1), "entry")
    assert ref == "index_trend|20250304T1431Z|entry"
    assert parse_ref(ref) == ("index_trend", "20250304T1431Z", "entry")


def test_child_refs_share_the_signal():
    parent = make_ref("gold_breakout", ts(30), "entry")
    assert child_ref(parent, "stop") == "gold_breakout|20250304T1500Z|stop"
    assert child_ref(parent, "tp") == "gold_breakout|20250304T1500Z|tp"


@pytest.mark.parametrize("ref", ["", None, "manual", "a|b", "a|b|c|d", "x|20250304T1431Z|buy"])
def test_foreign_or_missing_refs_are_not_ours(ref):
    assert parse_ref(ref) is None


def test_same_target_same_ref():
    assert make_ref("pine_trend", ts(5), "entry") == make_ref("pine_trend", ts(5), "entry")


def test_bad_names_and_legs_rejected():
    with pytest.raises(ValueError):
        make_ref("a|b", ts(0), "entry")
    with pytest.raises(ValueError):
        make_ref("index_trend", ts(0), "buy")


def test_seven_bots_five_python_two_webhook(cfg):
    sources = [b.source for b in cfg.bots.values()]
    assert len(cfg.bots) == 7
    assert sources.count("python") == 5 and sources.count("webhook") == 2


def test_size_above_cap_is_refused(tmp_path):
    src = yaml.safe_load((CONFIG_DIR / "bots.yaml").read_text())
    src["bots"]["index_trend"]["size"] = 3
    (tmp_path / "bots.yaml").write_text(yaml.safe_dump(src))
    shutil.copy(CONFIG_DIR / "instruments.yaml", tmp_path / "instruments.yaml")
    with pytest.raises(ValueError, match="size"):
        load_config(tmp_path)


def test_cost_model_matches_the_production_figures(cfg):
    # one tick a side on the index micros, two on crude; collars at 20 ticks
    assert cfg.inst("MES").slippage_ticks == cfg.inst("MNQ").slippage_ticks == 1
    assert cfg.inst("MCL").slippage_ticks == 2
    assert {i.collar_ticks for i in cfg.instruments.values()} == {20}
    assert cfg.risk.reconcile_seconds == 60 and cfg.risk.order_rate_per_minute == 5
    assert cfg.risk.stale_data_seconds == 5 and cfg.risk.disconnect_alert_seconds == 30


def test_with_params_overlays_without_mutating(cfg):
    base = cfg.bots["index_trend"]
    b = base.with_params({"fast": 30})
    assert b.params["fast"] == 30 and b.params["slow"] == base.params["slow"]
    assert base.params["fast"] != 30
