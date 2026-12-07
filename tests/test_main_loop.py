"""
Drives the REAL main.run() trading loop with a fake broker and fake price data, to
check the stop-loss behaviour end to end:

  - a BUY stores the ATR in force at entry;
  - after a simulated bot restart the stop is still based on THAT ATR, not today's;
  - a stop-loss exit is submitted with reason="stop-loss", logged with its order id,
    and the entry record is closed;
  - a position that vanished (closed outside the bot) doesn't leave a stale entry behind.

Run from the project root:   python3 -m unittest discover -s tests -v
"""
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest import mock

import pandas as pd

_TMP = tempfile.mkdtemp()
os.environ["ALPACA_DB_PATH"] = os.path.join(_TMP, "data", "alpaca.db")
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))

import config          # noqa: E402
import database        # noqa: E402
import entry_store     # noqa: E402
import main            # noqa: E402

database.initialize()
SYMBOL = "CRWD"


def make_bars(range_width, n=120, start=200.0, step=1.0):
    """Daily bars ending yesterday on a steady uptrend; range_width sets how volatile (ATR)."""
    last_day = (datetime.now(timezone.utc) - timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    idx = [last_day - timedelta(days=n - 1 - i) for i in range(n)]
    close = [start + step * i for i in range(n)]
    return pd.DataFrame({"open": close, "high": [c + range_width / 2 for c in close],
                         "low": [c - range_width / 2 for c in close], "close": close,
                         "volume": [1_000_000] * n}, index=pd.DatetimeIndex(idx))


class FakeFeed:
    bars = None
    price = None

    requested_days = []

    def get_historical_bars(self, symbol, days=90):
        FakeFeed.requested_days.append(days)
        return FakeFeed.bars.copy()

    def get_latest_bar(self, symbol):
        return SimpleNamespace(close=FakeFeed.price)


class FakeExecutor:
    """Only what run() touches. Class-level state so it survives a simulated restart, like a real broker."""
    positions = {}
    orders = []
    clock = None   # None = market open and settled; tests set a SimpleNamespace(is_open=..., next_close=...) or an Exception

    def get_clock(self):
        if isinstance(FakeExecutor.clock, Exception):
            raise FakeExecutor.clock
        if FakeExecutor.clock is not None:
            return FakeExecutor.clock
        close = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=2)
        return SimpleNamespace(is_open=True, next_close=close)   # far past open => settled (see market_hours.evaluate)

    def get_equity(self): return 100_000.0
    def get_cash(self): return 100_000.0
    def get_account(self): return SimpleNamespace(equity=100_000.0, cash=100_000.0, buying_power=200_000.0)
    def reconcile_orders(self): return 0
    def integrity_cycle(self):
        return {"integrity": {"status": "ok"}, "repairs": 0, "entries_allowed": True}
    def has_open_order(self, symbol): return False
    def get_positions(self): return {k: dict(v) for k, v in FakeExecutor.positions.items()}

    def submit_market_order(self, symbol, qty, side, reason="strategy", **kw):
        order = SimpleNamespace(id=f"order-{len(FakeExecutor.orders) + 1}")
        FakeExecutor.orders.append({"symbol": symbol, "qty": qty, "side": side, "reason": reason, "id": order.id})
        if side == "BUY":
            FakeExecutor.positions[symbol] = {"qty": qty, "signed_qty": qty, "side": "long", "entry_price": FakeFeed.price,
                                              "market_value": qty * FakeFeed.price, "unrealized_pl": 0.0}
        else:
            FakeExecutor.positions.pop(symbol, None)
        return order


