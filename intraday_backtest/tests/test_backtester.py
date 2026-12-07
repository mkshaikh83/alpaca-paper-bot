"""
Tests for the intraday backtester, using small hand-built sessions so every fill price can be checked exactly,
plus one end-to-end run on synthetic data.   Run from the project folder:   py -m unittest discover -s tests -v
"""
import os
import sys
import tempfile
import unittest

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import metrics                                                                  # noqa: E402
import run_backtest                                                             # noqa: E402
from daily_signal import add_indicators                                         # noqa: E402
from data_io import NY, session_frame, split_sessions                          # noqa: E402
from strategies import Params, prior_daily, run_orb, run_trend, run_vwap_pullback  # noqa: E402


def day_df(date, bars, start="09:30"):
    """bars = [(o, h, l, c), ...] every 5 minutes from `start` New York time -> UTC-indexed frame."""
    t0 = pd.Timestamp(f"{date} {start}", tz=NY)
    idx = [(t0 + pd.Timedelta(minutes=5 * i)).tz_convert("UTC") for i in range(len(bars))]
    return pd.DataFrame(bars, columns=["open", "high", "low", "close"], index=pd.DatetimeIndex(idx, name="timestamp")).assign(volume=1000.0)


def sessions_of(*frames):
    return split_sessions(session_frame(pd.concat(frames)))


def flat_day(date, price=100.0, n=78, step=0.0):
    return day_df(date, [(price + step * i, price + step * i + 0.05, price + step * i - 0.05, price + step * i) for i in range(n)])


def daily(**rows):
    """daily(**{'2026-10-26': ('BUY', 2.0)}) -> frame indexed by date with signal/atr."""
    idx = pd.DatetimeIndex([pd.Timestamp(k) for k in rows])
    return pd.DataFrame({"signal": [v[0] for v in rows.values()], "atr": [v[1] for v in rows.values()]}, index=idx)


P = Params()


class DailySignalTests(unittest.TestCase):
    def test_uptrend_buys_after_warmup_and_holds_before(self):
        n = 150
        close = pd.Series(100 + np.arange(n) * 1.0 + np.sin(np.arange(n)) * 0.2)
        d = pd.DataFrame({"open": close, "high": close + 1, "low": close - 1, "close": close})
        out = add_indicators(d)
        self.assertTrue((out["signal"].iloc[:49] == "HOLD").all(), "must HOLD while the 50-day SMA warms up")
        self.assertEqual(out["signal"].iloc[-1], "BUY")

    def test_downtrend_sells(self):
        close = pd.Series(300 - np.arange(150) * 1.0)
        out = add_indicators(pd.DataFrame({"open": close, "high": close + 1, "low": close - 1, "close": close}))
        self.assertEqual(out["signal"].iloc[-1], "SELL")


class DataTests(unittest.TestCase):
    def test_no_lookahead_signal_comes_from_before_the_session(self):
        d = daily(**{"2026-10-26": ("BUY", 2.0), "2026-10-27": ("SELL", 9.0)})
        self.assertEqual(prior_daily(d, pd.Timestamp("2026-10-27").date()), ("BUY", 2.0))
        self.assertEqual(prior_daily(d, pd.Timestamp("2026-10-28").date()), ("SELL", 9.0))
        self.assertIsNone(prior_daily(d, pd.Timestamp("2026-10-26").date()))

    def test_session_filter_drops_extended_hours_and_handles_dst(self):
        pre = day_df("2026-10-27", [(1, 1, 1, 1)] * 3, start="04:00")                    # EDT
        reg = flat_day("2026-10-27", n=2)
        post = day_df("2026-10-27", [(1, 1, 1, 1)], start="16:00")
        s = session_frame(pd.concat([pre, reg, post]))
        self.assertEqual(list(s["minute"]), [570, 575])
        est = session_frame(flat_day("2026-11-03", n=1))                                # after DST ends (EST)
        self.assertEqual(int(est["minute"].iloc[0]), 570)


