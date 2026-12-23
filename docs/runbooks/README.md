# Runbooks

One page per bot: what it trades, its limits, what each alert means and what to do about
it, and how to stop, restart and flatten it. Two of the seven are here as examples:

- [index_trend](index-trend.md), a Python bot on MES
- [pine_trend](pine-trend.md), a TradingView strategy on MNQ that reaches the service through the webhook

Every runbook uses the same commands. They talk to the execution service on
`EXEC_URL` (default `http://localhost:8371`):

| Command | What it does |
|---|---|
| `tradebot status` | connection, every bot's position, target, halt and working orders, the last reconciliation |
| `tradebot halt BOT` | stops one bot sending orders; its position and resting stop stay as they are |
| `tradebot resume BOT` | clears a halt; refused while the bot's contract disagrees with the broker or under the kill switch |
| `tradebot kill` | cancels every working order, sends a flatten for every position, halts every bot |

Alerts arrive in the `notifications` table (production sent them to Telegram).
