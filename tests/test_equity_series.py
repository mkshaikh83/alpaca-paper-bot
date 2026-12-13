"""Chart periods on the Overview load their own history (overview.equity_series)."""
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

os.environ.setdefault("ALPACA_DB_PATH", os.path.join(tempfile.mkdtemp(), "data", "alpaca.db"))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))

import database  # noqa: E402
import overview  # noqa: E402

NOW = datetime(2026, 12, 13, 9, 0, tzinfo=timezone.utc)


class EquitySeriesTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        database.initialize()
        with database.connect() as db:
            db.execute("DELETE FROM equity_snapshots")
            # 120 days, a snapshot every 15 minutes (11,520 rows), equity = day number
            t = NOW - timedelta(days=120)
            rows = []
            while t <= NOW:
                rows.append((t.isoformat(), 100000 + (t - (NOW - timedelta(days=120))).days))
                t += timedelta(minutes=15)
            db.executemany("INSERT INTO equity_snapshots(timestamp, equity) VALUES(?, ?)", rows)

    def start_days_ago(self, period):
        pts = overview.equity_series(period, NOW)["points"]
        first = datetime.fromisoformat(pts[0]["timestamp"])
        return (NOW - first).days, pts

    def test_each_period_starts_where_it_should(self):
        self.assertEqual(self.start_days_ago("1W")[0], 7)
        self.assertIn(self.start_days_ago("1M")[0], (30, 31))
        self.assertIn(self.start_days_ago("3M")[0], (92, 93))
        self.assertEqual(self.start_days_ago("All")[0], 120)   # not capped at the latest 1,000 snapshots

    def test_points_are_thinned_and_end_at_today(self):
        for period in ("1W", "1M", "3M", "All"):
            pts = self.start_days_ago(period)[1]
            self.assertLessEqual(len(pts), overview.MAX_POINTS + 2, period)
            self.assertEqual(pts[-1]["timestamp"], NOW.isoformat(), period)
            times = [p["timestamp"] for p in pts]
            self.assertEqual(times, sorted(times), period)

    def test_unknown_period_is_refused(self):
        with self.assertRaises(ValueError):
            overview.equity_series("5Y", NOW)


if __name__ == "__main__":
    unittest.main()
