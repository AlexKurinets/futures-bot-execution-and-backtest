"""The TradingView webhook gateway."""
import json

import pytest
from fastapi.testclient import TestClient

from tradebot.apps.webhook import MemoryAlertStore, create_app
from helpers import ts

SECRET = "test-secret-not-real"


@pytest.fixture
def gw(cfg):
    store = MemoryAlertStore()
    return TestClient(create_app(cfg, store, SECRET)), store


def alert(**kw):
    body = {"secret": SECRET, "alert_id": "pine_trend-1741098660000-1", "strategy": "pine_trend", "symbol": "MNQ",
            "target": 1, "bar_time": ts(1) * 1000, "bar_close": True}
    body.update(kw)
    return body


def test_bar_close_alert_becomes_a_target(gw, cfg):
    client, store = gw
    r = client.post("/tradingview/alert", json=alert())
    assert r.status_code == 200 and r.json()["status"] == "accepted"
    (t,) = store.targets
    bot = cfg.bots["pine_trend"]
    assert (t.strategy, t.symbol, t.qty, t.signal_ts, t.source) == ("pine_trend", "MNQ", bot.size, ts(1), "webhook")
    assert (t.stop_ticks, t.target_ticks) == (bot.stop_ticks, bot.target_ticks)
    assert "secret" not in store.alerts[alert()["alert_id"]]


def test_repeated_alert_id_changes_nothing(gw):
    client, store = gw
    client.post("/tradingview/alert", json=alert())
    r = client.post("/tradingview/alert", json=alert())
    assert r.status_code == 200 and r.json()["status"] == "duplicate"
    assert len(store.targets) == 1


def test_tradingview_plain_text_json_is_accepted(gw):
    client, store = gw
    r = client.post("/tradingview/alert", content=json.dumps(alert()), headers={"content-type": "text/plain"})
    assert r.status_code == 200 and len(store.targets) == 1


@pytest.mark.parametrize("change,status,why", [
    ({"secret": "wrong"}, 401, "bad secret"),
    ({"secret": None}, 401, "bad secret"),
    ({"bar_close": False}, 422, "intrabar"),
    ({"bar_close": None}, 422, "intrabar"),
    ({"strategy": "index_trend", "symbol": "MES"}, 422, "unknown webhook strategy"),
    ({"strategy": "nope"}, 422, "unknown webhook strategy"),
    ({"symbol": "MES"}, 422, "trades MNQ"),
    ({"target": 2}, 422, "target must be"),
    ({"target": True}, 422, "target must be"),
    ({"bar_time": ts(1) * 1000 + 1500}, 422, "bar_time"),
    ({"alert_id": ""}, 422, "alert_id"),
])
def test_refused_alerts_place_nothing(gw, change, status, why):
    client, store = gw
    r = client.post("/tradingview/alert", json=alert(**change))
    assert r.status_code == status and why in r.json()["detail"]
    assert store.targets == [] and store.alerts == {}


def test_body_that_is_not_json(gw):
    client, store = gw
    assert client.post("/tradingview/alert", content="buy now").status_code == 422


def test_refuses_to_start_without_a_secret(cfg):
    with pytest.raises(ValueError, match="TV_WEBHOOK_SECRET"):
        create_app(cfg, MemoryAlertStore(), "")


def test_flat_alert_targets_zero(gw):
    client, store = gw
    client.post("/tradingview/alert", json=alert(target=0, alert_id="x-0"))
    assert store.targets[0].qty == 0