class TrendTests(unittest.TestCase):
    def test_entry_waits_for_the_settle_window(self):
        s = sessions_of(flat_day("2026-10-27", step=0.01))
        t = run_trend("X", s, daily(**{"2026-10-26": ("BUY", 2.0)}), P)
        self.assertEqual(len(t), 1)
        self.assertEqual((t[0]["entry_time"].hour, t[0]["entry_time"].minute), (9, 45))
        self.assertAlmostEqual(t[0]["entry_px"], 100.03)                                  # open of the 4th bar
        self.assertEqual(t[0]["exit_reason"], "end-of-data")

    def test_strategy_exit_waits_for_settle_but_gap_stop_does_not(self):
        s = sessions_of(flat_day("2026-10-27"), flat_day("2026-10-28", step=0.01))
        d = daily(**{"2026-10-26": ("BUY", 2.0), "2026-10-27": ("SELL", 2.0)})
        t = run_trend("X", s, d, P)
        self.assertEqual(t[0]["exit_reason"], "strategy")
        self.assertEqual((t[0]["exit_time"].hour, t[0]["exit_time"].minute), (9, 45))
        # gap through the stop at the open: out immediately, at the OPEN price, not the stop price
        gap = day_df("2026-10-28", [(90.0, 90.5, 89.0, 89.5)] * 78)
        s2 = sessions_of(flat_day("2026-10-27"), gap)
        d2 = daily(**{"2026-10-26": ("BUY", 2.0), "2026-10-27": ("HOLD", 2.0)})
        t2 = run_trend("X", s2, d2, P)
        self.assertEqual((t2[0]["exit_reason"], t2[0]["exit_px"]), ("stop-gap", 90.0))
        self.assertEqual((t2[0]["exit_time"].hour, t2[0]["exit_time"].minute), (9, 30))

    def test_intrabar_stop_fills_at_the_stop_and_no_same_day_reentry(self):
        bars = [(100.0, 100.1, 99.9, 100.0)] * 5 + [(100.0, 100.1, 94.0, 96.0)] + [(96.0, 96.1, 95.9, 96.0)] * 72
        s = sessions_of(day_df("2026-10-27", bars), flat_day("2026-10-28"))
        d = daily(**{"2026-10-26": ("BUY", 2.0), "2026-10-27": ("BUY", 2.0)})
        t = run_trend("X", s, d, P)
        self.assertEqual((t[0]["exit_reason"], t[0]["exit_px"]), ("stop", 95.0))           # 100 - 2.5*2
        self.assertEqual(t[1]["entry_time"].date().isoformat(), "2026-10-28", "re-entry only on the next session")
        self.assertEqual(len(t), 2)

    def test_loss_guard_holds_through_a_sell_at_a_loss(self):
        s = sessions_of(flat_day("2026-10-27"), flat_day("2026-10-28", price=99.0))
        d = daily(**{"2026-10-26": ("BUY", 2.0), "2026-10-27": ("SELL", 2.0)})
        t = run_trend("X", s, d, P)
        self.assertEqual((len(t), t[0]["exit_reason"]), (1, "end-of-data"), "a SELL below entry must not close the trade")
        old = run_trend("X", s, d, Params(protect_signal_exit_at_loss=False))
        self.assertEqual((old[0]["exit_reason"], old[0]["exit_px"]), ("strategy", 99.0))

    def test_loss_guard_sells_once_price_recovers_to_entry(self):
        bars = [(99.0, 99.05, 98.95, 99.0)] * 10 + [(100.5, 100.55, 100.45, 100.5)] * 68
        s = sessions_of(flat_day("2026-10-27"), day_df("2026-10-28", bars))
        t = run_trend("X", s, daily(**{"2026-10-26": ("BUY", 2.0), "2026-10-27": ("SELL", 2.0)}), P)
        self.assertEqual((t[0]["exit_reason"], t[0]["exit_px"]), ("strategy", 100.5))
        self.assertEqual((t[0]["exit_time"].hour, t[0]["exit_time"].minute), (10, 20))

    def test_max_loss_floor_beats_a_wide_atr_stop(self):
        bars = [(100.0, 100.05, 99.95, 100.0)] * 5 + [(100.0, 100.1, 89.0, 89.5)] + [(89.5, 89.6, 89.4, 89.5)] * 72
        s = sessions_of(day_df("2026-10-27", bars))
        t = run_trend("X", s, daily(**{"2026-10-26": ("BUY", 6.0)}), P)                     # ATR stop 85, max-loss 90
        self.assertEqual((t[0]["exit_reason"], t[0]["exit_px"]), ("stop-max-loss", 90.0))

    def test_trailing_stop_follows_closed_bar_highs(self):
        bars = ([(100.0, 100.05, 99.95, 100.0)] * 4 + [(100.0, 110.0, 100.0, 109.5), (109.5, 109.6, 107.0, 107.5)]
                + [(107.5, 107.6, 107.4, 107.5)] * 72)
        s = sessions_of(day_df("2026-10-27", bars))
        t = run_trend("X", s, daily(**{"2026-10-26": ("BUY", 2.0)}), Params(trailing_atr_mult=1.0))
        self.assertEqual((t[0]["exit_reason"], t[0]["exit_px"]), ("stop-trailing", 108.0))   # 110 high - 1 x ATR
        self.assertEqual(len(t), 1, "no re-entry after a stop the same day")

    def test_timed_entry_fallback_and_pullback(self):
        rising = [(100 + 0.5 * i, 100 + 0.5 * i + 0.1, 100 + 0.5 * i - 0.6, 100 + 0.5 * i + 0.4) for i in range(78)]
        d = daily(**{"2026-10-26": ("BUY", 2.0)})
        t = run_trend("X", sessions_of(day_df("2026-10-27", rising)), d, P, timed=True)
        self.assertEqual(t[0]["entry_reason"], "fallback")
        self.assertEqual((t[0]["entry_time"].hour, t[0]["entry_time"].minute), (11, 30))
        dip = list(rising)
        dip[6] = (dip[6][0], dip[6][1], 97.0, 98.0)                                       # closes well under VWAP
        t2 = run_trend("X", sessions_of(day_df("2026-10-27", dip)), d, P, timed=True)
        self.assertEqual(t2[0]["entry_reason"], "pullback")
        self.assertEqual((t2[0]["entry_time"].hour, t2[0]["entry_time"].minute), (10, 5))   # open of the bar AFTER the dip
        self.assertEqual(t2[0]["entry_px"], dip[7][0])


