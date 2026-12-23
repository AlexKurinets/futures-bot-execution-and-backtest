# Final 12 months, run once

Frozen parameters: `research/frozen-params.json`, hash `bad9078166336b4b`. Chosen on 2023-01-02 to 2024-12-31; the final period 2025-01-01 to 2025-12-31 was run once with them and recorded in `research/holdout-ledger.jsonl`. Synthetic data from `tradebot seed`.

Edge is ticks per contract per trade before trading costs. Cost per side is what the depth replay charged each fill on average, in ticks against the bar's open or the stop price: the spread crossed, any levels walked and the latency move (config/depth.yaml); targets fill at their price. Net is USD per trade after those costs and commission, for the bot's full size. t is the mean net per trade over its standard error.

| Bot | Contract | Frozen parameters | Training net/trade | Final trades | Final edge (ticks) | Cost per side (ticks) | Final net/trade | Final net | t | Suggested |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---|
| index_trend | MES | fast=20, slow=60 | $13.05 | 1064 | 6.14 | 0.90 | $8.38 | $8,911.03 | 3.15 | Kept |
| index_opening_range | MES | range_minutes=30, stop_ticks=32 | $28.73 | 252 | 5.28 | 0.90 | $6.24 | $1,572.54 | 1.10 | Half size |
| index_mean_reversion | MNQ | entry_z=2.5, lookback=60 | -$4.64 | 806 | -5.49 | 0.77 | -$4.76 | -$3,833.84 | -6.91 | Switched off |
| gold_breakout | MGC | channel=60, stop_ticks=30 | $5.36 | 758 | 10.43 | 1.00 | $6.80 | $5,155.08 | 4.02 | Kept |
| crude_intraday | MCL | lookback=3, threshold_ticks=10 | -$3.84 | 5106 | 2.24 | 2.04 | -$3.48 | -$17,757.64 | -17.74 | Switched off |
| pine_trend | MNQ | atr_mult=1.0, length=80 | $15.68 | 1508 | 9.25 | 0.94 | $9.77 | $14,727.72 | 2.16 | Kept |
| pine_reversal | MES | length=21, oversold=25 | -$10.83 | 239 | -6.85 | 0.87 | -$11.97 | -$2,861.74 | -8.17 | Switched off |

Suggested: 3 kept, 1 half size, 3 switched off. The rule: switched off if the final period lost money after costs; half size if it made money but less than half of its training profit per trade; kept otherwise. It is a suggestion for the people who own the capital, not an automatic switch.

## Walk-forward inside the training span

For each quarter of the last training year, the grid point picked on everything before that quarter, scored on that quarter. It checks the selection procedure, not the final parameters.

| Bot | Out-of-sample trades | Net/trade | t | Picks by quarter |
|---|---:|---:|---:|---|
| index_trend | 989 | $15.23 | 5.37 | Q1: fast=20, slow=60; Q2: fast=20, slow=60; Q3: fast=20, slow=60; Q4: fast=20, slow=60 |
| index_opening_range | 259 | $28.61 | 4.56 | Q1: range_minutes=30, stop_ticks=32; Q2: range_minutes=30, stop_ticks=32; Q3: range_minutes=15, stop_ticks=32; Q4: range_minutes=30, stop_ticks=32 |
| index_mean_reversion | 823 | -$4.49 | -6.57 | Q1: entry_z=2.5, lookback=60; Q2: entry_z=2.5, lookback=60; Q3: entry_z=2.5, lookback=60; Q4: entry_z=2.5, lookback=60 |
| gold_breakout | 642 | $5.87 | 3.00 | Q1: channel=90, stop_ticks=40; Q2: channel=90, stop_ticks=40; Q3: channel=90, stop_ticks=40; Q4: channel=60, stop_ticks=30 |
| crude_intraday | 5144 | -$3.95 | -20.30 | Q1: lookback=3, threshold_ticks=10; Q2: lookback=3, threshold_ticks=10; Q3: lookback=3, threshold_ticks=10; Q4: lookback=3, threshold_ticks=10 |
| pine_trend | 1905 | $6.45 | 1.65 | Q1: atr_mult=1.0, length=80; Q2: atr_mult=1.0, length=30; Q3: atr_mult=1.0, length=50; Q4: atr_mult=1.0, length=80 |
| pine_reversal | 269 | -$11.72 | -8.46 | Q1: length=21, oversold=25; Q2: length=21, oversold=25; Q3: length=21, oversold=25; Q4: length=21, oversold=25 |
