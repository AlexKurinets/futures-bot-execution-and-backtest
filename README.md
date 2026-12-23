# Futures bot execution and backtest

An execution service, a risk layer and a backtester for a set of CME micro futures bots. Python strategies and TradingView Pine strategies publish target positions; one execution service per account turns them into tagged, collared bracket orders, reads its fills and open orders back from the broker after every reconnect, reconciles positions with the broker every 60 seconds and enforces every risk limit in one place. The backtester runs the same strategy code and fills every order against ten levels of order book depth: market orders and stops walk the book for their full size after the measured latency, resting targets fill by their place in the queue, and parameters are frozen and hashed before a final 12 months is run once.

This is a reference implementation of the architecture behind a platform I built for a small proprietary trading firm, two partners trading their own capital through seven bots on CME micro index, gold and crude futures. The production build is under NDA, so a few integrations are abstracted behind adapters: the Interactive Brokers connection (ib_async over IB Gateway) is replaced by a simulated gateway behind the same broker interface, and Telegram alerts by a notifications table. It runs on synthetic data, and every company, place, person, phone number and figure in it is made up.

[![CI](https://github.com/AlexKurinets/futures-bot-execution-and-backtest/actions/workflows/ci.yml/badge.svg)](https://github.com/AlexKurinets/futures-bot-execution-and-backtest/actions/workflows/ci.yml)

## Architecture

```mermaid
flowchart LR
  subgraph EX["Execution service, one per account (execution.py)"]
    PLAN["plan_orders<br/>orders.py"] --> RISK["risk checks<br/>risk.py"] --> SEND["tagged, collared<br/>bracket orders"]
    REC["reconcile every 60 s,<br/>counting fills in flight"]
  end
  PY["5 Python bots<br/>strategies/rules.py"] -->|target position| PLAN
  TV["2 TradingView strategies<br/>pine/*.pine"] -->|bar-close alert| WH["Webhook gateway<br/>apps/webhook.py"]
  WH -->|target position, via Postgres| PLAN
  SEND --> GW["broker adapter<br/>broker/ (simulated gateway)"]
  GW -->|executions, open orders, positions| EX
  EX --> PG[("Postgres event log")]
  BARS["1-minute bars and ten levels<br/>of depth a side<br/>synthetic.py"] --> BT["backtester<br/>same strategies, same plan_orders,<br/>same depth replay"]
  BT --> WF["walk-forward, freeze and hash<br/>research.py"] --> HO["final 12 months, run once"]
```

Three services run in Docker Compose next to Postgres: the simulated gateway (`apps/simbroker.py`), which replays one synthetic session and exposes the broker API, the execution service (`apps/execution.py`) and the webhook gateway (`apps/webhook.py`).

## Design decisions

**Strategies publish targets, not orders.** A strategy returns the side it wants (+1, 0, -1); the execution layer multiplies by the bot's size and `plan_orders` in `src/tradebot/orders.py` works out what is still needed against the bot's position and working orders. Sending the same target twice plans nothing the second time, so a target resent after a reconnect, or a TradingView alert retried, can't double a position. A stop or target that closes the position ends that signal: the bot isn't put back in until its strategy produces a new one.

**Every order has a reference the broker keeps.** `src/tradebot/tags.py` builds it from the bot, the signal bar and the leg (`index_trend|20250314T1431Z|entry`), and it goes out in the broker's order reference field (orderRef at IBKR). After every connect, `ExecutionService.refresh` in `src/tradebot/execution.py` reads executions and open orders back and the service skips any reference the broker already has. `src/tradebot/legacy.py` keeps the pattern the audit found, a bot that remembers its last order only in memory and resends it after a reconnect, and `tests/test_execution.py` shows it doubling a position after a gateway restart and after a lost acknowledgement while the service sends nothing twice.

**Stops rest at the broker from the fill.** In `src/tradebot/book.py` the stop and the profit target are created with the entry, become active when it fills and are priced from its fill price, one-cancels-other. A crash on our side leaves the position protected: one test drops the service object and the broker still takes the stop, and another lets a stop fill during a gateway restart and checks the service reads it back and doesn't re-enter.

**The broker's position is the truth.** `ExecutionService.reconcile` runs every 60 seconds and after every reconnect. It compares the broker's positions with the bots' own, built only from their tagged executions, and it counts fills the broker's position report doesn't include yet (the simulated gateway reports positions a step behind executions, as IB's position updates can trail its execution reports). A comparison that skips that step flags false mismatches; a test runs both. A real mismatch, such as a trade placed by hand on a phone, halts every bot on that contract and raises an alert, and `tradebot resume` is refused until the positions agree.

**Risk checks live in one place.** `src/tradebot/risk.py`, with settings from `config/bots.yaml`:

| Check | When | Setting | On breach |
|---|---|---|---|
| Contract cap per bot | before every entry, counting working orders | 1 to 4 micros, per bot | rejected |
| Account contract cap | before every entry, open plus working, all bots | 10 micros gross | rejected |
| Price collar | every entry and exit | sent as a limit 20 ticks through the last trade | rests at the collar instead of filling further away |
| Data age | before every order | last trade older than 5 s | held until data is fresh, alert |
| Order rate | per bot, rolling 60 s | 5 orders | bot halted, alert |
| Daily loss per bot | every minute's mark to market (production marked every 10 s; the simulation moves a minute at a time) | $150 to $300, per bot | bot flattened, halted until the next session |
| Account daily loss | same | $1,500 | everything flattened and halted |
| Position mismatch | every 60 s and after reconnects | any difference, counting fills in flight | bots on that contract halted, alert |
| Kill switch | `tradebot kill` or `POST /kill` | on demand | working orders cancelled, positions flattened, every bot halted |

**TradingView alerts are targets too.** The Pine scripts in `pine/` send one alert per bar close when the target changes, as JSON with a secret, an alert ID and `bar_close` from `barstate.isconfirmed`. The gateway refuses a wrong secret (401), an intrabar alert (422) or the wrong contract (422), and answers a repeated alert ID with `duplicate` without placing anything. One of the original Pine strategies alerted intrabar while TradingView's tester judged it on bar close, which is why the flag exists.

**The backtester is the live code.** `src/tradebot/backtest.py` imports the same strategy classes, calls the same `plan_orders` and fills against the same order book as the simulated gateway (`src/tradebot/book.py`): entries and exits at the next bar's open, collared; stops when the bar trades through them, or at the open if it gaps; profit targets only when the bar trades a tick through them, and the stop first when a bar reaches both. `tests/test_parity_and_replay.py` runs a week of bars for all seven bots through the backtester and through the live loop and execution service against the simulated gateway and requires the same orders on the same bars.

**Fills are replayed against order book depth.** `src/tradebot/depth.py` and `config/depth.yaml` price every fill off a book of ten price levels a side at the bar's open, the moment an order sent at the previous close arrives. A market order or triggered stop walks the book for its full size, taking the size at the best level, then the next, and the book it meets is moved against it by the latency for its contract and time bucket (the first and last ten minutes, and on crude the five minutes after the Wednesday 09:30 CT inventory report); in production the latency came from the firm's own fills. A stop walks a book of the same shape anchored at its trigger price, or the book at the open if the bar gaps through it. A profit target joins the back of the queue at its price and fills only when the volume traded there clears the size queued ahead of it, or when price trades a tick through it; a bar's volume is spread evenly across its range. Commissions come on top. Production replayed recorded CME depth from a data vendor; here `synthetic.depth_snapshot` builds the book from each bar's spread and best-level size, deeper levels growing from the best one, the same book every time for the same bar. On it the backtest charges about 0.9 ticks a side on the index micros, 1.0 on gold, 2.0 on crude and 3 to 4 on crude around the report. At the bots' sizes, one to four micros, an order rarely gets past the best level; what the depth changes most at that size is when the resting targets fill. Fill prices are averages across the levels taken, so they can sit between ticks.

**Parameters are frozen before the final 12 months is run once.** `tradebot walkforward` (`src/tradebot/research.py`) runs every grid point over 2023 and 2024 only, picks the highest total net P&L with at least 100 trades, reports an anchored quarterly walk-forward inside 2024 as a check on the procedure, and writes `research/frozen-params.json` with a SHA-256 of the parameters, the fill model and the date windows. `tradebot holdout` runs 2025 with them. The first run is recorded in `research/holdout-ledger.jsonl`; a later run with the same hash must reproduce it exactly, and one with a different hash is refused. CI reruns both and fails if either result changes.

**Synthetic markets with known answers.** `src/tradebot/synthetic.py` builds each contract from parts whose effect is known: noise with daily and intraday volatility, a slowly mean-reverting drift that rewards trend following and punishes fading (quiet on MES before 16:30 UTC), an MES opening drive after the first break of the 30-minute range that appears on 60% of days in 2023-24 and 10% in 2025, and a fast crude drift worth about two ticks a trade. Each bar carries the top of the book when it opens, from which the ten-level book is built: usually a one-tick spread, wider and thinner in the first ten minutes, a little wider in the last ten, and on crude much wider and thinner after the Wednesday report. `tests/test_backtest.py` plants an edge of known size in random-walk prices and checks the backtester reports that edge before costs, that edge minus costs after, and nothing when none is planted.

## Results on synthetic data

From `reports/final-12-months.md`, the frozen parameters run once over 2025. Edge is ticks per contract per trade before trading costs; cost per side is what the depth replay charged each fill on average (targets fill at their price); net is per trade after costs and commission, at the bot's full size.

| Bot | Contract | Frozen parameters | Training net/trade | 2025 trades | 2025 edge (ticks) | Cost per side (ticks) | 2025 net/trade | t | Suggested |
|---|---|---|---:|---:|---:|---:|---:|---:|---|
| index_trend | MES | fast 20, slow 60 | $13.05 | 1,064 | 6.14 | 0.90 | $8.38 | 3.15 | Kept |
| index_opening_range | MES | range 30 min, stop 32 ticks | $28.73 | 252 | 5.28 | 0.90 | $6.24 | 1.10 | Half size |
| index_mean_reversion | MNQ | lookback 60, entry z 2.5 | -$4.64 | 806 | -5.49 | 0.77 | -$4.76 | -6.91 | Switched off |
| gold_breakout | MGC | channel 60, stop 30 ticks | $5.36 | 758 | 10.43 | 1.00 | $6.80 | 4.02 | Kept |
| crude_intraday | MCL | lookback 3, threshold 10 ticks | -$3.84 | 5,106 | 2.24 | 2.04 | -$3.48 | -17.74 | Switched off |
| pine_trend | MNQ | length 80, ATR multiple 1.0 | $15.68 | 1,508 | 9.25 | 0.94 | $9.77 | 2.16 | Kept |
| pine_reversal | MES | length 21, oversold 25 | -$10.83 | 239 | -6.85 | 0.87 | -$11.97 | -8.17 | Switched off |

The rule: switched off if 2025 lost money after costs, half size if it made money but under half its training profit per trade, kept otherwise; it is a suggestion for whoever owns the capital. The synthetic markets were built so these outcomes are the known answer: the opening-range bot loses most of its edge when the opening drive fades, and the crude bot's 2.24 ticks of edge before costs don't cover 2.04 ticks of cost on each side. They are not production figures.

## Running it

Docker Compose brings up Postgres, the simulated gateway, the execution service and the webhook gateway, after a one-shot service writes the synthetic bars and the schema:

```bash
docker compose up -d --build --wait
docker compose exec execution tradebot status
```

Host ports: gateway 8370, execution service 8371, webhook 8372, Postgres 5652 (`SIMBROKER_PORT`, `EXEC_PORT`, `WEBHOOK_PORT`, `POSTGRES_PORT` override them). The gateway replays the 2025-03-04 session at one simulated minute per second; `SIM_DAY` picks another weekday and `SIM_AUTO_SECONDS=0` makes it step only on `POST /admin/step`, which is how `scripts/smoke.sh` runs it.

Things to try against the running stack, each of which `scripts/smoke.sh` does and checks:

```bash
# a TradingView alert (bar_time: the bar's open in epoch ms; the default local secret)
curl -X POST localhost:8372/tradingview/alert -H 'content-type: application/json' -d \
  '{"secret":"local-dev-secret-change-me","alert_id":"demo-1","strategy":"pine_trend","symbol":"MNQ","target":1,"bar_time":1741099500000,"bar_close":true}'

# lose the next order acknowledgement, then restart the gateway for two minutes
curl -X POST localhost:8370/admin/drop-next-ack
curl -X POST "localhost:8370/admin/restart?down_steps=2"

# a trade placed by hand: the gold bot halts at the next reconciliation and can't be resumed
# until the position is flattened by hand
curl -X POST localhost:8370/admin/manual-trade -H 'content-type: application/json' -d '{"symbol":"MGC","qty":1}'
docker compose exec execution tradebot resume gold_breakout     # refused
curl -X POST localhost:8370/admin/manual-trade -H 'content-type: application/json' -d '{"symbol":"MGC","qty":-1}'
docker compose exec execution tradebot resume gold_breakout     # after the next reconciliation

# halt and resume one bot, then the kill switch
docker compose exec execution tradebot halt index_trend
docker compose exec execution tradebot resume index_trend
docker compose exec execution tradebot kill
```

`curl localhost:8370/admin/placed` lists every order that reached the gateway, and the event log is in Postgres (`orders`, `executions`, `reconciliations`, `halts`, `notifications`, `connection`).

Research runs without Docker on Python 3.12 or later:

```bash
python -m venv .venv && . .venv/bin/activate
pip install -r requirements.lock && pip install --no-deps -e .
tradebot seed                                     # 1.2 million synthetic bars in data/bars
tradebot backtest index_trend --frozen --start 2025-01-01 --end 2025-12-31
tradebot walkforward                              # a few minutes; rewrites research/frozen-params.json
tradebot holdout                                  # reproduces the recorded run, or refuses new parameters
```

## Tests

```bash
tradebot seed && pytest -q                        # 165 tests; the 3 Postgres tests need TEST_DATABASE_URL
bash scripts/smoke.sh                             # the whole Compose stack, end to end
```

CI runs the suite against Postgres 16, reruns the final period, the walk-forward and the session recordings and fails if any result differs from the committed one, then runs the smoke test against the Compose stack.

- `test_risk.py`: every risk check at its boundary (5 s of data age passes and 6 s holds; 20 ticks of collar passes and 21 rejects; the 6th order in a minute halts).
- `test_execution.py`: the service against the simulated gateway, minute by minute: brackets resting at the broker, the nightly restart and the lost acknowledgement (with the legacy bot doubling its position in both), loss limits, the kill switch, stale data, the order-rate limit, reconciliation with fills in flight, a trade placed by hand, a stop that fills during a restart, and a restarted service rebuilding its state from the broker.
- `test_parity_and_replay.py`: the parity test, plus 30 recorded sessions (12 with disconnects, 3 with a trade placed by hand) replayed through a fresh service, which must send the same orders, none twice. `tradebot record-sessions` rebuilds them in `tests/fixtures/sessions`.
- `test_backtest.py`: exact costs on a hand-made series, the planted-edge test, no trade across the close.
- `test_fill_model.py`, `test_depth.py`, `test_orders.py`: the fill rules on a hand-built book (walking levels, the latency, stops walking from their price, a target waiting out its queue), the synthetic books and the average costs they produce, and target-to-order planning.
- `test_research.py`: the hash, the label rule, the run-once ledger, the walk-forward fold logic, and that the committed parameters, ledger and report agree.
- `test_webhook.py`, `test_services.py`, `test_postgres.py`: the webhook gateway, the gateway over HTTP, the execution process and its API, the Postgres event log.

## Layout

```
config/            instruments.yaml (contract specs, commissions), depth.yaml (latency, levels),
                   bots.yaml (bots, limits, grids, windows)
pine/              the two TradingView strategies
src/tradebot/
  strategies/      the seven rules and their base class
  orders.py        targets, plan_orders, position tracking
  book.py          working orders and the fill model
  depth.py         walking the book, latency, the queue
  tags.py          order references
  risk.py          pre-trade checks and loss limits
  execution.py     the execution service
  live.py          the live loop (bars in, targets to the service)
  broker/          the broker interface, the simulated gateway, its HTTP client
  backtest.py      the backtester
  research.py      walk-forward, freezing, the run-once final period, the report
  synthetic.py     the synthetic markets
  sessions.py      recorded sessions and their replay
  legacy.py        the audited failure, kept for its test
  apps/            the three services
research/          frozen parameters and the holdout ledger
reports/           final-12-months.md
docs/runbooks/     two of the seven runbooks
scripts/           smoke.sh, step.py
```

## What is deliberately left out

- The Interactive Brokers adapter. `src/tradebot/broker/base.py` lists the ib_async calls each method maps to; the simulated gateway implements the same interface, including restarts, lost acknowledgements and lagging position reports.
- The Grafana board, Telegram delivery and the daily reconciliation against the broker's statement. Alerts stop at the `notifications` table.
- Real market data, contract rolls, holidays and daylight saving. All four contracts share one synthetic 390-minute session.
- Recorded depth and anything inside the minute. The synthetic book is one snapshot per bar, so the replay can't see the book thin out within a minute, and the queue model puts a target at the back of the queue and ignores cancellations ahead of it, which fills targets a little late.
- Partial fills in the simulator, and overnight positions: every bot is intraday.
- The production strategies. The seven rules here are textbook rules chosen to exercise the execution path; their results above come from markets built to give them.
- Five of the seven runbooks. The Pine scripts aren't run here; their Python ports are what the tests exercise.

## License

MIT, Alex Kurinets.