def orb_bars(**over):
    b = [(100.0, 101.0, 99.0, 100.0)] * 6                       # opening range 99-101, midpoint 100
    b += [(100.0, 100.8, 99.8, 100.5)]                          # bar 6: inside the range
    b += [(100.5, 101.8, 100.4, 101.5)]                         # bar 7: closes above 101 -> breakout signal
    b += [(101.5, 101.9, 101.2, 101.6)]                         # bar 8: entry bar (open 101.5)
    b += [(101.6, 101.7, 101.4, 101.5)] * 69
    for k, v in over.items():
        b[int(k[1:])] = v
    return b


class OrbTests(unittest.TestCase):
    NO_DAILY = daily(**{"2026-10-26": ("HOLD", 1.0)})

    def run_orb(self, bars, **kw):
        return run_orb("X", sessions_of(day_df("2026-10-27", bars)), self.NO_DAILY, P, **kw)

    def test_enters_next_bar_open_after_breakout_close_and_hits_1r_target(self):
        t = self.run_orb(orb_bars(b8=(101.5, 103.2, 101.2, 103.0)))
        self.assertEqual(len(t), 1)
        self.assertEqual((t[0]["entry_px"], t[0]["exit_px"], t[0]["exit_reason"]), (101.5, 103.0, "target"))   # stop 100, R 1.5
        self.assertEqual((t[0]["entry_time"].hour, t[0]["entry_time"].minute), (10, 10))

    def test_stop_wins_when_one_bar_touches_both(self):
        t = self.run_orb(orb_bars(b8=(101.5, 103.5, 99.9, 101.0)))
        self.assertEqual((t[0]["exit_px"], t[0]["exit_reason"]), (100.0, "stop"))

    def test_flat_at_the_close(self):
        t = self.run_orb(orb_bars())
        self.assertEqual((len(t), t[0]["exit_reason"], t[0]["exit_px"]), (1, "eod", 101.5))

    def test_one_trade_per_day_even_after_a_stop_out(self):
        # stopped out on the entry bar, then price breaks out again later in the morning: still only one trade
        bars = orb_bars(b8=(101.5, 101.6, 99.5, 100.0), b20=(100.0, 102.0, 99.9, 101.9), b21=(101.9, 103.0, 101.8, 102.8))
        t = self.run_orb(bars)
        self.assertEqual((len(t), t[0]["exit_reason"]), (1, "stop"))

    def test_tiny_risk_is_skipped(self):
        # range 100.00-100.04 -> midpoint 100.02; entry at 100.08 risks 6 bps, below the 10 bps minimum
        tight = [(100.0, 100.04, 100.0, 100.02)] * 6 + [(100.02, 100.05, 100.01, 100.03), (100.03, 100.1, 100.03, 100.08),
                                                        (100.08, 100.2, 100.05, 100.12)] + [(100.12, 100.2, 100.1, 100.15)] * 69
        self.assertEqual(self.run_orb(tight), [])

    def test_daily_filter_blocks_non_buy_days(self):
        self.assertEqual(self.run_orb(orb_bars(), daily_filter=True), [])
        ok = run_orb("X", sessions_of(day_df("2026-10-27", orb_bars())), daily(**{"2026-10-26": ("BUY", 1.0)}), P, daily_filter=True)
        self.assertEqual(len(ok), 1)


