"""Pure tests for exit_policy.py (the rules shared by the live bot and the exit study)."""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))

from exit_policy import ExitSettings, load_settings, signal_exit_allowed, stop_hit, stop_levels  # noqa: E402


class StopLevelTests(unittest.TestCase):
    def test_spcx_case_the_max_loss_floor_binds_before_a_wide_atr_stop(self):
        # SPCX: entered at 144.75, sold at 124.90 (-13.7%). Its stop was beyond that, so ATR was at least ~7.94.
        lv = stop_levels(144.75, 8.5, 144.75, ExitSettings())
        self.assertAlmostEqual(lv.atr_stop, 123.5)
        self.assertAlmostEqual(lv.effective, 130.275)
        self.assertEqual(lv.binding, "max-loss")
        self.assertTrue(stop_hit(130.0, lv))
        self.assertFalse(stop_hit(131.0, lv))

    def test_a_calm_stock_keeps_its_atr_stop(self):
        lv = stop_levels(100.0, 1.0, 100.0, ExitSettings())
        self.assertEqual((lv.effective, lv.binding), (97.5, "atr"))

    def test_trailing_follows_the_high_and_never_falls(self):
        s = ExitSettings(trailing_atr_mult=2.0)
        levels = [stop_levels(100.0, 3.0, hw, s).effective for hw in (100, 110, 125, 125, 140)]
        self.assertEqual(levels, sorted(levels))
        self.assertEqual(stop_levels(100.0, 3.0, 125.0, s).binding, "trailing")
        self.assertAlmostEqual(stop_levels(100.0, 3.0, 125.0, s).effective, 119.0)

    def test_effective_stop_is_never_below_the_atr_stop(self):
        s = ExitSettings(trailing_atr_mult=6.0, max_loss_pct=50)               # both looser than the ATR stop
        lv = stop_levels(100.0, 2.0, 100.0, s)
        self.assertEqual((lv.effective, lv.binding), (95.0, "atr"))

    def test_disabled_floors_are_ignored(self):
        lv = stop_levels(100.0, 10.0, 130.0, ExitSettings(max_loss_pct=0, trailing_atr_mult=0))
        self.assertEqual((lv.effective, lv.max_loss, lv.trailing), (75.0, None, None))

    def test_high_water_below_entry_is_treated_as_entry(self):
        a = stop_levels(100.0, 2.0, 90.0, ExitSettings(trailing_atr_mult=1.0)).trailing
        self.assertEqual(a, 98.0)


class SignalExitTests(unittest.TestCase):
    S = ExitSettings()

    def test_blocked_at_a_loss_allowed_at_a_profit_and_at_break_even(self):
        self.assertFalse(signal_exit_allowed(99.99, 100.0, self.S)[0])
        self.assertTrue(signal_exit_allowed(100.0, 100.0, self.S)[0])
        self.assertTrue(signal_exit_allowed(104.0, 100.0, self.S)[0])

    def test_minimum_profit_threshold(self):
        s = ExitSettings(min_exit_profit_pct=1.0)
        self.assertFalse(signal_exit_allowed(100.5, 100.0, s)[0])
        self.assertTrue(signal_exit_allowed(101.0, 100.0, s)[0])

    def test_protection_off_or_unknown_entry_allows_the_exit(self):
        self.assertTrue(signal_exit_allowed(50.0, 100.0, ExitSettings(protect_signal_exit_at_loss=False))[0])
        self.assertTrue(signal_exit_allowed(50.0, None, self.S)[0])

    def test_explanation_mentions_the_percentage(self):
        ok, why = signal_exit_allowed(95.0, 100.0, self.S)
        self.assertFalse(ok)
        self.assertIn("-5.00%", why)


class LoadSettingsTests(unittest.TestCase):
    def test_reads_all_four_settings_and_the_stop_multiplier(self):
        values = {"protect_signal_exit_at_loss": False, "min_exit_profit_pct": 0.5, "max_loss_pct": 8.0, "trailing_atr_mult": 3.0}
        s = load_settings(lambda k, d, c: values[k], 2.0)
        self.assertEqual((s.stop_mult, s.protect_signal_exit_at_loss, s.min_exit_profit_pct, s.max_loss_pct, s.trailing_atr_mult),
                         (2.0, False, 0.5, 8.0, 3.0))


if __name__ == "__main__":
    unittest.main()
