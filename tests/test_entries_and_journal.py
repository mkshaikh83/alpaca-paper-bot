"""
Tests for entry_store.py (stop-loss ATR that survives restarts) and the journal's
reason matching. The CRWD scenario from a real server is reproduced through the
real code paths: orders -> analytics.rebuild_realised_trades() -> trade_journal.

Run from the project root:   python3 -m unittest discover -s tests -v
"""
import os
import sys
import tempfile
import unittest

_TMP = tempfile.mkdtemp()
os.environ["ALPACA_DB_PATH"] = os.path.join(_TMP, "data", "alpaca.db")
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))

import analytics          # noqa: E402
import database           # noqa: E402
import entry_store        # noqa: E402
import trade_journal      # noqa: E402

database.initialize()


def _wipe():
    with database.connect() as db:
        for table in ("trades", "orders", "realised_trades", "trade_journal", "position_entries"):
            db.execute(f"DELETE FROM {table}")


def _order(order_id, ts, side, qty, price, updated, reason="strategy"):
    with database.connect() as db:
        db.execute("INSERT INTO orders(alpaca_order_id,timestamp,symbol,side,qty,status,filled_qty,filled_avg_price,reason,updated_at)"
                   " VALUES(?,?,?,?,?,?,?,?,?,?)", (order_id, ts, "CRWD", side, qty, "filled", qty, price, reason, updated))


def _trade(ts, action, qty, price, reason, source="bot", order_id=None):
    with database.connect() as db:
        db.execute("INSERT INTO trades(timestamp,symbol,action,qty,price,reason,alpaca_order_id,source) VALUES(?,?,?,?,?,?,?,?)",
                   (ts, "CRWD", action, qty, price, reason, order_id, source))


def _journal_row():
    rows = trade_journal.payload("CRWD")["trades"]
    assert len(rows) == 1, rows
    return rows[0]


def seed_crwd(sell_reason="stop-loss", sell_source="bot", sell_trade_order_id=None):
    """The real CRWD case: bought 29 @ 259.97 (bot logged 259.19), sold 29 @ 230.71 (bot logged 230.78)."""
    _order("buy-1", "2026-09-29 04:05:42.600000+00:00", "BUY", 29, 259.97, "2026-09-29T13:31:00+00:00")
    _order("sell-1", "2026-10-16 15:04:25.900000+00:00", "SELL", 29, 230.71, "2026-10-16T15:04:27+00:00")
    _trade("2026-09-29T04:05:42+00:00", "BUY", 29, 259.19, "pool=$7563.39; max_pct=1.00")
    _trade("2026-10-16T15:04:25+00:00", "SELL", 29, 230.78, sell_reason, sell_source, sell_trade_order_id)
    analytics.rebuild_realised_trades()


class EntryStoreTests(unittest.TestCase):
    def setUp(self):
        _wipe()

    def test_entry_roundtrip_and_close(self):
        entry_store.record_entry("CRWD", 29, 259.97, 11.52, 2.5, sma_short=250.0, sma_long=240.0, adx=31.0, alpaca_order_id="buy-1")
        row = entry_store.open_entry("crwd")
        self.assertEqual((row["atr"], row["atr_stop_multiplier"], row["alpaca_order_id"]), (11.52, 2.5, "buy-1"))
        self.assertEqual(entry_store.close_entry("CRWD", "stop-loss"), 1)
        self.assertIsNone(entry_store.open_entry("CRWD"))

    def test_stop_atr_is_the_stored_one_not_todays(self):
        entry_store.record_entry("CRWD", 29, 259.97, 11.52, 2.5)
        atr, _ = entry_store.atr_for_stop("CRWD", 259.97, current_atr=3.0)   # volatility has since collapsed
        self.assertEqual(atr, 11.52)                                          # stop must not move

    def test_restart_does_not_change_the_stop(self):
        entry_store.record_entry("CRWD", 29, 259.97, 11.52, 2.5)
        before, _ = entry_store.atr_for_stop("CRWD", 259.97, current_atr=9.0)
        database._schema_ready_for_path.clear()   # what a fresh process looks like: no in-memory state at all
        after, _ = entry_store.atr_for_stop("CRWD", 259.97, current_atr=4.0)
        self.assertEqual(before, after)

    def test_missing_entry_adopts_current_atr_once_then_stays_fixed(self):
        messages = []
        first, entry = entry_store.atr_for_stop("CRWD", 259.97, current_atr=9.0, multiplier=2.5, log=messages.append)
        self.assertEqual(first, 9.0)
        self.assertEqual(entry["source"], "adopted")
        self.assertEqual(len(messages), 1)
        second, _ = entry_store.atr_for_stop("CRWD", 259.97, current_atr=14.0, multiplier=2.5, log=messages.append)
        self.assertEqual(second, 9.0)             # adopted value is now fixed, not re-measured
        self.assertEqual(len(messages), 1)        # and it only announced itself once

    def test_new_entry_supersedes_a_stale_one(self):
        entry_store.record_entry("CRWD", 10, 100.0, 5.0, 2.5)
        entry_store.record_entry("CRWD", 20, 120.0, 6.0, 2.5)
        self.assertEqual(entry_store.open_entry("CRWD")["atr"], 6.0)
        with database.connect() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM position_entries WHERE closed_at IS NULL").fetchone()[0], 1)