def run_one_cycle():
    """One full pass of main.run(), then stop (the sleep between cycles raises KeyboardInterrupt)."""
    with mock.patch.object(main, "DataFeed", FakeFeed), mock.patch.object(main, "Executor", FakeExecutor), \
            mock.patch.object(main.time, "sleep", side_effect=KeyboardInterrupt), \
            mock.patch("builtins.print") as printed:
        main.run([SYMBOL], interval=1, use_risk_sizing=False, fixed_qty=29)
    # A crash inside the loop is caught and logged, and it also stops orders: never let that pass as "held".
    errors = [" ".join(map(str, c.args)) for c in printed.call_args_list if "ERROR:" in " ".join(map(str, c.args))]
    if errors:
        raise AssertionError("the bot logged an error during the cycle: " + errors[0])


class _LoopCase(unittest.TestCase):
    """Shared fixture: a fake broker/feed, a seeded symbol, and a buy() helper. Has no tests of its own."""
    def setUp(self):
        with database.connect() as db:
            for table in ("trades", "position_entries", "symbols", "orders"):
                db.execute(f"DELETE FROM {table}")
            db.execute("INSERT INTO symbols(symbol,enabled,pool_limit,updated_at) VALUES(?,?,?,?)",
                       (SYMBOL, 1, 10_000.0, database.now()))
        config.refresh_symbol_config()
        FakeExecutor.positions, FakeExecutor.orders, FakeExecutor.clock = {}, [], None
        FakeFeed.bars, FakeFeed.price = make_bars(range_width=8.0), 319.0     # volatile uptrend -> large ATR

    def entry(self):
        return entry_store.open_entry(SYMBOL)

    def buy(self):
        run_one_cycle()
        self.assertEqual([o["side"] for o in FakeExecutor.orders], ["BUY"], "expected exactly one BUY on the first cycle")



class MainLoopStopLossTests(_LoopCase):
    def test_buy_stores_the_entry_atr_and_order_id(self):
        self.buy()
        entry = self.entry()
        self.assertGreater(entry["atr"], 5.0)
        self.assertEqual(entry["alpaca_order_id"], "order-1")
        self.assertEqual(entry["atr_stop_multiplier"], 2.5)
        with database.connect() as db:
            trade = db.execute("SELECT * FROM trades WHERE action='BUY'").fetchone()
        self.assertEqual(trade["alpaca_order_id"], "order-1")

    def test_stop_after_restart_uses_the_stored_atr_not_todays(self):
        self.buy()
        entry_atr = self.entry()["atr"]
        entry_price = FakeExecutor.positions[SYMBOL]["entry_price"]
        # "Restart": volatility has collapsed, so TODAY's ATR is tiny. The old code fell back to it,
        # putting the stop within a couple of dollars of the entry.
        FakeFeed.bars = make_bars(range_width=0.4)
        FakeFeed.price = entry_price - 4.0          # a modest dip: well inside the real, wide stop
        run_one_cycle()
        self.assertEqual([o["side"] for o in FakeExecutor.orders], ["BUY"], "a dip inside the stored stop must NOT sell")
        self.assertEqual(self.entry()["atr"], entry_atr)

    def test_crash_through_the_stop_sells_with_the_right_reason(self):
        self.buy()
        entry = self.entry()
        stop = FakeExecutor.positions[SYMBOL]["entry_price"] - entry["atr"] * 2.5
        FakeFeed.price = stop - 1.0
        run_one_cycle()
        sell = FakeExecutor.orders[-1]
        self.assertEqual((sell["side"], sell["reason"]), ("SELL", "stop-loss"))
        with database.connect() as db:
            trade = db.execute("SELECT * FROM trades WHERE action='SELL'").fetchone()
        self.assertEqual((trade["reason"], trade["alpaca_order_id"], trade["source"]), ("stop-loss", sell["id"], "bot"))
        self.assertIsNone(self.entry())              # entry record closed
        with database.connect() as db:
            closed = db.execute("SELECT exit_reason FROM position_entries").fetchone()
        self.assertEqual(closed["exit_reason"], "stop-loss")

    def test_position_closed_outside_the_bot_retires_its_entry(self):
        self.buy()
        FakeExecutor.positions.clear()               # closed by hand / by the broker
        FakeFeed.bars = make_bars(range_width=8.0, step=-1.0, start=330.0)   # downtrend: no BUY signal either
        run_one_cycle()
        self.assertIsNone(self.entry())

    def test_open_position_with_no_record_adopts_current_atr_and_keeps_it(self):
        FakeExecutor.positions[SYMBOL] = {"qty": 29, "signed_qty": 29, "side": "long", "entry_price": 319.0,
                                          "market_value": 29 * 319.0, "unrealized_pl": 0.0}
        FakeFeed.price = 319.0
        run_one_cycle()                              # no entry on file (position predates this feature)
        adopted = self.entry()
        self.assertEqual(adopted["source"], "adopted")
        FakeFeed.bars = make_bars(range_width=0.4)   # a restart later, volatility is different
        run_one_cycle()
        self.assertEqual(self.entry()["atr"], adopted["atr"])


