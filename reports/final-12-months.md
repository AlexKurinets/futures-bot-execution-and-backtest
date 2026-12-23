# Final 12 months, run once

Frozen parameters: `research/frozen-params.json`, hash `e05d3f8503a8316d`. Chosen on 2023-01-02 to 2024-12-31; the final period 2025-01-01 to 2025-12-31 was run once with them and recorded in `research/holdout-ledger.jsonl`. Synthetic data from `tradebot seed`.

Edge is ticks per contract per trade before trading costs. Cost per side is the spread, delay and size cost the backtest charged each fill on average, in ticks (config/costs.yaml). Net is USD per trade after those costs and commission, for the bot's full size. t is the mean net per trade over its standard error.

| Bot | Contract | Frozen parameters | Training net/trade | Final trades | Final edge (ticks) | Cost per side (ticks) | Final net/trade | Final net | t | Suggested |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---|
| index_trend | MES | fast=20, slow=60 | $12.89 | 1064 | 6.02 | 0.87 | $8.21 | $8,738.78 | 3.09 | Kept |
| index_opening_range | MES | range_minutes=30, stop_ticks=32 | $28.95 | 252 | 5.77 | 0.88 | $7.51 | $1,893.29 | 1.32 | Half size |
| index_mean_reversion | MNQ | entry_z=2.5, lookback=60 | -$4.89 | 806 | -5.77 | 0.85 | -$4.97 | -$4,008.09 | -7.18 | Switched off |
| gold_breakout | MGC | channel=60, stop_ticks=30 | $5.29 | 758 | 10.36 | 1.00 | $6.71 | $5,085.88 | 3.95 | Kept |
| crude_intraday | MCL | lookback=3, threshold_ticks=10 | -$3.67 | 5106 | 2.19 | 1.94 | -$3.32 | -$16,949.64 | -16.65 | Switched off |
| pine_trend | MNQ | atr_mult=1.0, length=80 | $15.56 | 1508 | 8.86 | 0.94 | $8.99 | $13,561.12 | 1.99 | Kept |
| pine_reversal | MES | length=21, oversold=25 | -$10.93 | 239 | -6.92 | 0.90 | -$12.14 | -$2,901.61 | -8.17 | Switched off |

Suggested: 3 kept, 1 half size, 3 switched off. The rule: switched off if the final period lost money after costs; half size if it made money but less than half of its training profit per trade; kept otherwise. It is a suggestion for the people who own the capital, not an automatic switch.

## Walk-forward inside the training span

For each quarter of the last training year, the grid point picked on everything before that quarter, scored on that quarter. It checks the selection procedure, not the final parameters.

| Bot | Out-of-sample trades | Net/trade | t | Picks by quarter |
|---|---:|---:|---:|---|
| index_trend | 989 | $15.15 | 5.33 | Q1: fast=20, slow=60; Q2: fast=20, slow=60; Q3: fast=20, slow=60; Q4: fast=20, slow=60 |
| index_opening_range | 259 | $28.94 | 4.61 | Q1: range_minutes=30, stop_ticks=32; Q2: range_minutes=30, stop_ticks=32; Q3: range_minutes=15, stop_ticks=32; Q4: range_minutes=30, stop_ticks=32 |
| index_mean_reversion | 823 | -$4.70 | -6.82 | Q1: entry_z=2.5, lookback=60; Q2: entry_z=2.5, lookback=60; Q3: entry_z=2.5, lookback=60; Q4: entry_z=2.5, lookback=60 |
| gold_breakout | 642 | $6.12 | 3.26 | Q1: channel=90, stop_ticks=30; Q2: channel=90, stop_ticks=30; Q3: channel=90, stop_ticks=30; Q4: channel=60, stop_ticks=30 |
| crude_intraday | 5144 | -$3.80 | -19.17 | Q1: lookback=3, threshold_ticks=10; Q2: lookback=3, threshold_ticks=10; Q3: lookback=3, threshold_ticks=10; Q4: lookback=3, threshold_ticks=10 |
| pine_trend | 2303 | $6.35 | 1.83 | Q1: atr_mult=1.0, length=30; Q2: atr_mult=1.0, length=30; Q3: atr_mult=1.0, length=30; Q4: atr_mult=1.0, length=80 |
| pine_reversal | 269 | -$11.97 | -8.54 | Q1: length=21, oversold=25; Q2: length=21, oversold=25; Q3: length=21, oversold=25; Q4: length=21, oversold=25 |
