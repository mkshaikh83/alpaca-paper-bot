"""Hand-built daily scenarios for exit_study.simulate(), plus one synthetic end-to-end run."""
import os
import sys
import tempfile
import unittest

import pandas as pd

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.dirname(__file__))

import exit_study                                   # noqa: E402
from exit_policy import ExitSettings                # noqa: E402
from test_backtester import synthetic               # noqa: E402


def daily(rows):
    """rows = [(open, high, low, close, signal, atr), ...] on consecutive business days."""
    idx = pd.bdate_range("2026-01-05", periods=len(rows))
    return pd.DataFrame(rows, columns=["open", "high", "low", "close", "signal", "atr"], index=idx)


OLD = ExitSettings(protect_signal_exit_at_loss=False, max_loss_pct=0.0)
GUARD = ExitSettings(protect_signal_exit_at_loss=True, max_loss_pct=10.0)

# day0 gives the BUY signal; day1 opens at 100 (entry), ATR 2 -> ATR stop 95, 10% floor 90
BASE = [(100, 101, 99, 100, "BUY", 2.0), (100, 101, 99, 100, "HOLD", 2.0)]


class SimulateTests(unittest.TestCase):
    def test_old_exit_sells_a_loss_on_the_signal_but_the_guard_holds_then_sells_in_profit(self):
        # A SELL signal seen at one day's close is acted on at the NEXT open.
        rows = BASE + [(97, 98, 96, 97, "SELL", 2.0),       # day2: SELL signal set at this close
                       (97, 98, 96, 97, "SELL", 2.0),       # day3 opens 97 (a 3% loss): the old rule sells here
                       (97, 99, 96, 98, "SELL", 2.0),       # day4 opens 97: still a loss, the guard holds
                       (103, 104, 102, 103, "SELL", 2.0),   # day5 opens 103: in profit, the guard now sells
                       (103, 104, 102, 103, "HOLD", 2.0)]
        old = exit_study.simulate("X", daily(rows), OLD, "old")
        guard = exit_study.simulate("X", daily(rows), GUARD, "guard")
        self.assertEqual((old[0]["exit_reason"], old[0]["exit_px"]), ("strategy", 97.0))
        self.assertEqual((guard[0]["exit_reason"], guard[0]["exit_px"]), ("strategy", 103.0))

    def test_gap_through_the_stop_fills_at_the_open(self):
        rows = BASE + [(88, 89, 85, 86, "HOLD", 2.0), (86, 87, 85, 86, "HOLD", 2.0)]
        t = exit_study.simulate("X", daily(rows), GUARD, "p")
        self.assertEqual((t[0]["exit_reason"], t[0]["exit_px"]), ("stop-gap", 88.0))        # ATR stop 95 is the higher floor, gapped through at 88

    def test_intraday_stop_fills_at_the_stop_price(self):
        rows = BASE + [(99, 100, 94, 96, "HOLD", 2.0), (96, 97, 95, 96, "HOLD", 2.0)]
        t = exit_study.simulate("X", daily(rows), GUARD, "p")
        self.assertEqual((t[0]["exit_reason"], t[0]["exit_px"]), ("stop", 95.0))

    def test_max_loss_floor_binds_when_the_atr_stop_is_wider(self):
        rows = [(100, 101, 99, 100, "BUY", 8.0), (100, 101, 99, 100, "HOLD", 8.0),     # ATR stop would be 80, floor 90
                (99, 100, 89, 91, "HOLD", 8.0), (91, 92, 90, 91, "HOLD", 8.0)]
        t = exit_study.simulate("X", daily(rows), GUARD, "p")
        self.assertEqual((t[0]["exit_reason"], t[0]["exit_px"]), ("stop-max-loss", 90.0))
        t_old = exit_study.simulate("X", daily(rows), OLD, "p")
        self.assertEqual(t_old[0]["exit_reason"], "end-of-data", "without the floor the wide ATR stop is never reached")

    def test_trailing_stop_locks_in_a_gain(self):
        trail = ExitSettings(protect_signal_exit_at_loss=True, max_loss_pct=10.0, trailing_atr_mult=2.0)
        rows = BASE + [(101, 112, 100, 111, "HOLD", 2.0),   # runs to 112
                       (111, 120, 110, 119, "HOLD", 2.0),   # high 120 -> trail 120 - 2*2 = 116
                       (118, 119, 115, 116, "HOLD", 2.0),   # low 115 <= 116: out at 116, a gain
                       (116, 117, 115, 116, "HOLD", 2.0)]
        t = exit_study.simulate("X", daily(rows), trail, "p")
        self.assertEqual((t[0]["exit_reason"], t[0]["exit_px"]), ("stop-trailing", 116.0))
        no_trail = exit_study.simulate("X", daily(rows), GUARD, "p")
        self.assertEqual(no_trail[0]["exit_reason"], "end-of-data")

    def test_no_reentry_on_the_day_of_a_stop_out(self):
        rows = [(100, 101, 99, 100, "BUY", 2.0), (100, 101, 94, 96, "BUY", 2.0), (96, 97, 95, 96, "BUY", 2.0)]
        t = exit_study.simulate("X", daily(rows), GUARD, "p")
        self.assertEqual(t[0]["exit_reason"], "stop")
        self.assertEqual(str(t[1]["entry_time"].date()), str(daily(rows).index[2].date()), "re-enters the NEXT day, not the same one")

    def test_signal_comes_from_the_previous_day_only(self):
        rows = [(100, 101, 99, 100, "HOLD", 2.0), (100, 101, 99, 100, "BUY", 2.0), (100, 101, 99, 100, "HOLD", 2.0)]
        t = exit_study.simulate("X", daily(rows), GUARD, "p")
        self.assertEqual(str(t[0]["entry_time"].date()), str(daily(rows).index[2].date()), "a BUY seen at day1's close trades day2")


class EndToEnd(unittest.TestCase):
    def test_full_run_writes_a_report_with_every_policy(self):
        with tempfile.TemporaryDirectory() as tmp:
            data, out = os.path.join(tmp, "d"), os.path.join(tmp, "o")
            os.makedirs(data)
            for i, s in enumerate(("AAA", "BBB")):
                synthetic(s, data, days=500, seed=30 + i)
            self.assertEqual(exit_study.main(["--symbols", "AAA,BBB", "--data-dir", data, "--out", out]), 0)
            with open(os.path.join(out, "report.md"), encoding="utf-8") as fh:
                text = fh.read()
            for name in exit_study.POLICIES:
                self.assertIn(name, text)
            tr = pd.read_csv(os.path.join(out, "trades.csv"))
            self.assertGreater(len(tr), 0)
            # identical entries for every policy: the first trade of each policy starts on the same day
            firsts = tr.sort_values("entry_time").groupby(["symbol", "strategy"]).first()["entry_time"].unstack()
            self.assertTrue((firsts.nunique(axis=1) == 1).all())

    def test_missing_data_gives_a_clear_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(FileNotFoundError):
                exit_study.main(["--symbols", "ZZZ", "--data-dir", tmp, "--out", tmp])


if __name__ == "__main__":
    unittest.main()
