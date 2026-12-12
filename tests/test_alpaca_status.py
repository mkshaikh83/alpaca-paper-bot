"""Alpaca status-page parsing (alpaca_status.py), using a feed shaped like the real one."""
import os
import sys
import unittest
from datetime import datetime, timezone
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))

import requests        # noqa: E402
import alpaca_status   # noqa: E402

NOW = datetime(2026, 12, 12, 21, 30, tzinfo=timezone.utc)


def comp(cid, name, status="operational", group=False, group_id=None):
    return {"id": cid, "name": name, "status": status, "group": group, "group_id": group_id}


def feed(paper="operational", live="operational", data="operational", crypto="operational",
         maintenance=None, incidents=None):
    return {
        "page": {"id": "bf49n9xp9x2w", "name": "Alpaca", "updated_at": "2026-12-12T16:09:04-05:00"},
        "components": [
            comp("live", "Live Trading API", live, group=True),
            comp("live1", "Account API", live, group_id="live"),
            comp("pap", "Paper Trading API", paper, group=True),
            comp("pap1", "Paper Account API", paper, group_id="pap"),
            comp("pap2", "Paper Order API", paper, group_id="pap"),
            comp("md", "Market Data Stocks REST API", data, group=True),
            comp("md1", "https://data.alpaca.markets/v2/stocks/bars", data, group_id="md"),
            comp("cr", "wss://stream.data.alpaca.markets/v1beta3/crypto/us", crypto),
        ],
        "scheduled_maintenances": maintenance or [],
        "incidents": incidents or [],
    }


MAINT = {"name": "Broker API (Sandbox & Production) and Trading API (Paper & Live)", "status": "in_progress",
         "scheduled_for": "2026-12-12T14:00:00-05:00", "scheduled_until": "2026-12-12T20:00:00-05:00",
         "shortlink": "https://stspg.io/x", "components": [{"id": "pap"}, {"id": "live"}],
         "incident_updates": [{"body": "Paper may be unavailable for about 3 hours."}]}


class AlpacaStatusTests(unittest.TestCase):
    def test_all_normal(self):
        s = alpaca_status.summarise(feed(), "paper", NOW)
        self.assertEqual(s["level"], "ok")
        self.assertEqual(s["events"], [])

    def test_tonights_maintenance(self):
        s = alpaca_status.summarise(feed(paper="under_maintenance", live="under_maintenance", maintenance=[MAINT]), "paper", NOW)
        self.assertEqual(s["level"], "maintenance")
        self.assertEqual(s["affected"], ["Paper Account API", "Paper Order API"])   # not the live ones in paper mode
        self.assertEqual(s["affected_groups"], ["paper trading"])
        self.assertEqual(s["text"], "Paper trading is under maintenance.")
        self.assertEqual(s["events"][0]["kind"], "maintenance")
        self.assertIn("3 hours", s["events"][0]["note"])

    def test_live_only_trouble_does_not_alarm_paper_mode(self):
        s = alpaca_status.summarise(feed(live="major_outage"), "paper", NOW)
        self.assertEqual(s["level"], "ok")
        self.assertEqual(alpaca_status.summarise(feed(live="major_outage"), "live", NOW)["level"], "outage")

    def test_unrelated_crypto_outage_is_ignored(self):
        self.assertEqual(alpaca_status.summarise(feed(crypto="major_outage"), "paper", NOW)["level"], "ok")

    def test_market_data_outage_counts(self):
        s = alpaca_status.summarise(feed(data="partial_outage"), "paper", NOW)
        self.assertEqual(s["level"], "outage")
        self.assertIn("https://data.alpaca.markets/v2/stocks/bars", s["affected"])
        self.assertEqual(s["affected_groups"], ["market data"])

    def test_plain_groups_from_tonights_names(self):
        names = ["Paper Account API", "https://data.alpaca.markets/v2/stocks/auctions", "Paper Order API",
                 "https://data.alpaca.markets/v2/stocks/bars", "Paper Positions API"]
        self.assertEqual(alpaca_status._plain_groups(names), ["paper trading", "market data"])
        self.assertEqual(alpaca_status._join(["paper trading", "market data"]), "paper trading and market data")

    def test_open_incident_raises_level(self):
        inc = {"name": "Paper orders delayed", "status": "investigating", "impact": "minor",
               "components": [{"id": "pap2"}], "incident_updates": [{"body": "Looking into it."}]}
        s = alpaca_status.summarise(feed(incidents=[inc]), "paper", NOW)
        self.assertEqual(s["level"], "degraded")
        self.assertEqual(s["events"][0]["kind"], "incident")

    def test_upcoming_maintenance_is_shown_but_level_stays_ok(self):
        soon = dict(MAINT, status="scheduled", scheduled_for="2026-12-13T02:00:00Z", scheduled_until="2026-12-13T03:00:00Z")
        s = alpaca_status.summarise(feed(maintenance=[soon]), "paper", NOW)
        self.assertEqual(s["level"], "ok")
        self.assertEqual(len(s["events"]), 1)

    def test_status_page_unreachable_never_raises(self):
        alpaca_status._CACHE.update(at=0.0, value=None)
        with mock.patch.object(alpaca_status.requests, "get", side_effect=requests.exceptions.ConnectTimeout("x")) as get:
            s = alpaca_status.status("paper")
        self.assertFalse(s["known"])
        self.assertEqual(s["level"], "unknown")
        self.assertIsNotNone(get.call_args.kwargs.get("timeout"))


if __name__ == "__main__":
    unittest.main()