class JournalReasonTests(unittest.TestCase):
    def setUp(self):
        _wipe()

    def test_crwd_stop_loss_is_identified_from_the_bots_log(self):
        seed_crwd()
        row = _journal_row()
        self.assertTrue(row["exit_reason"].startswith("Stop-loss"), row["exit_reason"])
        self.assertNotEqual(row["exit_reason"], trade_journal.PLACEHOLDER_EXIT)
        self.assertIn("Strategy BUY signal", row["entry_reason"])
        self.assertIn("pool=$7563.39", row["entry_reason"])
        self.assertEqual(row["alpaca_entry_order_id"], "buy-1")
        self.assertAlmostEqual(row["realised_pnl"], -848.54, places=2)        # unchanged numbers

    def test_strategy_exit_is_labelled_as_such(self):
        seed_crwd(sell_reason="strategy")
        self.assertIn("Strategy exit", _journal_row()["exit_reason"])

    def test_manual_close_is_found_by_exact_order_id(self):
        seed_crwd(sell_reason="manual close", sell_source="manual", sell_trade_order_id="sell-1")
        self.assertTrue(_journal_row()["exit_reason"].startswith("Manual close"))

    def test_existing_placeholder_rows_are_repaired_in_place(self):
        _order("buy-1", "2026-09-29 04:05:42.600000+00:00", "BUY", 29, 259.97, "2026-09-29T13:31:00+00:00")
        _order("sell-1", "2026-10-16 15:04:25.900000+00:00", "SELL", 29, 230.71, "2026-10-16T15:04:27+00:00")
        analytics.rebuild_realised_trades()
        trade_journal.ensure_schema()
        trade_journal.rebuild_from_history()      # created BEFORE any bot log rows exist: old placeholder behaviour
        with database.connect() as db:
            db.execute("UPDATE trade_journal SET entry_reason=?, exit_reason=?",
                       (trade_journal.PLACEHOLDER_ENTRY, trade_journal.PLACEHOLDER_EXIT))
        _trade("2026-09-29T04:05:42+00:00", "BUY", 29, 259.19, "pool=$7563.39; max_pct=1.00")
        _trade("2026-10-16T15:04:25+00:00", "SELL", 29, 230.78, "stop-loss")
        self.assertTrue(_journal_row()["exit_reason"].startswith("Stop-loss"))   # fixed by just loading the page

    def test_unmatched_trade_says_so_instead_of_a_vague_placeholder(self):
        _order("buy-1", "2026-09-29 04:05:42.600000+00:00", "BUY", 29, 259.97, "2026-09-29T13:31:00+00:00")
        _order("sell-1", "2026-10-16 15:04:25.900000+00:00", "SELL", 29, 230.71, "2026-10-16T15:04:27+00:00")
        analytics.rebuild_realised_trades()
        row = _journal_row()
        self.assertEqual(row["exit_reason"], trade_journal.UNRECORDED_EXIT)
        self.assertEqual(row["entry_reason"], trade_journal.UNRECORDED_ENTRY)

    def test_a_log_line_from_a_different_time_is_not_matched(self):
        seed_crwd()
        with database.connect() as db:   # move the bot's SELL log line two days away
            db.execute("UPDATE trades SET timestamp='2026-10-18T15:04:25+00:00' WHERE action='SELL'")
            db.execute("UPDATE trade_journal SET entry_reason=?, exit_reason=?", (trade_journal.PLACEHOLDER_ENTRY, trade_journal.PLACEHOLDER_EXIT))
        self.assertEqual(_journal_row()["exit_reason"], trade_journal.UNRECORDED_EXIT)

    def test_entry_record_fills_atr_and_shows_the_stop_level(self):
        seed_crwd()
        entry_store.record_entry("CRWD", 29, 259.19, 11.52, 2.5, sma_short=250.0, sma_long=240.0, adx=31.0, alpaca_order_id="buy-1")
        with database.connect() as db:
            db.execute("UPDATE position_entries SET entered_at='2026-09-29T04:05:43+00:00'")
            db.execute("UPDATE trade_journal SET entry_reason=?, exit_reason=?", (trade_journal.PLACEHOLDER_ENTRY, trade_journal.PLACEHOLDER_EXIT))
        row = _journal_row()
        self.assertEqual(row["entry_atr"], 11.52)
        self.assertEqual(row["entry_adx"], 31.0)
        self.assertIn("ATR 11.52", row["exit_reason"])
        self.assertIn("$231.17", row["exit_reason"])      # 259.97 - 2.5 x 11.52

    def test_repeated_loads_are_stable(self):
        seed_crwd()
        first = _journal_row()
        second = _journal_row()
        self.assertEqual((first["entry_reason"], first["exit_reason"]), (second["entry_reason"], second["exit_reason"]))
        self.assertEqual(first["updated_at"], second["updated_at"])


