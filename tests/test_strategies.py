"""
Switchable strategies: the pure rules in strategy_library.py, the global / per-symbol choice in the database,
and the dashboard API. The live-loop behaviour (who owns an exit after a switch) is in test_main_loop.py.

Run from the project root:   python3 -m unittest discover -s tests -v
"""
import base64
import os
import sys
import tempfile
import unittest

import numpy as np
import pandas as pd

_TMP = tempfile.mkdtemp()
os.environ.setdefault("ALPACA_DB_PATH", os.path.join(_TMP, "data", "alpaca.db"))
os.environ.setdefault("DASHBOARD_BASE_PATH", "/alpaca")
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))

import database             # noqa: E402
import strategy_library as sl  # noqa: E402

database.initialize()
P = sl.params_from()


def bars(close, spread=1.0):
    close = pd.Series(np.asarray(close, dtype=float))
    idx = pd.bdate_range("2025-01-02", periods=len(close))
    return pd.DataFrame({"open": close.values, "high": close.values + spread / 2, "low": close.values - spread / 2,
                         "close": close.values, "volume": 1e6}, index=idx)


def prepared(close, spread=1.0):
    return sl.add_base_indicators(bars(close, spread), P)


class BaseIndicatorTests(unittest.TestCase):
    def test_same_arithmetic_as_the_original_strategy_module(self):
        import strategy
        rng = np.random.default_rng(4)
        for _ in range(5):
            c = 100 * np.exp(np.cumsum(rng.normal(0.0005, 0.015, 300)))
            d = bars(c, spread=2.0)
            mine = sl.add_base_indicators(d, P)
            ref = strategy.add_adx(strategy.add_moving_averages(d))
            for col in ("sma_short", "sma_long", "atr", "adx"):
                a, b = mine[col].to_numpy(), ref[col].to_numpy()
                self.assertTrue(np.array_equal(np.isnan(a), np.isnan(b)), col)
                self.assertTrue(np.allclose(a[~np.isnan(a)], b[~np.isnan(b)]), col)

    def test_rsi_matches_a_hand_calculation(self):
        c = pd.Series([10, 11, 10, 12, 11.0])
        r = sl.rsi(c, 2)
        # Wilder smoothing (alpha = 1/n), seeded with the first change, the same convention as the ATR/ADX code
        diffs = np.diff(c.values)
        g, l = max(diffs[0], 0), max(-diffs[0], 0)
        for d in diffs[1:]:
            g = g + 0.5 * (max(d, 0) - g)
            l = l + 0.5 * (max(-d, 0) - l)
        self.assertAlmostEqual(r.iloc[-1], 100 - 100 / (1 + g / l))
        self.assertTrue(r.iloc[:2].isna().all())


class SmaAdxIsUnchanged(unittest.TestCase):
    """The default strategy must make exactly the decisions the bot always made."""

    def old_rule(self, last):
        if last["adx"] < P["adx_threshold"]:
            return "HOLD"
        return "BUY" if last["sma_short"] > last["sma_long"] else "SELL"

    def test_decisions_match_the_old_inline_rule_flat_and_holding(self):
        rng = np.random.default_rng(7)
        checked = 0
        for seed in range(6):
            rng = np.random.default_rng(seed)
            df = prepared(100 * np.exp(np.cumsum(rng.normal(0.0004, 0.02, 220))), spread=2.0)
            for k in range(60, len(df)):
                window = df.iloc[:k + 1]
                old = self.old_rule(window.iloc[-1])
                flat = sl.decide(window, "sma_adx", P, holding=False).signal
                held = sl.decide(window, "sma_adx", P, holding=True).signal
                self.assertEqual(flat, old)
                self.assertEqual(held, "SELL" if old == "SELL" else "HOLD")
                checked += 1
        self.assertGreater(checked, 900)

    def test_unknown_or_empty_key_falls_back_to_the_default(self):
        self.assertEqual(sl.resolve("nonsense"), "sma_adx")
        self.assertEqual(sl.resolve(None), "sma_adx")


