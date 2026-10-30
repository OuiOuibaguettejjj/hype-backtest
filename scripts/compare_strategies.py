#!/usr/bin/env python3
"""Compare HYPE spot pullback strategies across 1m, 5m and 15m candles."""
from __future__ import annotations
import csv, json, math, os
from datetime import datetime, timezone
from pathlib import Path
from statistics import mean

DEFAULT_FEE_RATE = 0.000665
NOTIONAL_USD = 100.0
DROP_PCT = 0.03
ATR_PERIODS = {"1m": 720, "5m": 144, "15m": 48}  # identical 12-hour lookback
STEP_MS = {"1m": 60_000, "5m": 300_000, "15m": 900_000}
STEP_HOURS = {"1m": 1/60, "5m": 1/12, "15m": 0.25}
SLIPPAGE_SCENARIOS_BPS = (0.0, 0.5, 1.0, 2.0, 5.0)


def iso(ts_ms: int) -> str:
    return datetime.fromtimestamp(ts_ms / 1000, tz=timezone.utc).isoformat()


def load_rows(path: Path) -> list[dict]:
    with path.open(newline="") as f:
        rows = list(csv.DictReader(f))
    for row in rows:
        row["ts"] = int(row["ts"])
        for key in ("open", "high", "low", "close"):
            row[key] = float(row[key])
        if not (row["low"] <= min(row["open"], row["close"]) <= max(row["open"], row["close"]) <= row["high"]):
            raise ValueError(f"Invalid OHLC values at {row['ts']}")
    rows.sort(key=lambda r: r["ts"])
    if len(rows) < 2:
        raise ValueError(f"Not enough candles in {path}")
    return rows


def wilder_atr(rows: list[dict], period: int) -> list[float | None]:
    tr: list[float] = []
    for i, row in enumerate(rows):
        if i == 0:
            tr.append(row["high"] - row["low"])
        else:
            prev_close = rows[i - 1]["close"]
            tr.append(max(row["high"] - row["low"], abs(row["high"] - prev_close), abs(row["low"] - prev_close)))
    result: list[float | None] = [None] * len(rows)
    if len(rows) <= period:
        return result
    result[period] = sum(tr[1:period + 1]) / period
    for i in range(period + 1, len(rows)):
        result[i] = (result[i - 1] * (period - 1) + tr[i]) / period
    return result


def net_return(entry: float, exit_: float, fee: float, slippage_bps: float) -> float:
    slip = slippage_bps / 10_000
    buy_fill = entry * (1 + slip)
    sell_fill = exit_ * (1 - slip)
    return (sell_fill / buy_fill) * (1 - fee) ** 2 - 1


