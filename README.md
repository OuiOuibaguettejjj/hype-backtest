# HYPE spot backtest

Isolated research repository for HYPE spot pullback strategies on Hyperliquid.

## Data source

Vike Data REST API:
- `GET https://data.vike.io/v1/hyperliquid/ohlcv`
- `symbol=HYPE&market=spot&interval=1m|5m|15m`
- Auth header: `X-API-KEY`
- Maximum 5,000 candles per page; pagination resumes one interval after the last returned candle.

The fetch script starts at 2026-01-01 UTC and reports actual first/last timestamps and missing intervals. Missing or irregular intervals do not abort the comparison: each gap splits the data into independent contiguous simulation segments. The high-water mark and ATR history restart after a gap; positions still open at a gap are marked at the last observed close, reported separately as gap-censored, and excluded from realized trade statistics. Missing candles are never interpolated. Reports include gap count, estimated missing-candle count, maximum gap duration and gap timestamps.

## Setup

1. In GitHub, open **Settings → Secrets and variables → Actions**.
2. Create repository secret **VIKE_API_KEY** with your Vike API key. Never commit the key or paste it into chat.
3. Open **Actions → HYPE multi-timeframe strategy comparison → Run workflow**.
4. Select `all` to fetch 1m, 5m and 15m data and run the strategy comparison.
5. Download the `hype-strategy-research-all` artifact.

The workflow is manual only and does not run on every push. The separate `HYPE spot data + backtest` workflow remains available for a single-timeframe baseline run.

## Strategies compared

All variants use one spot position at a time and enter 3% below the rolling high-water mark. After an exit, the high-water mark restarts at the exit price.

- `fixed_3pct`: exit at +3% from entry; no stop-loss or protection.
- `atr_no_protection`: Wilder ATR stop at -4 × ATR and take-profit at +2.5 × ATR.
- `atr_breakeven`: same ATR stop and target; after price reaches +2 × ATR, move the stop to entry from the next candle.

ATR lookback duration is held constant at 12 hours: 720 candles on 1m, 144 on 5m and 48 on 15m. ATR is calculated from the previous completed candle and frozen at entry to avoid look-ahead.

## Common comparison assumptions

- Spot HYPE/USDC; no leverage.
- Fixed $100 notional per trade; no compounding.
- Taker fee default: 0.0665% per side; configurable in the workflow.
- Slippage sensitivity: 0, 0.5, 1, 2 and 5 basis points per side. These are scenarios, not measured execution costs.
- Entry is modeled at the trigger threshold. OHLCV cannot prove intrabar event order: exits are disallowed on the entry candle, and on later candles a stop takes priority when stop and target are both touched.
- Drawdown is reported in dollars on the cumulative fixed-notional PnL curve, including open-position mark-to-market. It is not a percentage return on a declared funded account.

These are historical simulations, not live execution results. OHLCV candles do not establish actual fills, spread, order-book depth or market impact. Compare all timeframes on the same downloaded date window and inspect ambiguity counts before drawing conclusions.

## Outputs

- `data/hype_usdc_1m.csv`, `data/hype_usdc_5m.csv`, `data/hype_usdc_15m.csv`: raw UTC candles.
- `results/comparison/summary.json`: metrics for each strategy, timeframe and slippage scenario.
- `results/comparison/trades_*.csv`: completed trade details for each combination.
- `results/summary.json` and `results/trades.csv`: output of the legacy single-timeframe ±3% backtest.


## Friday close-window research

The separate **HYPE Friday close-window research** workflow measures spot HYPE returns after Friday 16:00 in \`America/New_York\` (the US cash-equity market close). It uses the 1-minute candles and automatically handles US daylight-saving-time changes.

The entry reference is the close of the 15:59 New York minute. Returns are measured at 1h, 2h, 3h and 6h; each horizon is included only when every required minute candle is present. The report also includes maximum favorable/adverse excursions, win-rate intervals, and theoretical round-trip net returns under 0, 0.5, 1, 2 and 5 bps of slippage per side, using the configured fee.

Run **Actions → HYPE Friday close-window research → Run workflow**. The output artifact contains \`results/friday-window/summary.json\`, \`results/friday-window/friday_observations.csv\`, and the refreshed 1-minute source candles. The analysis is descriptive research, not a live trading signal; OHLCV cannot establish executable fills, spread, depth or market impact.
