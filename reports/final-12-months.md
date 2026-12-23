# Final 12 months, run once

Frozen parameters: `research/frozen-params.json`, hash `37d10fa62004ba29`. Chosen on 2023-01-02 to 2024-12-31; the final period 2025-01-01 to 2025-12-31 was run once with them and recorded in `research/holdout-ledger.jsonl`. Synthetic data from `tradebot seed`.

Edge is ticks per contract per trade before slippage and commission. Net is USD per trade after both, for the bot's full size. t is the mean net per trade over its standard error.

| Bot | Contract | Frozen parameters | Training net/trade | Final trades | Final edge (ticks) | Final net/trade | Final net | t | Suggested |
|---|---|---|---:|---:|---:|---:|---:|---:|---|
| index_trend | MES | fast=20, slow=60 | $12.65 | 1064 | 6.02 | $7.97 | $8,483.78 | 3.00 | Kept |
| index_opening_range | MES | range_minutes=30, stop_ticks=32 | $28.52 | 252 | 5.77 | $7.09 | $1,787.54 | 1.24 | Half size |
| index_mean_reversion | MNQ | entry_z=2.5, lookback=60 | -$4.84 | 806 | -5.80 | -$4.95 | -$3,988.44 | -7.15 | Switched off |
| gold_breakout | MGC | channel=60, stop_ticks=30 | $5.55 | 758 | 10.62 | $7.19 | $5,451.88 | 4.23 | Kept |
| crude_intraday | MCL | lookback=3, threshold_ticks=10 | -$3.69 | 5106 | 2.19 | -$3.34 | -$17,060.84 | -16.76 | Switched off |
| pine_trend | MNQ | atr_mult=1.0, length=80 | $15.93 | 1508 | 8.99 | $9.47 | $14,276.32 | 2.10 | Kept |
| pine_reversal | MES | length=21, oversold=25 | -$11.09 | 239 | -6.92 | -$12.30 | -$2,940.11 | -8.27 | Switched off |

Suggested: 3 kept, 1 half size, 3 switched off. The rule: switched off if the final period lost money after costs; half size if it made money but less than half of its training profit per trade; kept otherwise. It is a suggestion for the people who own the capital, not an automatic switch.

## Walk-forward inside the training span

For each quarter of the last training year, the grid point picked on everything before that quarter, scored on that quarter. It checks the selection procedure, not the final parameters.

| Bot | Out-of-sample trades | Net/trade | t | Picks by quarter |
|---|---:|---:|---:|---|
| index_trend | 957 | $13.83 | 4.74 | Q1: fast=30, slow=60; Q2: fast=20, slow=60; Q3: fast=20, slow=60; Q4: fast=20, slow=60 |
| index_opening_range | 259 | $28.51 | 4.54 | Q1: range_minutes=30, stop_ticks=32; Q2: range_minutes=30, stop_ticks=32; Q3: range_minutes=15, stop_ticks=32; Q4: range_minutes=30, stop_ticks=32 |
| index_mean_reversion | 823 | -$4.63 | -6.72 | Q1: entry_z=2.5, lookback=60; Q2: entry_z=2.5, lookback=60; Q3: entry_z=2.5, lookback=60; Q4: entry_z=2.5, lookback=60 |
| gold_breakout | 754 | $5.82 | 3.33 | Q1: channel=60, stop_ticks=40; Q2: channel=90, stop_ticks=30; Q3: channel=60, stop_ticks=40; Q4: channel=60, stop_ticks=30 |
| crude_intraday | 5144 | -$3.82 | -19.30 | Q1: lookback=3, threshold_ticks=10; Q2: lookback=3, threshold_ticks=10; Q3: lookback=3, threshold_ticks=10; Q4: lookback=3, threshold_ticks=10 |
| pine_trend | 2303 | $6.53 | 1.88 | Q1: atr_mult=1.0, length=30; Q2: atr_mult=1.0, length=30; Q3: atr_mult=1.0, length=30; Q4: atr_mult=1.0, length=80 |
| pine_reversal | 269 | -$12.13 | -8.65 | Q1: length=21, oversold=25; Q2: length=21, oversold=25; Q3: length=21, oversold=25; Q4: length=21, oversold=25 |