class MarketHoursGateTests(_LoopCase):
    """The bot must not send stock orders while the market is closed, or during the opening-settle window."""
    @staticmethod
    def clock(is_open, minutes_after_open=None):
        from zoneinfo import ZoneInfo
        ny = datetime.now(ZoneInfo("America/New_York"))
        if minutes_after_open is not None:                       # make "now" land N minutes after today's 09:30 ET open
            session_open = ny.replace(hour=9, minute=30, second=0, microsecond=0)
            main.market_hours_now = session_open + timedelta(minutes=minutes_after_open)
        return SimpleNamespace(is_open=is_open, next_close=ny.replace(hour=16, minute=0, second=0, microsecond=0))

    def cycle_at(self, is_open, minutes_after_open=None):
        FakeExecutor.clock = self.clock(is_open, minutes_after_open)
        fixed = getattr(main, "market_hours_now", None) if minutes_after_open is not None else None
        real_fetch = main.market_hours.fetch_gate
        with mock.patch.object(main.market_hours, "fetch_gate", lambda ex, **kw: real_fetch(ex, now=fixed)):
            run_one_cycle()

    def test_buy_signal_while_closed_is_deferred(self):
        self.cycle_at(is_open=False)
        self.assertEqual(FakeExecutor.orders, [])

    def test_buy_during_opening_settle_window_is_deferred_then_sent_after(self):
        self.cycle_at(is_open=True, minutes_after_open=5)
        self.assertEqual(FakeExecutor.orders, [], "must wait for the opening prices to settle")
        self.cycle_at(is_open=True, minutes_after_open=20)
        self.assertEqual([o["side"] for o in FakeExecutor.orders], ["BUY"])

    def test_strategy_sell_while_closed_is_deferred(self):
        self.buy()
        FakeFeed.bars = make_bars(range_width=8.0, step=-1.0, start=330.0)   # downtrend -> SELL signal
        FakeFeed.price = FakeExecutor.positions[SYMBOL]["entry_price"] + 1.0     # in profit, so the signal exit is allowed
        self.cycle_at(is_open=False)
        self.assertEqual([o["side"] for o in FakeExecutor.orders], ["BUY"], "no overnight strategy exit")
        self.cycle_at(is_open=True, minutes_after_open=30)
        self.assertEqual([o["side"] for o in FakeExecutor.orders], ["BUY", "SELL"])

    def test_stop_loss_is_held_while_closed_but_not_delayed_by_the_settle_window(self):
        self.buy()
        stop = FakeExecutor.positions[SYMBOL]["entry_price"] - self.entry()["atr"] * 2.5
        FakeFeed.price = stop - 1.0
        self.cycle_at(is_open=False)
        self.assertEqual([o["side"] for o in FakeExecutor.orders], ["BUY"])
        self.cycle_at(is_open=True, minutes_after_open=1)           # gapped through the stop at the open: sell NOW
        self.assertEqual(FakeExecutor.orders[-1]["reason"], "stop-loss")

    def test_unreadable_clock_blocks_entries_but_not_stops(self):
        FakeExecutor.clock = RuntimeError("clock endpoint down")
        run_one_cycle()
        self.assertEqual(FakeExecutor.orders, [])
        FakeExecutor.clock = None
        self.buy()
        stop = FakeExecutor.positions[SYMBOL]["entry_price"] - self.entry()["atr"] * 2.5
        FakeFeed.price = stop - 1.0
        FakeExecutor.clock = RuntimeError("clock endpoint down")
        run_one_cycle()
        self.assertEqual(FakeExecutor.orders[-1]["reason"], "stop-loss")

    def test_setting_off_restores_old_behaviour(self):
        with database.connect() as db:
            db.execute("INSERT OR REPLACE INTO settings(key,value,value_type,description,updated_at) VALUES('market_hours_only','false','bool','',?)", (database.now(),))
        try:
            self.cycle_at(is_open=False)
            self.assertEqual([o["side"] for o in FakeExecutor.orders], ["BUY"])
        finally:
            with database.connect() as db:
                db.execute("DELETE FROM settings WHERE key='market_hours_only'")