def run_backtest(rows: list[dict], interval: str, strategy: str, slippage_bps: float,
                 fee: float = DEFAULT_FEE_RATE) -> tuple[dict, list[dict]]:
    """Strategies: fixed_3pct, atr_no_protection, atr_breakeven.

    All enter 3% below the prior rolling high-water mark. ATR is Wilder ATR
    from the previous completed candle, frozen at entry. Entry-candle exits
    are disallowed because OHLC does not reveal intrabar event order. On later
    candles, a stop takes priority if stop and target are both touched.
    """
    if strategy not in {"fixed_3pct", "atr_no_protection", "atr_breakeven"}:
        raise ValueError(f"Unknown strategy: {strategy}")
    period = ATR_PERIODS[interval]
    atrs = wilder_atr(rows, period)
    hwm = rows[0]["high"]
    position = None
    trades: list[dict] = []
    ambiguous_entry_candles = 0
    equity = 0.0  # cumulative realized PnL; stake remains $100 and does not compound
    equity_peak = 0.0
    max_drawdown_usd = 0.0

    for i in range(1, len(rows)):
        candle = rows[i]
        if position is None:
            trigger = hwm * (1 - DROP_PCT)
            if candle["low"] <= trigger:
                atr = atrs[i - 1]
                if strategy != "fixed_3pct" and (atr is None or atr <= 0):
                    hwm = max(hwm, candle["high"])
                    continue
                if strategy == "fixed_3pct":
                    position = {"index": i, "ts": candle["ts"], "entry": trigger,
                                "atr": None, "stop": None, "target": trigger * 1.03,
                                "protected": False}
                else:
                    position = {"index": i, "ts": candle["ts"], "entry": trigger,
                                "atr": atr, "stop": trigger - 4 * atr,
                                "target": trigger + 2.5 * atr,
                                "activation": trigger + 2 * atr, "protected": False}
                # Do not use entry-candle highs/lows to infer an exit.
                if candle["high"] >= position["target"] or (
                    position["stop"] is not None and candle["low"] <= position["stop"]
                ):
                    ambiguous_entry_candles += 1
            else:
                hwm = max(hwm, candle["high"])
        else:
            active_stop = position["entry"] if strategy == "atr_breakeven" and position["protected"] else position["stop"]
            stop_hit = active_stop is not None and candle["low"] <= active_stop
            target_hit = candle["high"] >= position["target"]
            exit_price = None
            exit_reason = None
            if stop_hit:  # pessimistic resolution for same-candle stop/target hits
                exit_price = active_stop
                exit_reason = "breakeven" if strategy == "atr_breakeven" and position["protected"] else "stop_loss"
            elif target_hit:
                exit_price = position["target"]
                exit_reason = "take_profit"

            if exit_price is not None:
                ret = net_return(position["entry"], exit_price, fee, slippage_bps)
                pnl = NOTIONAL_USD * ret
                equity += pnl
                trades.append({
                    "entry_time_utc": iso(position["ts"]), "exit_time_utc": iso(candle["ts"]),
                    "entry_price": position["entry"], "exit_price": exit_price,
                    "exit_reason": exit_reason, "atr_at_entry": position["atr"],
                    "holding_hours": (i - position["index"]) * STEP_HOURS[interval],
                    "net_return_pct": ret * 100, "net_pnl_usd": pnl,
                })
                hwm = exit_price
                position = None
            elif strategy == "atr_breakeven" and not position["protected"] and candle["high"] >= position["activation"]:
                # The new stop becomes active from the next candle; intrabar ordering is unknown.
                position["protected"] = True

        mark_to_market = equity
        if position is not None:
            mark_to_market += NOTIONAL_USD * net_return(position["entry"], candle["close"], fee, slippage_bps)
        equity_peak = max(equity_peak, mark_to_market)
        max_drawdown_usd = min(max_drawdown_usd, mark_to_market - equity_peak)

    winners = [t["net_pnl_usd"] for t in trades if t["net_pnl_usd"] > 0]
    losers = [-t["net_pnl_usd"] for t in trades if t["net_pnl_usd"] < 0]
    summary = {
        "interval": interval, "strategy": strategy,
        "atr_period_candles": period if strategy != "fixed_3pct" else None,
        "atr_lookback_hours": 12 if strategy != "fixed_3pct" else None,
        "entry_drop_pct": 3.0,
        "stop_atr": 4.0 if strategy != "fixed_3pct" else None,
        "take_profit_atr": 2.5 if strategy != "fixed_3pct" else None,
        "breakeven_activation_atr": 2.0 if strategy == "atr_breakeven" else None,
        "completed_trades": len(trades), "wins": len(winners), "losses": len(losers),
        "win_rate_pct": 100 * len(winners) / len(trades) if trades else None,
        "net_pnl_usd": sum(t["net_pnl_usd"] for t in trades),
        "profit_factor": sum(winners) / sum(losers) if losers else (None if not winners else "infinite"),
        "average_holding_hours": mean(t["holding_hours"] for t in trades) if trades else None,
        "max_drawdown_usd_mark_to_market": max_drawdown_usd,
        "open_position": None if position is None else {
            "entry_time_utc": iso(position["ts"]), "entry_price": position["entry"],
            "last_close": rows[-1]["close"], "breakeven_protection_active": position["protected"]},
        "ambiguous_entry_candles": ambiguous_entry_candles,
        "assumptions": {
            "notional_usd_per_trade": NOTIONAL_USD, "compounding": False,
            "fee_per_side": fee, "slippage_bps_per_side": slippage_bps,
            "entry_rule": "buy at 3% below prior rolling high-water mark",
            "atr_method": "Wilder; previous completed candle; frozen at entry; 12-hour lookback",
            "intrabar_rule": "entry candle cannot exit; on later candles stop takes priority over target",
        },
    }
    return summary, trades



