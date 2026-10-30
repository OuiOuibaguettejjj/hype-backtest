import unittest
from scripts.compare_strategies import net_return, run_backtest, run_segmented_backtest, split_contiguous, wilder_atr


def candle(ts, open_, high, low, close):
    return {"ts": ts, "open": open_, "high": high, "low": low, "close": close}


class BacktestTests(unittest.TestCase):
    def test_wilder_atr_seed_and_smoothing(self):
        rows = [candle(i, 10, 11, 9, 10) for i in range(5)]
        atr = wilder_atr(rows, 3)
        self.assertIsNone(atr[2])
        self.assertAlmostEqual(atr[3], 2.0)
        self.assertAlmostEqual(atr[4], 2.0)

    def test_fees_and_slippage_reduce_return(self):
        gross = net_return(100, 103, 0, 0)
        net = net_return(100, 103, 0.000665, 0.5)
        self.assertGreater(gross, net)
        self.assertGreater(net, 0)

    def test_fixed_three_percent_entry_and_target(self):
        rows = [candle(0, 100, 100, 99, 100),
                candle(1, 99, 99, 96.9, 97),
                candle(2, 97, 100, 97, 99.9)]
        summary, trades = run_backtest(rows, "1m", "fixed_3pct", 0)
        self.assertEqual(summary["completed_trades"], 1)
        self.assertEqual(trades[0]["exit_reason"], "take_profit")
        self.assertAlmostEqual(trades[0]["entry_price"], 97)
        self.assertAlmostEqual(trades[0]["exit_price"], 97 * 1.03)

    def test_atr_strategy_uses_prior_completed_candle(self):
        rows = [candle(i, 100, 101, 99, 100) for i in range(725)]
        rows[721] = candle(721, 99, 99, 96.9, 97)
        rows[722] = candle(722, 97, 103, 97, 102)
        summary, trades = run_backtest(rows, "1m", "atr_no_protection", 0)
        self.assertEqual(summary["completed_trades"], 1)
        self.assertAlmostEqual(trades[0]["atr_at_entry"], 2.0)
        self.assertEqual(trades[0]["exit_reason"], "take_profit")


    def test_missing_intervals_split_data_without_aborting(self):
        rows = [
            candle(0, 100, 100, 99, 100),
            candle(60_000, 98, 99, 96.9, 97),
            candle(180_000, 98, 99, 97.5, 98),
            candle(240_000, 98, 100, 98, 99),
        ]
        segments, gaps = split_contiguous(rows, "1m")
        self.assertEqual([len(segment) for segment in segments], [2, 2])
        self.assertEqual(len(gaps), 1)
        self.assertEqual(gaps[0]["missing_intervals_estimate"], 1)

    def test_position_is_censored_at_gap_and_not_carried_forward(self):
        rows = [
            candle(0, 100, 100, 99, 100),
            candle(60_000, 98, 99, 96.9, 97),
            candle(180_000, 98, 99, 97.5, 98),
            candle(240_000, 98, 100, 98, 99),
        ]
        summary, trades = run_segmented_backtest(rows, "1m", "fixed_3pct", 0, 0)
                self.assertEqual(summary["gap_censored_positions_count"], 1)
        self.assertEqual(len(trades), 0)
        self.assertEqual(summary["gap_censored_positions"][0]["censor_reason"], "data_gap")


if __name__ == "__main__":
    unittest.main()