if __name__ == "__main__":
    unittest.main()


class JournalThroughTheWebLayerTests(unittest.TestCase):
    """The dashboard's Trade Journal page reads these endpoints, behind Basic Auth."""

    def setUp(self):
        _wipe()
        import base64
        from werkzeug.security import generate_password_hash
        os.environ.setdefault("DASHBOARD_BASE_PATH", "/alpaca")
        database.set_credential("dashboard_username", "tester")
        database.set_credential("dashboard_password_hash", generate_password_hash("a-long-test-password"))
        import web_app
        self.client = web_app.app.test_client()
        token = base64.b64encode(b"tester:a-long-test-password").decode()
        self.headers = {"Authorization": f"Basic {token}"}

    def test_journal_and_lifecycle_endpoints_show_the_real_reason(self):
        seed_crwd()
        journal = self.client.get("/alpaca/api/trade-journal", headers=self.headers)
        self.assertEqual(journal.status_code, 200)
        text = journal.get_data(as_text=True)
        self.assertIn("Stop-loss: the price fell to the ATR stop", text)
        self.assertNotIn("Historical realised close", text)
        lifecycle = self.client.get("/alpaca/api/trade-journal/lifecycle", headers=self.headers)
        self.assertEqual(lifecycle.status_code, 200)
        self.assertNotIn("Historical realised close", lifecycle.get_data(as_text=True))

    def test_journal_still_requires_auth(self):
        self.assertEqual(self.client.get("/alpaca/api/trade-journal").status_code, 401)


class JournalResilienceTests(unittest.TestCase):
    def setUp(self):
        _wipe()

    def test_a_failure_in_reason_repair_never_breaks_the_journal(self):
        seed_crwd()
        from unittest import mock
        with mock.patch.object(trade_journal, "_enrich_legacy_rows", side_effect=RuntimeError("boom")):
            rows = trade_journal.payload("CRWD")["trades"]
        self.assertEqual(len(rows), 1)                      # page still renders, numbers intact
        with database.connect() as db:
            logged = db.execute("SELECT message FROM service_events WHERE event_type='journal_reason_repair_failed'").fetchone()
        self.assertIn("boom", logged["message"])