def split_contiguous(rows: list[dict], interval: str) -> tuple[list[list[dict]], list[dict]]:
    """Split candles at every missing or irregular interval; never bridge unknown price history."""
    step = STEP_MS[interval]
    segments: list[list[dict]] = []
    gaps: list[dict] = []
    start = 0
    for i in range(1, len(rows)):
        delta = rows[i]["ts"] - rows[i - 1]["ts"]
        if delta != step:
            missing = max(0, round(delta / step) - 1)
            gaps.append({
                "after_candle_utc": iso(rows[i - 1]["ts"]),
                "before_candle_utc": iso(rows[i]["ts"]),
                "elapsed_minutes": round(delta / 60_000, 3),
                "missing_intervals_estimate": missing,
                "irregular_spacing": delta % step != 0,
            })
            segments.append(rows[start:i])
            start = i
    segments.append(rows[start:])
    return segments, gaps


def run_segmented_backtest(rows: list[dict], interval: str, strategy: str,
                           slippage_bps: float, fee: float) -> tuple[dict, list[dict]]:
    """Backtest each contiguous data segment independently and disclose gap-censored positions."""
    segments, gaps = split_contiguous(rows, interval)
    all_trades: list[dict] = []
    segment_summaries = []
    censored_positions = []
    for segment_index, segment in enumerate(segments):
        if len(segment) < 2:
            continue
        summary, trades = run_backtest(segment, interval, strategy, slippage_bps, fee)
        segment_summaries.append(summary)
        all_trades.extend(trades)
        if summary["open_position"] is not None:
            pos = summary["open_position"]
            markout = NOTIONAL_USD * net_return(pos["entry_price"], pos["last_close"], fee, slippage_bps)
            item = {
                "segment_index": segment_index,
                "entry_time_utc": pos["entry_time_utc"],
                "entry_price": pos["entry_price"],
                "last_observed_close": pos["last_close"],
                "mark_to_market_pnl_usd": markout,
                "censor_reason": "data_gap" if segment_index < len(segments) - 1 else "end_of_dataset",
            }
            if item["censor_reason"] == "data_gap":
                censored_positions.append(item)

    winners = [t["net_pnl_usd"] for t in all_trades if t["net_pnl_usd"] > 0]
    losers = [-t["net_pnl_usd"] for t in all_trades if t["net_pnl_usd"] < 0]
    final_open = None
    if segment_summaries and segments[-1] and len(segments[-1]) >= 2:
        final_open = segment_summaries[-1]["open_position"]
    summary = {
        "interval": interval, "strategy": strategy,
        "atr_period_candles": ATR_PERIODS[interval] if strategy != "fixed_3pct" else None,
        "atr_lookback_hours": 12 if strategy != "fixed_3pct" else None,
        "entry_drop_pct": 3.0,
        "stop_atr": 4.0 if strategy != "fixed_3pct" else None,
        "take_profit_atr": 2.5 if strategy != "fixed_3pct" else None,
        "breakeven_activation_atr": 2.0 if strategy == "atr_breakeven" else None,
        "completed_trades": len(all_trades), "wins": len(winners), "losses": len(losers),
        "win_rate_pct": 100 * len(winners) / len(all_trades) if all_trades else None,
        "net_pnl_usd": sum(t["net_pnl_usd"] for t in all_trades),
        "profit_factor": sum(winners) / sum(losers) if losers else (None if not winners else "infinite"),
        "average_holding_hours": mean(t["holding_hours"] for t in all_trades) if all_trades else None,
        "max_drawdown_usd_mark_to_market": min(
            (s["max_drawdown_usd_mark_to_market"] for s in segment_summaries), default=0.0),
        "drawdown_scope": "worst single contiguous data segment; drawdown is not bridged across missing-data gaps",
        "open_position": final_open,
        "gap_censored_positions": censored_positions,
        "gap_censored_positions_count": len(censored_positions),
        "gap_censored_mark_to_market_pnl_usd": sum(p["mark_to_market_pnl_usd"] for p in censored_positions),
        "assumptions": {
            "notional_usd_per_trade": NOTIONAL_USD, "compounding": False,
            "fee_per_side": fee, "slippage_bps_per_side": slippage_bps,
            "entry_rule": "buy at 3% below prior rolling high-water mark, reset at each data-gap boundary",
            "atr_method": "Wilder; previous completed candle; frozen at entry; 12-hour lookback; recalculated within each contiguous segment",
            "intrabar_rule": "entry candle cannot exit; on later candles stop takes priority over target",
            "gap_rule": "never interpolate missing candles or carry positions/HWM/ATR across a gap; open positions at a gap are marked at the last observed close and excluded from realized trade statistics",
        },
    }
    return summary, all_trades

