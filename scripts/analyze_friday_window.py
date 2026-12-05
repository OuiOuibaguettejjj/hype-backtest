#!/usr/bin/env python3
"""Measure HYPE spot returns after the Friday 16:00 New York cash-market close."""
from __future__ import annotations

import argparse
import csv
import json
import math
import os
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from statistics import mean, median, stdev
from zoneinfo import ZoneInfo

NY = ZoneInfo("America/New_York")
UTC = timezone.utc
STEP_MS = 60_000
HORIZONS_HOURS = (1, 2, 3, 6)
SLIPPAGE_SCENARIOS_BPS = (0.0, 0.5, 1.0, 2.0, 5.0)
DEFAULT_FEE_RATE = 0.000665


def utc_iso(ts_ms: int) -> str:
    return datetime.fromtimestamp(ts_ms / 1000, tz=UTC).isoformat()


def friday_anchor_ms(day: date) -> int:
    """Return the UTC millisecond timestamp for Friday 16:00 America/New_York."""
    if day.weekday() != 4:
        raise ValueError(f"Expected Friday, got {day.isoformat()}")
    local = datetime.combine(day, time(16, 0), tzinfo=NY)
    return int(local.astimezone(UTC).timestamp() * 1000)


def load_candles(path: Path) -> list[dict]:
    with path.open(newline="", encoding="utf-8") as handle:
        rows = list(csv.DictReader(handle))
    if not rows:
        raise ValueError(f"No candles in {path}")
    parsed = []
    for row in rows:
        item = {"ts": int(row["ts"])}
        for key in ("open", "high", "low", "close"):
            item[key] = float(row[key])
        if not all(math.isfinite(item[k]) for k in ("open", "high", "low", "close")):
            raise ValueError(f"Non-finite OHLC value at {item['ts']}")
        if item["low"] > min(item["open"], item["close"]) or item["high"] < max(item["open"], item["close"]) or item["low"] > item["high"]:
            raise ValueError(f"Invalid OHLC values at {item['ts']}")
        parsed.append(item)
    parsed.sort(key=lambda row: row["ts"])
    timestamps = [row["ts"] for row in parsed]
    if len(timestamps) != len(set(timestamps)):
        raise ValueError("Duplicate candle timestamps found")
    return parsed


def net_return_pct(entry: float, exit_price: float, fee_rate: float, slippage_bps: float) -> float:
    slip = slippage_bps / 10_000
    if entry <= 0 or exit_price <= 0 or not 0 <= fee_rate < 1 or not 0 <= slip < 1:
        raise ValueError("Invalid price, fee or slippage assumption")
    net = (exit_price * (1 - slip) / (entry * (1 + slip))) * (1 - fee_rate) ** 2 - 1
    return net * 100


def _wilson_interval(wins: int, count: int, z: float = 1.959963984540054) -> list[float] | None:
    if count == 0:
        return None
    p = wins / count
    den = 1 + z * z / count
    center = (p + z * z / (2 * count)) / den
    margin = z * math.sqrt((p * (1 - p) / count) + z * z / (4 * count * count)) / den
    return [100 * (center - margin), 100 * (center + margin)]


def _mean_interval(values: list[float]) -> list[float] | None:
    """Approximate 95% normal interval for the sample mean; descriptive, not a test."""
    if len(values) < 2:
        return None
    avg = mean(values)
    margin = 1.959963984540054 * stdev(values) / math.sqrt(len(values))
    return [avg - margin, avg + margin]


def _horizon_observation(by_ts: dict[int, dict], anchor_ms: int, entry: float, hours: int) -> dict:
    count = hours * 60
    first_ts = anchor_ms
    last_ts = anchor_ms + count * STEP_MS - STEP_MS
    candles = []
    for ts in range(first_ts, last_ts + STEP_MS, STEP_MS):
        candle = by_ts.get(ts)
        if candle is None:
            return {"valid": False, "reason": f"missing_candle_at_{utc_iso(ts)}"}
        candles.append(candle)
    exit_price = candles[-1]["close"]
    return {
        "valid": True,
        "return_pct": (exit_price / entry - 1) * 100,
        "max_favorable_excursion_pct": (max(c["high"] for c in candles) / entry - 1) * 100,
        "max_adverse_excursion_pct": (min(c["low"] for c in candles) / entry - 1) * 100,
    }


