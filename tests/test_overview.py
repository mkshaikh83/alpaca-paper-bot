"""
Tests for overview.py, the data behind the Kestrel Overview page.

Run from the project root:   python3 -m unittest discover -s tests -v
"""
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

_TMP = tempfile.mkdtemp()
os.environ["ALPACA_DB_PATH"] = os.path.join(_TMP, "data", "alpaca.db")
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))

import database  # noqa: E402
import overview  # noqa: E402

database.initialize()


def _iso(dt):
    return dt.isoformat()


class OverviewTests(unittest.TestCase):
    def setUp(self):
        with database.connect() as db:
            for t in ("bot_cycles", "position_snapshots", "position_entries"):
                db.execute(f"DELETE FROM {t}")
        overview._CLOCK_CACHE.update(at=0.0, value=None)
        patcher = mock.patch.object(overview.alpaca_status, "status", return_value={"known": False, "level": "unknown"})
        patcher.start()
        self.addCleanup(patcher.stop)

    def _snapshot(self, symbol, qty, entry, price, when):
        with database.connect() as db:
            db.execute("INSERT INTO position_snapshots(timestamp,symbol,qty,signed_qty,position_side,entry_price,"
                       "current_price,market_value,unrealized_pl) VALUES(?,?,?,?,?,?,?,?,?)",
                       (_iso(when), symbol, qty, qty, "long" if qty else "flat", entry, price, price * qty,
                        (price - entry) * qty))

    def test_stop_matches_the_bots_own_calculation(self):
        now = datetime.now(timezone.utc)
        self._snapshot("ACN", 10, 100.0, 104.0, now)
        with database.connect() as db:
            db.execute("INSERT INTO position_entries(symbol,entered_at,qty,price,atr,atr_stop_multiplier,source,"
                       "high_water,strategy) VALUES(?,?,?,?,?,?,?,?,?)",
                       ("ACN", _iso(now), 10, 100.0, 2.0, 2.5, "bot", 104.0, "rsi2"))
        with mock.patch.object(overview, "_market_clock", return_value={"known": False}):
            data = overview.payload()
        stop = data["positions"]["ACN"]["stop"]
        self.assertEqual(stop["level"], 95.0)          # entry 100 - 2.5 x ATR 2 (above the 10% floor of 90)
        self.assertEqual(stop["binding"], "atr")
        self.assertEqual(stop["strategy"], "rsi2")
        self.assertNotIn("(current)", stop["strategy_name"])
        self.assertAlmostEqual(stop["distance_pct"], round((104 - 95) / 104 * 100, 2))

    def test_flat_symbol_has_no_stop_and_spark_is_daily_in_time_order(self):
        now = datetime.now(timezone.utc)
        for day, prices in enumerate(((10.0, 10.1), (11.0, 11.1), (12.0, 12.1))):
            for i, price in enumerate(prices):   # two snapshots a day, like the bot's two writers per cycle
                self._snapshot("SPY", 0, 0, price, now - timedelta(days=2 - day, minutes=5 - i))
        with mock.patch.object(overview, "_market_clock", return_value={"known": False}):
            data = overview.payload()
        self.assertIsNone(data["positions"]["SPY"]["stop"])
        self.assertEqual(data["positions"]["SPY"]["spark"], [10.1, 11.1, 12.1])

    def test_bot_running_depends_on_the_last_cycle(self):
        with database.connect() as db:
            old = datetime.now(timezone.utc) - timedelta(hours=5)
            db.execute("INSERT INTO bot_cycles(started_at,completed_at,status) VALUES(?,?,?)",
                       (_iso(old), _iso(old), "ok"))
        with mock.patch.object(overview, "_market_clock", return_value={"known": False}):
            self.assertFalse(overview.payload()["bot"]["running"])
        with database.connect() as db:
            recent = datetime.now(timezone.utc) - timedelta(minutes=2)
            db.execute("INSERT INTO bot_cycles(started_at,completed_at,status) VALUES(?,?,?)",
                       (_iso(recent), _iso(recent), "ok"))
        with mock.patch.object(overview, "_market_clock", return_value={"known": False}):
            self.assertTrue(overview.payload()["bot"]["running"])

    def test_alpaca_outage_does_not_break_the_page(self):
        import requests
        with mock.patch.object(overview.requests, "get", side_effect=requests.exceptions.ConnectTimeout("timed out")) as get:
            data = overview.payload()
        self.assertFalse(data["market"]["known"])
        self.assertIn("mode", data)
        # the clock call must always carry a timeout, or an outage hangs the dashboard
        self.assertIsNotNone(get.call_args.kwargs.get("timeout"))

    def test_clock_is_cached_between_calls(self):
        resp = mock.Mock(**{"json.return_value": {"is_open": False, "next_open": "2026-12-14T14:30:00Z", "next_close": None},
                            "raise_for_status.return_value": None})
        with mock.patch.object(overview.requests, "get", return_value=resp) as get:
            first = overview.payload()["market"]
            overview.payload()
        self.assertEqual(get.call_count, 1)
        self.assertEqual(first, {"known": True, "is_open": False, "next_open": "2026-12-14T14:30:00Z", "next_close": None})

if __name__ == "__main__":
    unittest.main()
