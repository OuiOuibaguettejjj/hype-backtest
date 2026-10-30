# HYPE spot backtest

Isolated research repository for the HYPE spot 15-minute pullback strategy.

## Data source

Vike Data REST API:
- `GET https://data.vike.io/v1/hyperliquid/ohlcv`
- `symbol=HYPE&market=spot&interval=15m`
- Auth header: `X-API-KEY`
- Maximum 5,000 candles per page. Pagination resumes one interval after the last returned candle.

The API documents time-bar history from 2025-12-31. Actual HYPE spot coverage must be checked from the downloaded file; the script reports the first and last timestamps and any gaps.

## Setup

1. In GitHub, open **Settings → Secrets and variables → Actions**.
2. Create repository secret **VIKE_API_KEY** with your Vike API key. Never commit the key or paste it into chat.
3. Open **Actions → HYPE 15m data + backtest → Run workflow**.
4. Download the `hype-backtest-results` artifact from the completed run.

The workflow is manual only; it does not run on every push.

## Strategy implemented

- One spot position at a time; no leverage.
- While flat, maintain a rolling high-water mark from completed candle highs.
- Enter when a candle low reaches 3% below that high-water mark, at the threshold price.
- Exit when a later candle high reaches 3% above the actual entry price, at the threshold price.
- If entry and take-profit thresholds are both touched in the same candle, do not assume an intrabar order: keep the position open and flag the ambiguous candle.
- After a sale, restart the high-water mark at the exit price.
- Capital is reused after each completed sale (compounding is reflected in the equity multiple).

The OHLC data cannot reveal the exact order of trades inside a candle. The same-candle rule is deliberately conservative.

## Costs

The script reports gross performance and net performance using the fee and slippage settings passed to it. Defaults are **0** because your actual Hyperliquid spot fee tier and execution slippage have not been supplied. Set `FEE_RATE` (decimal per side, e.g. `0.001` = 0.10%) and `SLIPPAGE_BPS` (basis points per side) in the workflow inputs before treating net results as realistic.

## Outputs

- `data/hype_usdc_15m.csv`: raw candle data (timestamps are UTC).
- `results/trades.csv`: completed trades.
- `results/summary.json`: metrics and data-quality checks.
