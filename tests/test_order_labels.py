"""
Regression tests for the Orders-table intent label (the SMCI "SHORT" report).

A long closed by the strategy leaves the symbol flat. With per-symbol short
selling enabled, the dashboard used to read "SELL + flat + short_enabled" as
OPEN SHORT even though the trade log said 'strategy'.
"""
import os, sys, tempfile, unittest

_TMP = tempfile.mkdtemp()
os.environ["ALPACA_DB_PATH"] = os.path.join(_TMP, "data", "alpaca.db")
os.environ.setdefault("DASH_USER", "t"); os.environ.setdefault("DASH_PASS", "t")
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))

import database   # noqa: E402
database.initialize()
import web_app    # noqa: E402


def _seed(symbol, short_enabled=1):
    with database.connect() as db:
        for t in ("orders", "trades", "position_snapshots", "symbols"):
            db.execute(f"DELETE FROM {t}")
        db.execute("INSERT INTO symbols(symbol,short_enabled,updated_at) VALUES(?,?,?)", (symbol, short_enabled, "2026-10-27"))
        db.execute("INSERT INTO position_snapshots(timestamp,symbol,qty,signed_qty,position_side) VALUES(?,?,?,?,?)",
                   ("2026-10-27T01:00:00", symbol, 0, 0, "flat"))


def _order(oid, symbol, side, status, reason=None):
    with database.connect() as db:
        db.execute("INSERT INTO orders(alpaca_order_id,timestamp,symbol,side,qty,status,filled_qty,filled_avg_price,reason,updated_at)"
                   " VALUES(?,?,?,?,?,?,?,?,?,?)", (oid, "2026-10-27T00:03:44", symbol, side, 252, status, 252, 33.41, reason, "2026-10-27"))


def _trade(oid, symbol, action, reason):
    with database.connect() as db:
        db.execute("INSERT INTO trades(timestamp,symbol,action,qty,price,reason,alpaca_order_id) VALUES(?,?,?,?,?,?,?)",
                   ("2026-10-27T00:03:44", symbol, action, 252, 33.41, reason, oid))


class OrderLabels(unittest.TestCase):
    def label(self, oid):
        return {o["alpaca_order_id"]: o["position_effect"] for o in web_app.classified_orders()}[oid]

    def test_strategy_exit_of_long_on_short_enabled_flat_symbol_is_close_long(self):
        _seed("SMCI"); _order("o1", "SMCI", "SELL", "filled"); _trade("o1", "SMCI", "SELL", "strategy")
        self.assertEqual(self.label("o1"), "CLOSE LONG")

    def test_filled_sell_with_no_evidence_is_not_guessed_as_short(self):
        _seed("SMCI"); _order("o2", "SMCI", "SELL", "filled")
        self.assertEqual(self.label("o2"), "CLOSE LONG")

    def test_explicit_open_short_stays_open_short(self):
        _seed("SMCI"); _order("o3", "SMCI", "SELL", "filled"); _trade("o3", "SMCI", "SELL", "open-short")
        self.assertEqual(self.label("o3"), "OPEN SHORT")

    def test_live_unlabelled_sell_while_actually_short_is_still_open_short(self):
        _seed("SMCI")
        with database.connect() as db:
            db.execute("INSERT INTO position_snapshots(timestamp,symbol,qty,signed_qty,position_side) VALUES(?,?,?,?,?)",
                       ("2026-10-27T02:00:00", "SMCI", 252, -252, "short"))
        _order("o4", "SMCI", "SELL", "new")
        self.assertEqual(self.label("o4"), "OPEN SHORT")


if __name__ == "__main__":
    unittest.main()