class ExitPolicyLoopTests(_LoopCase):
    """Loss protection, the max-loss floor and the trailing stop, driven through the real main.run() loop."""
    KEYS = ("protect_signal_exit_at_loss", "min_exit_profit_pct", "max_loss_pct", "trailing_atr_mult")

    def tearDown(self):
        with database.connect() as db:
            for k in self.KEYS:
                db.execute("DELETE FROM settings WHERE key=?", (k,))
                db.execute("INSERT OR IGNORE INTO settings VALUES(?,?,?,?,?)", (k,) + database.DEFAULTS[k] + (database.now(),))

    @staticmethod
    def setting(key, value):
        database.set_setting(key, value, database.DEFAULTS[key][1], "test")

    def downtrend(self):
        FakeFeed.bars = make_bars(range_width=8.0, step=-1.0, start=330.0)      # SMA20 < SMA50 with ADX high -> SELL signal

    def sells(self):
        return [o for o in FakeExecutor.orders if o["side"] == "SELL"]

    def test_strategy_sell_at_a_loss_is_held_and_the_entry_stays_open(self):
        self.buy()
        self.downtrend()
        FakeFeed.price = 310.0                                    # -2.8%: above the ATR stop (~297) and the 10% floor (287)
        run_one_cycle()
        self.assertEqual(self.sells(), [], "a lagging SELL signal must not lock in a loss")
        self.assertIsNotNone(self.entry())

    def test_held_strategy_sell_goes_through_once_the_position_is_in_profit(self):
        self.buy()
        self.downtrend()
        FakeFeed.price = 310.0
        run_one_cycle()
        FakeFeed.price = 322.0                                    # recovered above entry while the signal is still SELL
        run_one_cycle()
        self.assertEqual([o["reason"] for o in self.sells()], ["strategy"])

    def test_min_exit_profit_raises_the_bar(self):
        self.setting("min_exit_profit_pct", 2.0)
        self.buy()
        self.downtrend()
        FakeFeed.price = 322.0                                    # +0.9%: profitable but under the 2% minimum
        run_one_cycle()
        self.assertEqual(self.sells(), [])
        FakeFeed.price = 326.0                                    # +2.2%
        run_one_cycle()
        self.assertEqual(len(self.sells()), 1)

    def test_protection_off_restores_the_old_behaviour(self):
        self.setting("protect_signal_exit_at_loss", "false")
        self.buy()
        self.downtrend()
        FakeFeed.price = 310.0
        run_one_cycle()
        self.assertEqual([o["reason"] for o in self.sells()], ["strategy"])

    def test_max_loss_floor_sells_before_a_very_wide_atr_stop(self):
        FakeFeed.bars = make_bars(range_width=60.0)                # huge ATR: the ATR stop is ~30% below entry
        self.buy()
        entry_price = FakeExecutor.positions[SYMBOL]["entry_price"]
        self.assertGreater(entry_price - self.entry()["atr"] * 2.5, 0)
        FakeFeed.price = entry_price * 0.91                        # -9%: inside the 10% limit
        run_one_cycle()
        self.assertEqual(self.sells(), [])
        FakeFeed.price = entry_price * 0.89                        # -11%: through it, long before the ATR stop
        run_one_cycle()
        self.assertEqual([o["reason"] for o in self.sells()], ["stop-loss"])
        with database.connect() as db:
            self.assertEqual(db.execute("SELECT reason FROM trades WHERE action='SELL'").fetchone()["reason"], "stop-loss:max-loss")
            self.assertEqual(db.execute("SELECT exit_reason FROM position_entries").fetchone()["exit_reason"], "stop-loss:max-loss")

    def test_max_loss_zero_disables_the_floor(self):
        self.setting("max_loss_pct", 0)
        FakeFeed.bars = make_bars(range_width=60.0)
        self.buy()
        FakeFeed.price = FakeExecutor.positions[SYMBOL]["entry_price"] * 0.85
        run_one_cycle()
        self.assertEqual(self.sells(), [])

    def test_trailing_stop_locks_in_a_gain_and_the_high_water_mark_survives_restarts(self):
        self.setting("trailing_atr_mult", 1.0)
        self.buy()
        atr = self.entry()["atr"]
        FakeFeed.price = 340.0
        run_one_cycle()                                           # new high: no sell, high-water stored
        self.assertEqual(self.sells(), [])
        self.assertEqual(self.entry()["high_water"], 340.0)
        FakeFeed.price = 340.0 - atr * 0.5                        # a dip inside the trail; a "restart" happens here too
        run_one_cycle()
        self.assertEqual(self.sells(), [])
        self.assertEqual(self.entry()["high_water"], 340.0, "high-water never falls")
        FakeFeed.price = 340.0 - atr * 1.2                        # through the trailing stop, still well above entry
        run_one_cycle()
        self.assertGreater(FakeFeed.price, 319.0)
        self.assertEqual(self.sells()[-1]["reason"], "stop-loss")
        with database.connect() as db:
            self.assertEqual(db.execute("SELECT reason FROM trades WHERE action='SELL'").fetchone()["reason"], "stop-loss:trailing")

    def test_trailing_off_by_default_so_a_pullback_after_a_rally_does_not_sell(self):
        self.buy()
        FakeFeed.price = 340.0
        run_one_cycle()
        FakeFeed.price = 325.0
        run_one_cycle()
        self.assertEqual(self.sells(), [])


