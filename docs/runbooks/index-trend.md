# index_trend

**Trades** MES, 2 contracts, Python bot inside the execution service. Long when the
20-bar EMA is above the 60-bar EMA by more than 2 ticks, short when below, flat for the last
5 minutes of the session. Every entry carries a stop 24 ticks and a target 72 ticks from the
fill, resting at the broker. Parameters: `research/frozen-params.json`.

**Limits** 2 contracts (bot cap), $300 daily loss (realized plus open), 5 orders a minute.
The account cap (10 contracts gross) and the account daily loss ($1,500) apply on top.

## Alerts

| Alert | What it means | What to do |
|---|---|---|
| `index_trend halted: daily loss limit` | the bot lost $300 today; it was flattened | nothing; it resumes at the next session. Check the fills against the backtest if it happens twice in a week |
| `position mismatch on MES: broker X, bots Y` | the broker's MES position differs from the three MES bots' own, counting fills in flight. Usually a trade placed by hand | flatten the difference by hand at the broker, wait for the next reconciliation (60 s), then `tradebot resume index_trend` (and the other MES bots) |
| `index_trend halted: order_rate` | it tried a 6th order inside 60 s: a bug or a replayed alert burst | read the `orders` table for the last minutes before resuming |
| `broker disconnected for more than 30 s` | the gateway is down (the nightly restart lasts about a minute) | nothing if it reconnects; on reconnect the service reads fills and open orders back before sending anything |

## Stop, restart, flatten

- Stop this bot only: `tradebot halt index_trend`. Its position and resting stop stay; it
  sends nothing new until `tradebot resume index_trend`. While halted, only its resting stop
  or target can close the position: the end-of-session exit is an order the halted bot
  won't send, so it would hold past the close. A trade placed by hand to flatten it shows up as a mismatch and halts the
  other MES bots too, so prefer `tradebot kill` when it has to be flat now.
- Flatten everything now: `tradebot kill`. Restarting the service clears the kill switch.
- Restart the service: `docker compose restart execution`. The stops stay at the broker
  while it is down, and on start it rebuilds positions and working orders from the broker.