def main() -> None:
    out_dir = Path("results/comparison")
    out_dir.mkdir(parents=True, exist_ok=True)
    fee_rate = float(os.getenv("FEE_RATE", str(DEFAULT_FEE_RATE)))
    if not 0 <= fee_rate < 1:
        raise SystemExit("FEE_RATE must be between 0 and 1")
    summaries = []
    for interval in ("1m", "5m", "15m"):
        path = Path(f"data/hype_usdc_{interval}.csv")
        if not path.exists():
            raise SystemExit(f"Missing {path}; run the workflow with interval=all first")
        rows = load_rows(path)
        segments, gaps = split_contiguous(rows, interval)
        missing_total = sum(g["missing_intervals_estimate"] for g in gaps)
        for strategy in ("fixed_3pct", "atr_no_protection", "atr_breakeven"):
            for slip in (0.0, 0.5, 1.0, 2.0, 5.0):
                summary, trades = run_segmented_backtest(rows, interval, strategy, slip, fee=fee_rate)
                summary.update({
                    "candles": len(rows), "first_candle_utc": iso(rows[0]["ts"]),
                    "last_candle_utc": iso(rows[-1]["ts"]),
                    "contiguous_segments": len(segments),
                    "missing_interval_gaps": len(gaps),
                    "estimated_missing_candles": missing_total,
                    "max_gap_minutes": max((g["elapsed_minutes"] for g in gaps), default=0),
                    "gap_details": gaps,
                })
                summaries.append(summary)
                suffix = str(slip).replace(".", "p")
                csv_path = out_dir / f"trades_{interval}_{strategy}_{suffix}bps.csv"
                with csv_path.open("w", newline="") as f:
                    fields = list(trades[0]) if trades else ["entry_time_utc", "exit_time_utc", "entry_price", "exit_price", "exit_reason", "atr_at_entry", "holding_hours", "net_return_pct", "net_pnl_usd"]
                    writer = csv.DictWriter(f, fieldnames=fields)
                    writer.writeheader()
                    writer.writerows(trades)
    report = {
        "description": "HYPE spot strategy comparison; same 2026 data window; fixed $100 notional; no compounding",
        "fee_per_side": fee_rate, "slippage_scenarios_bps_per_side": [0.0, 0.5, 1.0, 2.0, 5.0],
        "atr_lookback_hours": 12, "results": summaries,
    }
    (out_dir / "summary.json").write_text(json.dumps(report, indent=2))
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