class StrategySwitchLoopTests(_LoopCase):
    """Switching strategy through the real main.run() loop: entries follow the chosen strategy, an open position
    keeps the exits of the strategy that opened it, and stops work even when a strategy lacks history."""

    def setUp(self):
        super().setUp()
        FakeFeed.requested_days = []
        self.set_global("sma_adx")

    def tearDown(self):
        self.set_global("sma_adx")
        with database.connect() as db:
            db.execute("DELETE FROM symbol_strategy_overrides")

    @staticmethod
    def set_global(key):
        database.set_global_strategy(key)

    @staticmethod
    def with_last_close(df, close):
        df = df.copy()
        df.iloc[-1, df.columns.get_loc("close")] = close
        df.iloc[-1, df.columns.get_loc("open")] = close
        df.iloc[-1, df.columns.get_loc("high")] = close + 1
        df.iloc[-1, df.columns.get_loc("low")] = close - 1
        return df

    def sells(self):
        return [o for o in FakeExecutor.orders if o["side"] == "SELL"]

    def test_global_switch_changes_how_new_positions_are_entered(self):
        self.set_global("donchian")
        steady = make_bars(range_width=8.0)                      # uptrend, but no close above the 20-day high
        FakeFeed.bars = steady
        run_one_cycle()
        self.assertEqual(FakeExecutor.orders, [], "sma_adx would buy this uptrend; donchian waits for a breakout")
        FakeFeed.bars = self.with_last_close(steady, float(steady["close"].iloc[-1]) + 10)
        run_one_cycle()
        self.assertEqual([o["side"] for o in FakeExecutor.orders], ["BUY"])
        self.assertEqual(self.entry()["strategy"], "donchian")
        with database.connect() as db:
            self.assertIn("strategy=donchian", db.execute("SELECT reason FROM trades WHERE action='BUY'").fetchone()["reason"])

    def test_open_position_keeps_the_exit_rule_of_the_strategy_that_opened_it(self):
        self.buy()                                                # opened by sma_adx
        self.assertEqual(self.entry()["strategy"], "sma_adx")
        self.set_global("donchian")
        crash = self.with_last_close(make_bars(range_width=8.0), 300.0)   # under the 10-day low, SMA trend intact
        FakeFeed.bars, FakeFeed.price = crash, 330.0             # in profit, so the loss guard is not what holds it
        run_one_cycle()
        self.assertEqual(self.sells(), [], "a donchian exit must not close a position sma_adx opened")
        FakeFeed.bars = make_bars(range_width=8.0, step=-1.0, start=330.0)   # now sma_adx itself says SELL
        run_one_cycle()
        self.assertEqual([o["reason"] for o in self.sells()], ["strategy"])
        with database.connect() as db:
            self.assertEqual(db.execute("SELECT reason FROM trades WHERE action='SELL'").fetchone()["reason"], "strategy")

    def test_strategy_exit_is_labelled_with_the_strategy(self):
        self.set_global("donchian")
        steady = make_bars(range_width=8.0)
        FakeFeed.bars = self.with_last_close(steady, float(steady["close"].iloc[-1]) + 10)
        run_one_cycle()
        FakeFeed.bars, FakeFeed.price = self.with_last_close(steady, 290.0), 330.0
        run_one_cycle()
        self.assertEqual(len(self.sells()), 1)
        with database.connect() as db:
            self.assertEqual(db.execute("SELECT reason FROM trades WHERE action='SELL'").fetchone()["reason"], "strategy:donchian")
            self.assertEqual(db.execute("SELECT exit_reason FROM position_entries").fetchone()["exit_reason"], "strategy:donchian")

    def test_per_symbol_choice_overrides_global_and_requests_enough_history(self):
        database.set_symbol_strategy_choice(SYMBOL, "rsi2")
        run_one_cycle()                                          # 120 bars: rsi2 needs 201, so no signal at all
        self.assertEqual(FakeExecutor.orders, [])
        self.assertGreater(FakeFeed.requested_days[-1], 300)
        database.set_symbol_strategy_choice(SYMBOL, None)        # back to the global sma_adx
        run_one_cycle()
        self.assertEqual([o["side"] for o in FakeExecutor.orders], ["BUY"])
        self.assertLessEqual(FakeFeed.requested_days[-1], 100)

    def test_stops_still_fire_when_the_strategy_lacks_history(self):
        database.set_symbol_strategy_choice(SYMBOL, "rsi2")
        FakeExecutor.positions[SYMBOL] = {"qty": 29, "signed_qty": 29, "side": "long", "entry_price": 319.0,
                                          "market_value": 29 * 319.0, "unrealized_pl": 0.0}
        entry_store.record_entry(SYMBOL, 29, 319.0, 8.0, 2.5, strategy="rsi2")
        FakeFeed.price = 295.0                                   # under the ATR stop (299), above the 10% floor
        run_one_cycle()
        self.assertEqual([o["reason"] for o in self.sells()], ["stop-loss"])


