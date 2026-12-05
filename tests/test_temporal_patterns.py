import unittest
from datetime import date, datetime, timezone

from scripts.analyze_friday_window import analyze_rows, friday_anchor_ms, net_return_pct


def candle(ts, price=100.0, high=None, low=None, close=None):
    close = price if close is None else close
    high = max(price, close) if high is None else high
    low = min(price, close) if low is None else low
    return {"ts": ts, "open": price, "high": high, "low": low, "close": close}


class FridayWindowTests(unittest.TestCase):
    def test_friday_anchor_respects_us_dst(self):
        winter = friday_anchor_ms(date(2026, 1, 2))
        summer = friday_anchor_ms(date(2026, 7, 3))
        self.assertEqual(datetime.fromtimestamp(winter / 1000, timezone.utc).isoformat(), "2026-01-02T21:00:00+00:00")
        self.assertEqual(datetime.fromtimestamp(summer / 1000, timezone.utc).isoformat(), "2026-07-03T20:00:00+00:00")

    def test_returns_and_excursions_use_complete_minute_window(self):
        anchor = friday_anchor_ms(date(2026, 1, 2))
        rows = [candle(ts) for ts in range(anchor - 60_000, anchor + 6 * 60 * 60_000, 60_000)]
        rows[60]["close"] = 101.0
        rows[60]["high"] = 101.0
        rows[180]["close"] = 100.5
        rows[180]["high"] = 100.5
        rows[360]["high"] = 103.0
        rows[360]["low"] = 98.0
        rows[360]["close"] = 102.0
        summary, observations = analyze_rows(rows, fee_rate=0)
        event = observations[0]
        self.assertTrue(event["valid_1h"])
        self.assertTrue(event["valid_6h"])
        self.assertAlmostEqual(event["return_1h_pct"], 1.0)
        self.assertAlmostEqual(event["return_6h_pct"], 2.0)
        self.assertAlmostEqual(event["max_favorable_6h_pct"], 3.0)
        self.assertAlmostEqual(event["max_adverse_6h_pct"], -2.0)
        self.assertEqual(summary["horizons"]["6h"]["observations"], 1)

    def test_gap_invalidates_only_horizons_crossing_it(self):
        anchor = friday_anchor_ms(date(2026, 1, 2))
        missing = anchor + 90 * 60_000
        rows = [candle(ts) for ts in range(anchor - 60_000, anchor + 6 * 60 * 60_000, 60_000) if ts != missing]
        summary, observations = analyze_rows(rows)
        event = observations[0]
        self.assertTrue(event["valid_1h"])
        self.assertFalse(event["valid_2h"])
        self.assertFalse(event["valid_6h"])
        self.assertEqual(summary["horizons"]["1h"]["observations"], 1)
        self.assertEqual(summary["horizons"]["6h"]["observations"], 0)

    def test_fees_and_slippage_reduce_net_return(self):
        gross = net_return_pct(100, 102, 0, 0)
        net = net_return_pct(100, 102, 0.000665, 0.5)
        self.assertGreater(gross, net)
        self.assertGreater(net, 0)


if __name__ == "__main__":
    unittest.main()
