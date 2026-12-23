"""The simulated gateway over HTTP, and the execution service process around the live loop."""
import pytest
from fastapi.testclient import TestClient

from tradebot import synthetic
from tradebot.apps import execution as exec_app
from tradebot.apps import simbroker
from tradebot.bars import SESSION_BARS
from tradebot.broker import BrokerDisconnected, OrderRequest, SimBroker
from tradebot.broker.http import HttpBroker
from tradebot.execution import ExecutionService
from tradebot.live import LiveLoop

MINUTES = 120


@pytest.fixture(scope="module")
def minutes():
    day = synthetic.trading_days().index(synthetic.trading_days("2025-03-04", "2025-03-04")[0])
    cols = {s: list(synthetic.generate(s).between_rows(day * SESSION_BARS, day * SESSION_BARS + MINUTES))
            for s in synthetic.SYMBOLS}
    return [[cols[s][i] for s in synthetic.SYMBOLS] for i in range(MINUTES)]


@pytest.fixture
def gateway(cfg, minutes):
    app = simbroker.create_app(cfg, minutes)
    client = TestClient(app)
    return client, HttpBroker("http://testserver", client=client)


def test_http_broker_round_trip(gateway):
    client, broker = gateway
    with pytest.raises(BrokerDisconnected):
        broker.open_orders()                                     # not connected yet
    broker.connect()
    client.post("/admin/step")
    q = broker.quotes()["MES"]
    oid = broker.place(OrderRequest("index_trend|20250304T1430Z|entry", "MES", 1, 2, q.price + 5.0, 400, 400))
    assert [o.order_id for o in broker.open_orders()][0] == oid
    client.post("/admin/step")
    (e,) = broker.executions()
    assert e.ref.endswith("|entry") and e.qty == 2
    assert broker.positions().positions == {}                    # one step behind the execution
    client.post("/admin/step")
    assert broker.positions().positions == {"MES": 2}
    client.post("/admin/restart", params={"down_steps": 1})
    with pytest.raises(BrokerDisconnected):
        broker.executions()
    with pytest.raises(BrokerDisconnected):
        broker.connect()
    client.post("/admin/step")
    broker.connect()
    assert len(broker.executions()) == 1


def test_service_over_http_sends_what_it_sends_in_process(loose_cfg, gateway, minutes):
    client, broker = gateway
    http_svc = ExecutionService(loose_cfg, broker)
    http_loop = LiveLoop(loose_cfg, http_svc, python_bots=list(loose_cfg.bots))
    sim = SimBroker(loose_cfg.instruments)
    mem_svc = ExecutionService(loose_cfg, sim)
    mem_loop = LiveLoop(loose_cfg, mem_svc, python_bots=list(loose_cfg.bots))
    last = 0
    for m in minutes:
        client.post("/admin/step")
        bars = broker.bars_after(last)
        last = bars[0].ts
        http_loop.on_minute(bars, broker.quotes())
        sim.step(m)
        mem_loop.on_minute(m, sim.quotes())

    def sent(svc):
        return [(r["ref"], r["side"], r["qty"], r["limit_price"]) for r in svc.journal["orders"] if r["status"] == "sent"]

    assert sent(http_svc) and sent(http_svc) == sent(mem_svc)


def test_execution_process_runner_status_and_kill_switch(cfg, gateway):
    client, broker = gateway
    svc = ExecutionService(cfg, broker)
    runner = exec_app.Runner(cfg, broker, svc, LiveLoop(cfg, svc), conn=None)
    api = TestClient(exec_app.create_app(runner, start_thread=False))
    client.post("/admin/step", params={"n": 90})
    assert runner.tick() == 90
    s = api.get("/status").json()
    assert s["connected"] and s["minutes_processed"] == 90 and set(s["bots"]) == set(cfg.bots)
    assert api.post("/resume/nope").status_code == 404
    assert api.post("/halt/gold_breakout").json()["halted"]
    assert api.get("/status").json()["bots"]["gold_breakout"]["halt"] == "manual"
    assert api.post("/resume/gold_breakout").json() == {"bot": "gold_breakout", "resumed": True, "why": "resumed"}
    killed = api.post("/kill").json()
    assert killed["killed"] and all(b["halt"] == "kill" for b in killed["bots"].values())
    assert api.post("/resume/index_trend").status_code == 409
    client.post("/admin/step", params={"n": 2})
    runner.tick()
    assert client.get("/admin/positions").json() == {}


def test_gateway_admin_controls(gateway):
    client, broker = gateway
    broker.connect()
    client.post("/admin/step")
    client.post("/admin/manual-trade", json={"symbol": "MGC", "qty": -1})
    assert client.get("/admin/positions").json() == {"MGC": -1}
    client.post("/admin/drop-next-ack")
    q = broker.quotes()["MGC"].price
    with pytest.raises(BrokerDisconnected):
        broker.place(OrderRequest("gold_breakout|20250304T1430Z|entry", "MGC", 1, 1, q + 2.0))
    assert [p["ref"] for p in client.get("/admin/placed").json()] == ["gold_breakout|20250304T1430Z|entry"]
    clock = client.get("/clock").json()
    assert clock["step"] == 1 and clock["left"] == MINUTES - 1