class FreshSignalAfterStopLoopTests(_LoopCase):
    """After a stop-loss the bot must not buy the symbol straight back while a trend signal is still 'on'."""

    def tearDown(self):
        database.set_global_strategy("sma_adx")
        database.set_setting("reentry_requires_fresh_signal", "true", "bool", database.DEFAULTS["reentry_requires_fresh_signal"][2])

    def stop_out(self):
        self.buy()
        FakeFeed.price = FakeExecutor.positions[SYMBOL]["entry_price"] - self.entry()["atr"] * 2.5 - 1.0
        run_one_cycle()
        self.assertEqual(FakeExecutor.orders[-1]["reason"], "stop-loss")
        self.assertNotIn(SYMBOL, FakeExecutor.positions)
        FakeFeed.price = 319.0                                       # recovered: the uptrend still says BUY

    @staticmethod
    def backdate_stop(days):
        when = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
        with database.connect() as db:
            db.execute("UPDATE position_entries SET closed_at=? WHERE closed_at IS NOT NULL", (when,))

    def buys(self):
        return [o for o in FakeExecutor.orders if o["side"] == "BUY"]

    def test_no_rebuy_while_the_buy_signal_never_switched_off(self):
        self.stop_out()
        run_one_cycle()
        self.assertEqual(len(self.buys()), 1, "must not buy back the morning after a stop")
        self.backdate_stop(5)                                        # days have passed, but the signal stayed on throughout
        run_one_cycle()
        self.assertEqual(len(self.buys()), 1)

    def test_rebuy_once_the_signal_has_switched_off_and_on_again(self):
        database.set_global_strategy("donchian")                     # entry is 'on' only on breakout days
        steady = make_bars(range_width=8.0)
        breakout = steady.copy()
        breakout.iloc[-1, breakout.columns.get_loc("close")] = float(steady["close"].iloc[-1]) + 10
        breakout.iloc[-1, breakout.columns.get_loc("high")] = float(steady["close"].iloc[-1]) + 11
        FakeFeed.bars = breakout
        self.stop_out()
        run_one_cycle()
        self.assertEqual(len(self.buys()), 1, "stopped today: no completed bar since, so still waiting")
        self.backdate_stop(4)                                        # bars after the stop had no breakout (signal off) ...
        run_one_cycle()                                              # ... and yesterday broke out again (signal on)
        self.assertEqual(len(self.buys()), 2)

    def test_setting_off_restores_immediate_rebuy(self):
        database.set_setting("reentry_requires_fresh_signal", "false", "bool", "test")
        self.stop_out()
        run_one_cycle()
        self.assertEqual(len(self.buys()), 2)

    def test_only_stops_count_a_strategy_exit_does_not_block(self):
        self.buy()
        with database.connect() as db:                               # the last exit was a strategy exit, not a stop
            db.execute("UPDATE position_entries SET closed_at=?, exit_reason='strategy'", (database.now(),))
        FakeExecutor.positions.pop(SYMBOL)
        run_one_cycle()
        self.assertEqual(len(self.buys()), 2)

    def test_high_water_includes_daily_closes_since_entry(self):
        # regression: highest_close_since() swallowed a NameError (pandas not imported) and returned None
        df = make_bars(range_width=8.0)
        entered = (pd.Timestamp(df.index[-10]) + pd.Timedelta(hours=15)).isoformat()
        self.assertEqual(main.highest_close_since(df, {"entered_at": entered}), float(df["close"].iloc[-1]))

    def test_every_kind_of_stop_counts(self):
        for reason in ("stop-loss:max-loss", "stop-loss:trailing"):
            with database.connect() as db:
                db.execute("DELETE FROM position_entries")
            entry_store.record_entry(SYMBOL, 29, 319.0, 8.0, 2.5, strategy="sma_adx")
            entry_store.close_entry(SYMBOL, reason)
            FakeExecutor.orders = []
            run_one_cycle()
            self.assertEqual(self.buys(), [], reason)


class MarketHoursPureTests(unittest.TestCase):
    def test_crypto_is_never_gated(self):
        import market_hours
        g = market_hours.evaluate(False, datetime.now(timezone.utc))
        self.assertFalse(g.allows("SPY", "entry"))
        self.assertTrue(g.allows("BTC/USD", "entry"))
        self.assertTrue(g.allows("BTC/USD", "stop"))


if __name__ == "__main__":
    unittest.main()
