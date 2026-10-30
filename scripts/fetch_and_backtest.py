#!/usr/bin/env python3
"""Fetch HYPE spot candles at a selectable interval and run a conservative +/-3% backtest."""
from __future__ import annotations
import csv, json, os, sys, time
from datetime import datetime, timezone
from pathlib import Path
import requests

BASE = "https://data.vike.io"
SYMBOL = "HYPE"
MARKET = "spot"
INTERVAL = os.getenv("INTERVAL", "15m").strip()
INTERVAL_MS = {"1m": 60_000, "5m": 300_000, "15m": 900_000}
if INTERVAL not in INTERVAL_MS:
    raise ValueError(f"Unsupported INTERVAL={INTERVAL!r}; choose 1m, 5m or 15m")
STEP_MS = INTERVAL_MS[INTERVAL]
STEP_HOURS = STEP_MS / 3_600_000
LIMIT = 5000
EARLIEST = int(datetime(2025, 12, 31, 23, 59, tzinfo=timezone.utc).timestamp() * 1000)
OUT = Path(f"data/hype_usdc_{INTERVAL}.csv")

def iso(ts):
    return datetime.fromtimestamp(ts / 1000, tz=timezone.utc).isoformat()

def fetch():
    key = os.environ.get("VIKE_API_KEY")
    if not key:
        raise SystemExit("Missing VIKE_API_KEY environment secret")
    session = requests.Session()
    session.headers.update({"X-API-KEY": key, "Accept": "application/json"})
    start = EARLIEST
    all_rows = []
    seen = set()
    page = 0
    while True:
        page += 1
        params = {"symbol": SYMBOL, "market": MARKET, "interval": INTERVAL,
                  "start": start, "limit": LIMIT}
        response = session.get(f"{BASE}/v1/hyperliquid/ohlcv", params=params, timeout=90)
        if response.status_code == 429:
            wait = int(response.headers.get("Retry-After", "10"))
            print(f"Rate limited; waiting {wait}s", flush=True)
            time.sleep(wait)
            continue
        response.raise_for_status()
        payload = response.json()
        candles = payload.get("candles")
        if not isinstance(candles, list):
            raise RuntimeError(f"Unexpected Vike response: {json.dumps(payload)[:1000]}")
        if page == 1:
            print("API response:", {k: payload.get(k) for k in ("symbol","market","dex","interval","source","tz")}, flush=True)
        if not candles:
            break
        new = 0
        for c in candles:
            ts = int(c["ts"])
            if ts not in seen:
                seen.add(ts)
                all_rows.append({
                    "ts": ts, "datetime_utc": iso(ts),
                    "open": float(c["open"]), "high": float(c["high"]),
                    "low": float(c["low"]), "close": float(c["close"]),
                    "volume": float(c.get("volume", 0)),
                    "volume_usd": float(c.get("volume_usd", 0)),
                    "n_trades": int(c.get("n_trades", 0)),
                })
                new += 1
        last_ts = max(int(c["ts"]) for c in candles)
        print(f"Page {page}: {len(candles)} rows ({new} new), through {iso(last_ts)}", flush=True)
        if len(candles) < LIMIT or new == 0:
            break
        next_start = last_ts + STEP_MS
        if next_start <= start:
            raise RuntimeError("Pagination did not advance; stopping to prevent an infinite loop")
        start = next_start
        time.sleep(0.15)
    all_rows.sort(key=lambda r: r["ts"])
    if not all_rows:
        raise RuntimeError("Vike returned zero HYPE spot 15m candles. Check symbol/market and API access.")
    OUT.parent.mkdir(parents=True, exist_ok=True)
    with OUT.open("w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(all_rows[0].keys()))
        writer.writeheader()
        writer.writerows(all_rows)
    gaps = [(b["ts"] - a["ts"]) // STEP_MS for a,b in zip(all_rows, all_rows[1:]) if b["ts"] - a["ts"] != STEP_MS]
    print(f"Saved {len(all_rows)} candles: {iso(all_rows[0]['ts'])} → {iso(all_rows[-1]['ts'])}", flush=True)
    print(f"Missing-interval gaps: {len(gaps)}", flush=True)
    return all_rows, gaps

def backtest(rows, gaps):
    drop = float(os.getenv("DROP_PCT", "0.03"))
    take = float(os.getenv("TAKE_PCT", "0.03"))
    fee = float(os.getenv("FEE_RATE", "0"))
    slip = float(os.getenv("SLIPPAGE_BPS", "0")) / 10000.0
    if not (0 < drop < 1 and 0 < take < 1 and fee >= 0 and 0 <= slip < 1):
        raise ValueError("Invalid strategy/cost parameters")
    hwm = rows[0]["high"]
    entry = None
    trades = []
    ambiguous = []
    equity_gross = 1.0
    equity_net = 1.0
    # The first candle seeds the high-water mark. For each later flat candle,
    # test its low against the high-water mark from prior candles BEFORE
    # incorporating that candle's high; this avoids assuming high-before-low.
    for i, c in enumerate(rows[1:], start=1):
        if entry is None:
            trigger = hwm * (1 - drop)
            if c["low"] <= trigger:
                entry = {"index": i, "ts": c["ts"], "price": trigger, "hwm": hwm}
                # Intrabar order of high and low is unknown; never exit on entry candle.
                if c["high"] >= trigger * (1 + take):
                    ambiguous.append({"ts": c["ts"], "reason": "entry and target both touched in same candle"})
            else:
                hwm = max(hwm, c["high"])
        else:
            target = entry["price"] * (1 + take)
            if c["high"] >= target:
                exit_price = target
                gross_return = exit_price / entry["price"] - 1
                buy_fill = entry["price"] * (1 + slip)
                sell_fill = exit_price * (1 - slip)
                net_return = (sell_fill / buy_fill) * ((1 - fee) ** 2) - 1
                equity_gross *= 1 + gross_return
                equity_net *= 1 + net_return
                trades.append({
                    "entry_time_utc": iso(entry["ts"]), "exit_time_utc": iso(c["ts"]),
                    "entry_price": entry["price"], "exit_price": exit_price,
                    "holding_candles": i - entry["index"],
                    "holding_hours": (i - entry["index"]) * STEP_HOURS,
                    "gross_return_pct": gross_return * 100,
                    "net_return_pct": net_return * 100,
                    "entry_hwm": entry["hwm"],
                })
                hwm = exit_price
                entry = None
    OUT_TRADES = Path("results/trades.csv")
    OUT_TRADES.parent.mkdir(parents=True, exist_ok=True)
    fields = list(trades[0].keys()) if trades else ["entry_time_utc","exit_time_utc","entry_price","exit_price","holding_candles","holding_hours","gross_return_pct","net_return_pct","entry_hwm"]
    with OUT_TRADES.open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields); w.writeheader(); w.writerows(trades)
    avg_hold = sum(t["holding_hours"] for t in trades) / len(trades) if trades else None
    summary = {
        "symbol": SYMBOL, "market": MARKET, "interval": INTERVAL,
        "candles": len(rows), "first_candle_utc": iso(rows[0]["ts"]), "last_candle_utc": iso(rows[-1]["ts"]),
        "missing_interval_gaps": len(gaps), "gap_sizes_intervals": gaps[:100],
        "strategy": {"entry_drop_pct": drop*100, "take_profit_pct": take*100, "one_position_at_a_time": True},
        "cost_assumptions": {"fee_rate_per_side": fee, "slippage_bps_per_side": slip*10000},
        "completed_trades": len(trades), "average_holding_hours": avg_hold,
        "gross_equity_multiple": equity_gross, "gross_total_return_pct": (equity_gross-1)*100,
        "net_equity_multiple": equity_net, "net_total_return_pct": (equity_net-1)*100,
        "open_position": None if entry is None else {
            "entry_time_utc": iso(entry["ts"]), "entry_price": entry["price"],
            "last_close": rows[-1]["close"], "unrealized_return_pct": (rows[-1]["close"]/entry["price"]-1)*100,
            "holding_hours": (len(rows)-1-entry["index"])*STEP_HOURS
        },
        "ambiguous_entry_candles": ambiguous,
        "execution_note": "OHLCV cannot establish intrabar sequence; entries are at threshold and same-candle take-profit is disallowed. Fee and slippage assumptions are applied on both sides."
    }
    Path("results").mkdir(exist_ok=True)
    Path("results/summary.json").write_text(json.dumps(summary, indent=2))
    print(json.dumps(summary, indent=2), flush=True)

if __name__ == "__main__":
    rows, gaps = fetch()
    backtest(rows, gaps)