def analyze_rows(rows: list[dict], fee_rate: float = DEFAULT_FEE_RATE) -> tuple[dict, list[dict]]:
    if not rows:
        raise ValueError("No candle rows supplied")
    rows = sorted(rows, key=lambda row: row["ts"])
    by_ts = {row["ts"]: row for row in rows}
    first_ts, last_ts = min(by_ts), max(by_ts)
    first_day = datetime.fromtimestamp(first_ts / 1000, UTC).astimezone(NY).date()
    last_day = datetime.fromtimestamp(last_ts / 1000, UTC).astimezone(NY).date()
    day = first_day + timedelta(days=(4 - first_day.weekday()) % 7)
    observations = []

    while day <= last_day:
        anchor_ms = friday_anchor_ms(day)
        prior = by_ts.get(anchor_ms - STEP_MS)
        event = {
            "friday_date_ny": day.isoformat(),
            "anchor_16_00_ny_utc": utc_iso(anchor_ms),
            "entry_price_prior_minute_close": prior["close"] if prior else None,
        }
        for hours in HORIZONS_HOURS:
            key = f"{hours}h"
            result = (
                {"valid": False, "reason": "missing_prior_minute_close"}
                if prior is None
                else _horizon_observation(by_ts, anchor_ms, prior["close"], hours)
            )
            event[f"valid_{key}"] = result["valid"]
            if result["valid"]:
                event[f"return_{key}_pct"] = result["return_pct"]
                event[f"max_favorable_{key}_pct"] = result["max_favorable_excursion_pct"]
                event[f"max_adverse_{key}_pct"] = result["max_adverse_excursion_pct"]
            else:
                event[f"reason_{key}"] = result["reason"]
        observations.append(event)
        day += timedelta(days=7)

    horizon_summaries = {}
    for hours in HORIZONS_HOURS:
        key = f"{hours}h"
        selected = [o for o in observations if o.get(f"valid_{key}")]
        returns = [o[f"return_{key}_pct"] for o in selected]
        wins = sum(value > 0 for value in returns)
        costs = {}
        for slip in SLIPPAGE_SCENARIOS_BPS:
            net_values = [
                net_return_pct(
                    o["entry_price_prior_minute_close"],
                    o["entry_price_prior_minute_close"] * (1 + o[f"return_{key}_pct"] / 100),
                    fee_rate,
                    slip,
                )
                for o in selected
            ]
            costs[str(slip)] = {
                "mean_net_return_pct": mean(net_values) if net_values else None,
                "median_net_return_pct": median(net_values) if net_values else None,
                "positive_net_observations": sum(value > 0 for value in net_values),
                "net_win_rate_pct": 100 * sum(value > 0 for value in net_values) / len(net_values) if net_values else None,
            }
        mfe = [o[f"max_favorable_{key}_pct"] for o in selected]
        mae = [o[f"max_adverse_{key}_pct"] for o in selected]
        horizon_summaries[key] = {
            "observations": len(returns),
            "excluded_fridays": len(observations) - len(returns),
            "positive_close_count": wins,
            "negative_close_count": sum(value < 0 for value in returns),
            "flat_close_count": sum(value == 0 for value in returns),
            "win_rate_pct": 100 * wins / len(returns) if returns else None,
            "win_rate_95pct_wilson_interval_pct": _wilson_interval(wins, len(returns)),
            "mean_return_pct": mean(returns) if returns else None,
            "mean_return_95pct_normal_approx_interval_pct": _mean_interval(returns),
            "median_return_pct": median(returns) if returns else None,
            "stddev_return_pct": stdev(returns) if len(returns) > 1 else None,
            "best_return_pct": max(returns) if returns else None,
            "worst_return_pct": min(returns) if returns else None,
            "mean_max_favorable_excursion_pct": mean(mfe) if mfe else None,
            "median_max_favorable_excursion_pct": median(mfe) if mfe else None,
            "mean_max_adverse_excursion_pct": mean(mae) if mae else None,
            "median_max_adverse_excursion_pct": median(mae) if mae else None,
            "net_cost_scenarios": costs,
        }

    deltas = [b["ts"] - a["ts"] for a, b in zip(rows, rows[1:])]
    summary = {
        "symbol": "HYPE",
        "market": "spot",
        "timeframe": "1m",
        "timezone": "America/New_York",
        "event_definition": "Friday 16:00 America/New_York; entry reference is the close of the 15:59 candle; horizons exit at the close of the final minute candle in each window",
        "fee_rate_per_side": fee_rate,
        "slippage_scenarios_bps_per_side": list(SLIPPAGE_SCENARIOS_BPS),
        "data": {
            "candles": len(rows),
            "first_candle_utc": utc_iso(first_ts),
            "last_candle_utc": utc_iso(last_ts),
            "irregular_or_missing_intervals": sum(delta != STEP_MS for delta in deltas),
            "largest_observed_interval_minutes": max(deltas, default=STEP_MS) / STEP_MS,
        },
        "horizons": horizon_summaries,
        "caveats": [
            "Only fully observed, contiguous windows are included for each horizon; missing candles are never interpolated.",
            "MFE/MAE use candle highs/lows and do not imply executable fills.",
            "Net returns are theoretical round trips using the stated fee and slippage assumptions; actual spread, depth and market impact are unknown.",
            "The mean confidence interval is a normal approximation and is descriptive; repeated weekly observations are not necessarily independent.",
            "This is a single preselected time-window analysis, not evidence of a tradable edge or a guarantee of future returns.",
        ],
    }
    return summary, observations


def write_outputs(summary: dict, observations: list[dict], output_dir: Path) -> None:
    output_dir.mkdir(parents=True, exist_ok=True)
    (output_dir / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    path = output_dir / "friday_observations.csv"
    fields = sorted({key for row in observations for key in row})
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        writer.writerows(observations)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, default=Path("data/hype_usdc_1m.csv"))
    parser.add_argument("--output-dir", type=Path, default=Path("results/friday-window"))
    parser.add_argument("--fee-rate", type=float, default=float(os.getenv("FEE_RATE", str(DEFAULT_FEE_RATE))))
    args = parser.parse_args()
    if not 0 <= args.fee_rate < 1:
        parser.error("--fee-rate must be between 0 and 1")
    rows = load_candles(args.input)
    summary, observations = analyze_rows(rows, args.fee_rate)
    write_outputs(summary, observations, args.output_dir)
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
