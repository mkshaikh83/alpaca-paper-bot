"""strategy_study.py: hand-built daily scenarios plus a synthetic end-to-end run."""
import os
import sys
import tempfile
import unittest

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.dirname(__file__))

import strategy_study                                   # noqa: E402
import strategy_library as sl                           # noqa: E402
from exit_policy import ExitSettings                    # noqa: E402
from test_backtester import synthetic                   # noqa: E402

P = sl.params_from()
GUARD = ExitSettings()


def daily(close, spread=1.0, opens=None):
    close = np.asarray(close, dtype=float)
    opens = close if opens is None else np.asarray(opens, dtype=float)
    return pd.DataFrame({"open": opens, "high": np.maximum(opens, close) + spread / 2, "low": np.minimum(opens, close) - spread / 2,
                         "close": close, "volume": 1e6}, index=pd.bdate_range("2025-01-02", periods=len(close)))


class SimulateTests(unittest.TestCase):
    def test_donchian_buys_the_open_after_a_breakout_close(self):
        c = [100.0] * 30 + [103.0] + [104.0] * 5
        t = strategy_study.simulate("X", daily(c), "donchian", P, GUARD)
        self.assertEqual(len(t), 1)
        self.assertEqual(t[0]["entry_time"], daily(c).index[31], "signal at day 30's close trades day 31's open")
        self.assertEqual(t[0]["entry_px"], 104.0)

    def test_strategy_exit_waits_for_profit_with_the_guard_and_not_without(self):
        # Wide daily range: ATR stop ~87. The 10% floor is switched off so only the loss guard differs.
        c = [100.0] * 30 + [106.0, 107.0, 107.0, 95.0, 95.0, 95.0, 110.0, 110.0]
        d = daily(c, spread=8.0)
        guarded = strategy_study.simulate("X", d, "donchian", P, ExitSettings(max_loss_pct=0))
        loose = strategy_study.simulate("X", d, "donchian", P, ExitSettings(max_loss_pct=0, protect_signal_exit_at_loss=False))
        self.assertEqual((loose[0]["exit_reason"], loose[0]["exit_px"]), ("strategy", 95.0))
        self.assertNotEqual(guarded[0]["exit_px"], 95.0, "a breakdown below entry must not be sold by the guarded version")

    def test_stop_applies_to_every_strategy(self):
        c = [100.0] * 30 + [103.0, 104.0] + [104.0] * 3
        opens = list(c)
        opens[33] = 80.0                                          # gap far below every stop
        t = strategy_study.simulate("X", daily(c, opens=opens), "donchian", P, GUARD)
        self.assertTrue(t[0]["exit_reason"].endswith("-gap"))
        self.assertEqual(t[0]["exit_px"], 80.0)

    def test_no_immediate_reentry_after_a_stop_unless_allowed(self):
        # sma_adx stays 'BUY' through the dip, so without the rule it buys back the very next morning
        c = list(100 + np.arange(80) * 1.0)
        opens = list(c)
        opens[70] = 100.0                                         # a deep gap down through every stop on day 70
        d = daily(c, spread=4.0, opens=opens)
        fresh = strategy_study.simulate("X", d, "sma_adx", P, GUARD)
        loose = strategy_study.simulate("X", d, "sma_adx", P, GUARD, fresh_signal_after_stop=False)
        self.assertTrue(any(t["exit_reason"].startswith("stop") for t in loose))
        self.assertGreater(len(loose), len(fresh), "without the rule it re-enters after the stop")
        stop_day = next(t["exit_time"] for t in fresh if t["exit_reason"].startswith("stop"))
        self.assertFalse(any(t["entry_time"] > stop_day for t in fresh), "the trend never switched off, so no re-entry")

    def test_signal_comes_from_the_previous_close_only(self):
        c = [100.0] * 30 + [103.0]                                # breakout on the LAST bar: nothing to trade yet
        self.assertEqual(strategy_study.simulate("X", daily(c), "donchian", P, GUARD), [])


class EndToEnd(unittest.TestCase):
    def test_full_run_compares_every_strategy(self):
        with tempfile.TemporaryDirectory() as tmp:
            data, out = os.path.join(tmp, "d"), os.path.join(tmp, "o")
            os.makedirs(data)
            for i, s in enumerate(("AAA", "BBB")):
                synthetic(s, data, days=520, seed=50 + i)
            self.assertEqual(strategy_study.main(["--symbols", "AAA,BBB", "--data-dir", data, "--out", out]), 0)
            with open(os.path.join(out, "report.md"), encoding="utf-8") as fh:
                text = fh.read()
            for s in sl.STRATEGIES.values():
                self.assertIn(s.name, text)
            tr = pd.read_csv(os.path.join(out, "trades.csv"))
            self.assertEqual(set(tr["strategy"]), set(sl.STRATEGIES), "every strategy traded on 2 years of data")

    def test_unknown_strategy_is_rejected(self):
        with self.assertRaises(SystemExit):
            strategy_study.main(["--symbols", "AAA", "--strategies", "martingale"])


if __name__ == "__main__":
    unittest.main()