class DonchianTests(unittest.TestCase):
    def test_breakout_buys_and_breakdown_sells(self):
        base = [100.0] * 30
        df = prepared(base + [103.0])                              # close above the 20-day high (100.5)
        self.assertEqual(sl.decide(df, "donchian", P, holding=False).signal, "BUY")
        self.assertEqual(sl.decide(prepared(base + [100.2]), "donchian", P, holding=False).signal, "HOLD")
        down = prepared(base + [98.0])                             # close below the 10-day low (99.5)
        self.assertEqual(sl.decide(down, "donchian", P, holding=True).signal, "SELL")
        self.assertEqual(sl.decide(down, "donchian", P, holding=False).signal, "HOLD", "flat: no position to sell")

    def test_channel_excludes_todays_bar(self):
        # if today's own high counted, a close could never exceed the channel
        df = prepared([100.0] * 25 + [101.0], spread=0.2)
        self.assertEqual(sl.decide(df, "donchian", P, holding=False).signal, "BUY")


class Rsi2Tests(unittest.TestCase):
    def uptrend(self, n=230):
        return list(100 + np.arange(n) * 0.3)

    def test_dip_in_an_uptrend_buys_and_the_bounce_sells(self):
        c = self.uptrend() + [150.0, 147.0]                        # two down days: RSI(2) collapses, still above SMA200
        df = prepared(c)
        r = sl.rsi(df["close"], 2).iloc[-1]
        self.assertLess(r, 10)
        self.assertEqual(sl.decide(df, "rsi2", P, holding=False).signal, "BUY")
        bounce = prepared(c + [165.0])                             # above the 5-day SMA (159.8)
        self.assertEqual(sl.decide(bounce, "rsi2", P, holding=True).signal, "SELL")
        self.assertEqual(sl.decide(prepared(c + [148.0]), "rsi2", P, holding=True).signal, "HOLD")   # below SMA5 (156.4)

    def test_no_buy_below_the_200_day_sma(self):
        c = list(300 - np.arange(230) * 0.5) + [180.0, 176.0]      # a dip, but in a downtrend
        self.assertEqual(sl.decide(prepared(c), "rsi2", P, holding=False).signal, "HOLD")

    def test_needs_200_days_of_history(self):
        d = sl.decide(prepared(self.uptrend(150)), "rsi2", P, holding=True)
        self.assertEqual((d.signal, d.ready), ("HOLD", False))
        self.assertIn("not enough history", d.reason)


class MacdTests(unittest.TestCase):
    def test_rising_buys_and_rollover_sells(self):
        up = list(100 + np.arange(80) * 1.0)
        self.assertEqual(sl.decide(prepared(up), "macd", P, holding=False).signal, "BUY")
        roll = prepared(up + list(179 - np.arange(1, 8) * 3.0))
        self.assertEqual(sl.decide(roll, "macd", P, holding=True).signal, "SELL")

    def test_no_buy_while_macd_is_below_zero(self):
        down = list(200 - np.arange(80) * 1.0) + [121.0, 123.0]    # first uptick: MACD may cross its signal but is < 0
        self.assertEqual(sl.decide(prepared(down), "macd", P, holding=False).signal, "HOLD")


class FreshSignalTests(unittest.TestCase):
    def test_signal_must_have_been_off_on_or_after_the_stop_date(self):
        df = prepared([100.0] * 30 + [103.0, 101.0, 104.0])         # donchian entry: on, off, on for the last 3 bars
        d = [pd.Timestamp(t).date() for t in df.index]
        self.assertTrue(sl.fresh_signal_since(df, "donchian", P, d[-3]), "the off day after the stop resets it")
        self.assertFalse(sl.fresh_signal_since(df, "donchian", P, d[-1]), "only an 'on' day since the stop")
        up = prepared(list(100 + np.arange(120) * 1.0), spread=8.0)
        self.assertFalse(sl.fresh_signal_since(up, "sma_adx", P, pd.Timestamp(up.index[-10]).date()), "trend on throughout")

    def test_no_bars_since_the_stop_means_not_yet(self):
        df = prepared([100.0] * 30)
        later = (pd.Timestamp(df.index[-1]) + pd.Timedelta(days=1)).date()
        self.assertFalse(sl.fresh_signal_since(df, "donchian", P, later))