class VwapTests(unittest.TestCase):
    def test_dip_then_reclaim_enters_with_stop_under_the_dip(self):
        b = [(100.0, 100.3, 99.7, 100.0)] * 14                                             # VWAP ~100, ATR5 ~0.6
        b += [(100.0, 100.1, 98.5, 98.6)]                                                  # dip well under VWAP - 0.25*ATR
        b += [(98.6, 100.6, 98.5, 100.5)]                                                  # reclaim: closes above VWAP
        b += [(100.5, 100.9, 100.4, 100.8)]                                                # entry bar
        b += [(100.8, 100.9, 100.7, 100.8)] * 62
        t = run_vwap_pullback("X", sessions_of(day_df("2026-10-27", b)), daily(**{"2026-10-26": ("BUY", 1.0)}), P)
        self.assertEqual(len(t), 1)
        self.assertEqual(t[0]["entry_px"], 100.5)                                          # open of the bar AFTER the reclaim
        self.assertEqual((t[0]["entry_time"].hour, t[0]["entry_time"].minute), (10, 50))
        self.assertEqual((t[0]["exit_reason"], t[0]["exit_px"]), ("eod", 100.8))
        self.assertEqual(run_vwap_pullback("X", sessions_of(day_df("2026-10-27", b)), daily(**{"2026-10-26": ("SELL", 1.0)}), P), [])


class MetricsTests(unittest.TestCase):
    def trades(self, rets_bps, step=1):
        base = pd.Timestamp("2026-01-05 15:00", tz="UTC")
        rows = [{"symbol": "X", "strategy": "s", "entry_time": base + pd.Timedelta(days=i * step),
                 "exit_time": base + pd.Timedelta(days=i * step, hours=2), "entry_px": 100.0, "exit_px": 100.0 * (1 + r / 1e4)}
                for i, r in enumerate(rets_bps)]
        return pd.DataFrame(rows)

    def test_cost_math(self):
        t = self.trades([100])
        self.assertAlmostEqual(metrics.net_returns(t, 0).iloc[0], 0.01)
        self.assertAlmostEqual(metrics.net_returns(t, 5).iloc[0], 101 * (1 - 0.0005) / (100 * 1.0005) - 1)

    def test_costs_only_ever_reduce_returns(self):
        t = self.trades([30, -10, 20, 5] * 20)
        avgs = [metrics.summarize(t, c, 10_000)["avg_net_bps"] for c in (0, 2, 5, 10)]
        self.assertEqual(avgs, sorted(avgs, reverse=True))

    def test_verdict_is_strict(self):
        self.assertIn("fewer than 50", metrics.summarize(self.trades([50] * 10), 0, 1e4)["verdict"])
        consistent = metrics.summarize(self.trades([40, 20, 60, 30] * 30), 0, 1e4)
        self.assertTrue(consistent["verdict"].startswith("CANDIDATE"))
        fading = metrics.summarize(self.trades([50, 40, 60] * 20 + [-5, -8, -3] * 20), 0, 1e4)
        self.assertIn("both halves", fading["verdict"])
        coin_flip = metrics.summarize(self.trades([100, -100] * 50), 0, 1e4)
        self.assertIn("confidence interval", coin_flip["verdict"])

    def test_bootstrap_is_deterministic(self):
        t = self.trades(list(np.random.default_rng(1).normal(5, 30, 80)))
        self.assertEqual(metrics.summarize(t, 0, 1e4)["ci95_lo_bps"], metrics.summarize(t, 0, 1e4)["ci95_lo_bps"])

    def test_empty(self):
        self.assertEqual(metrics.summarize(pd.DataFrame(), 5, 1e4)["verdict"], "NO TRADES")


