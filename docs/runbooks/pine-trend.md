# pine_trend

**Trades** MNQ, 4 contracts. The strategy runs on TradingView (`pine/pine_trend.pine`, a
1-minute regular-session chart): long when the close is above EMA(80) plus one ATR(14),
short below EMA(80) minus one ATR, flat for the last 5 minutes. Its bar-close alerts reach
the webhook gateway, which turns each into a target position for the execution service.
Every entry carries a stop 60 ticks and a target 160 ticks from the fill, resting at the broker.

**Limits** 4 contracts, $300 daily loss, 5 orders a minute, plus the account limits.

## TradingView setup

One alert on the strategy, condition "Any alert() function call", webhook URL
`https://<gateway host>/tradingview/alert`. Put the gateway's `TV_WEBHOOK_SECRET` in the
script's "Webhook secret" input. The gateway refuses an alert with the wrong secret (401),
with `bar_close` false (422) or for another contract (422), and answers a repeated
`alert_id` with `duplicate` without placing anything.

## Alerts

| Alert | What it means | What to do |
|---|---|---|
| `pine_trend halted: daily loss limit` | lost $300 today, flattened | nothing; resumes next session |
| `position mismatch on MNQ ...` | see the index_trend runbook | flatten by hand, wait 60 s, resume both MNQ bots |
| no orders while TradingView shows trades | alerts aren't arriving | check the gateway log for refused alerts (bad secret, intrabar); check TradingView's alert log |

## Stop, restart, flatten

- Stop the alerts at the source: pause the alert in TradingView. The bot keeps its last
  target until a new alert arrives.
- Flatten everything: `tradebot kill`.
- The gateway is stateless apart from the alert IDs in Postgres; `docker compose restart webhook` is safe.