class HistoryAndParamsTests(unittest.TestCase):
    def test_history_days_cover_every_strategy(self):
        for k in sl.STRATEGIES:
            days = sl.history_days({k}, P)
            self.assertGreaterEqual(days * 252 / 365, sl.min_bars(k, P), k)
        self.assertGreater(sl.history_days({"rsi2"}, P), 300)
        self.assertLessEqual(sl.history_days({"sma_adx"}, P), 100, "the original strategy still asks for about 90 days")

    def test_params_layering_defaults_then_settings_then_symbol(self):
        settings = {"donchian_entry_days": 55, "adx_threshold": 30.0}
        p = sl.params_from({"adx_threshold": 20, "strategy": "x"}, lambda k, d, c: c(settings.get(k, d)))
        self.assertEqual((p["donchian_entry_days"], p["adx_threshold"], p["rsi_period"]), (55, 20.0, 2))

    def test_exit_notes_keep_the_original_label_for_sma_adx(self):
        self.assertEqual(sl.exit_note("sma_adx"), "strategy")
        self.assertEqual(sl.exit_note("donchian"), "strategy:donchian")

    def test_catalogue_lists_every_strategy_with_its_rules(self):
        keys = [s["key"] for s in sl.catalogue()]
        self.assertEqual(keys, list(sl.STRATEGIES))
        self.assertTrue(all(s["entry_rule"] and s["exit_rule"] for s in sl.catalogue()))


class DatabaseChoiceTests(unittest.TestCase):
    def setUp(self):
        with database.connect() as db:
            db.execute("DELETE FROM symbol_strategy_overrides")
            db.execute("DELETE FROM symbols")
            db.execute("INSERT INTO symbols(symbol,enabled,pool_limit,updated_at) VALUES('AAA',1,0,?)", (database.now(),))
            db.execute("UPDATE settings SET value='sma_adx' WHERE key='strategy'")

    def test_default_is_the_original_strategy(self):
        st = database.get_symbol_strategy("AAA")
        self.assertEqual((st["effective"]["strategy"], st["strategy_source"]), ("sma_adx", "global"))

    def test_global_then_symbol_choice_then_back_to_global(self):
        database.set_global_strategy("donchian")
        self.assertEqual(database.get_symbol_strategy("AAA")["effective"]["strategy"], "donchian")
        database.set_symbol_strategy_choice("AAA", "rsi2")
        st = database.get_symbol_strategy("AAA")
        self.assertEqual((st["effective"]["strategy"], st["strategy_source"]), ("rsi2", "symbol"))
        database.set_symbol_strategy_choice("AAA", None)
        self.assertEqual(database.get_symbol_strategy("AAA")["effective"]["strategy"], "donchian")

    def test_symbol_choice_does_not_disturb_sma_overrides(self):
        database.set_symbol_strategy("AAA", True, 10, 30, 20, 3.0)
        database.set_symbol_strategy_choice("AAA", "macd")
        st = database.get_symbol_strategy("AAA")
        self.assertEqual((st["effective"]["short_window"], st["effective"]["strategy"]), (10, "macd"))
        database.set_symbol_strategy("AAA", True, 12, 40, 20, 3.0)
        self.assertEqual(database.get_symbol_strategy("AAA")["effective"]["strategy"], "macd")

    def test_bad_values_are_rejected_or_ignored(self):
        with self.assertRaises(ValueError):
            database.set_global_strategy("martingale")
        with self.assertRaises(ValueError):
            database.set_symbol_strategy_choice("AAA", "martingale")
        with self.assertRaises(ValueError):
            database.set_symbol_strategy_choice("ZZZ", "rsi2")
        with database.connect() as db:                             # a hand-edited bad value must not break trading
            db.execute("UPDATE settings SET value='typo' WHERE key='strategy'")
        self.assertEqual(database.get_symbol_strategy("AAA")["effective"]["strategy"], "sma_adx")