def synthetic(symbol, folder, days=260, seed=0):
    """Random-walk 5-minute data with regime drift, plus the daily bars aggregated from it."""
    rng = np.random.default_rng(seed)
    dates = pd.bdate_range("2026-01-05", periods=days)
    px, rows5, rows1 = 100.0, [], []
    for k, d in enumerate(dates):
        drift = [0.0004, -0.0003, 0.0001][(k // 45) % 3]
        t0 = pd.Timestamp(f"{d.date()} 09:30", tz=NY)
        day_open = px
        for i in range(78):
            o = px
            px = o * (1 + drift / 78 + rng.normal(0, 0.0012))
            hi, lo = max(o, px) * (1 + abs(rng.normal(0, 0.0004))), min(o, px) * (1 - abs(rng.normal(0, 0.0004)))
            rows5.append({"timestamp": (t0 + pd.Timedelta(minutes=5 * i)).tz_convert("UTC").isoformat(), "open": o, "high": hi,
                          "low": lo, "close": px, "volume": float(rng.integers(500, 5000))})
        day = pd.DataFrame(rows5[-78:])
        rows1.append({"timestamp": pd.Timestamp(f"{d.date()} 00:00", tz=NY).tz_convert("UTC").isoformat(), "open": day_open,
                      "high": day["high"].max(), "low": day["low"].min(), "close": px, "volume": day["volume"].sum()})
    pd.DataFrame(rows5).to_csv(os.path.join(folder, f"{symbol}_5min.csv"), index=False)
    pd.DataFrame(rows1).to_csv(os.path.join(folder, f"{symbol}_1day.csv"), index=False)


class EndToEnd(unittest.TestCase):
    def test_full_run_on_synthetic_data_writes_a_report(self):
        with tempfile.TemporaryDirectory() as tmp:
            data, out = os.path.join(tmp, "data"), os.path.join(tmp, "out")
            os.makedirs(data)
            synthetic("AAA", data, seed=1)
            synthetic("BBB", data, seed=2)
            rc = run_backtest.main(["--symbols", "AAA,BBB", "--data-dir", data, "--out", out])
            self.assertEqual(rc, 0)
            with open(os.path.join(out, "report.md"), encoding="utf-8") as f:
                report = f.read()
            for name in ("trend_baseline", "trend_timed", "orb", "orb_daily", "vwap_pullback", "Verdicts", "Trend exits"):
                self.assertIn(name, report)
            trades = pd.read_csv(os.path.join(out, "trades.csv"), parse_dates=["entry_time", "exit_time"])
            self.assertTrue(pd.api.types.is_datetime64_any_dtype(trades["entry_time"]), "trades.csv times must parse cleanly")
            self.assertGreater(len(trades), 0)
            self.assertTrue((trades["exit_time"] >= trades["entry_time"]).all())
            intraday = trades[trades.strategy.isin(["orb", "orb_daily", "vwap_pullback"])]
            self.assertTrue((intraday["entry_time"].dt.date == intraday["exit_time"].dt.date).all(), "intraday strategies must be flat each night")

    def test_missing_data_gives_a_clear_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(FileNotFoundError) as cm:
                run_backtest.main(["--symbols", "ZZZ", "--data-dir", tmp, "--out", tmp])
            self.assertIn("fetch_data.py", str(cm.exception))


if __name__ == "__main__":
    unittest.main()