class StrategyApiTests(unittest.TestCase):
    def setUp(self):
        DatabaseChoiceTests.setUp(self)
        from werkzeug.security import generate_password_hash
        database.set_credential("dashboard_username", "tester")
        database.set_credential("dashboard_password_hash", generate_password_hash("a-long-test-password"))
        import web_app
        from signin_helper import signed_in_client
        self.client = signed_in_client(web_app.app, "tester")
        self.h = {"X-Requested-With": "AlpacaAdmin"}

    def test_requires_auth(self):
        import web_app
        anon = web_app.app.test_client()
        self.assertEqual(anon.get("/alpaca/api/strategies").status_code, 401)
        self.assertEqual(anon.put("/alpaca/api/strategies/global", json={"strategy": "macd"}).status_code, 401)

    def test_list_switch_global_and_symbol_with_audit(self):
        r = self.client.get("/alpaca/api/strategies", headers=self.h).get_json()
        self.assertEqual((r["global"], len(r["strategies"])), ("sma_adx", 4))
        self.assertEqual(self.client.put("/alpaca/api/strategies/global", json={"strategy": "donchian"}, headers=self.h).status_code, 200)
        self.assertEqual(self.client.put("/alpaca/api/strategies/symbol/AAA", json={"strategy": "rsi2"}, headers=self.h).status_code, 200)
        r = self.client.get("/alpaca/api/strategies", headers=self.h).get_json()
        self.assertEqual(r["global"], "donchian")
        self.assertEqual({k: r["symbols"][0][k] for k in ("choice", "effective", "source")},
                         {"choice": "rsi2", "effective": "rsi2", "source": "symbol"})
        self.client.put("/alpaca/api/strategies/symbol/AAA", json={"strategy": None}, headers=self.h)
        self.assertEqual(self.client.get("/alpaca/api/strategies", headers=self.h).get_json()["symbols"][0]["effective"], "donchian")
        with database.connect() as db:
            actions = [row[0] for row in db.execute("SELECT action FROM configuration_audit ORDER BY id DESC LIMIT 3")]
        self.assertIn("strategy-change", actions)
        self.assertIn("symbol-strategy-change", actions)

    def test_invalid_requests_are_400(self):
        self.assertEqual(self.client.put("/alpaca/api/strategies/global", json={"strategy": "nope"}, headers=self.h).status_code, 400)
        self.assertEqual(self.client.put("/alpaca/api/strategies/symbol/AAA", json={"strategy": 5}, headers=self.h).status_code, 400)

    def test_strategy_parameters_and_loss_guard_are_editable_settings(self):
        r = self.client.put("/alpaca/api/admin/settings", headers=self.h,
                            json={"settings": {"donchian_entry_days": 55, "protect_signal_exit_at_loss": False}})
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
        self.assertEqual(database.get_setting("donchian_entry_days", 20, int), 55)
        self.assertFalse(database.get_setting("protect_signal_exit_at_loss", True, bool))
        bad = self.client.put("/alpaca/api/admin/settings", headers=self.h, json={"settings": {"macd_fast": 30, "macd_slow": 26}})
        self.assertEqual(bad.status_code, 400)
        self.client.put("/alpaca/api/admin/settings", headers=self.h,
                        json={"settings": {"donchian_entry_days": 20, "protect_signal_exit_at_loss": True}})


if __name__ == "__main__":
    unittest.main()
