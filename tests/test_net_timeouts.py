"""Every Alpaca call made through alpaca-py must carry a time limit (see app/net_timeouts.py)."""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))

import net_timeouts  # noqa: E402
import requests      # noqa: E402


class TimeoutTests(unittest.TestCase):
    def test_alpaca_client_requests_get_the_default_timeout(self):
        from alpaca.trading.client import TradingClient
        seen = {}

        def fake_send(adapter, request, **kwargs):
            seen["timeout"] = kwargs.get("timeout")
            raise requests.exceptions.ConnectTimeout("stop here")

        with mock.patch("requests.adapters.HTTPAdapter.send", fake_send):
            with self.assertRaises(Exception):
                TradingClient("key", "secret", paper=True, raw_data=True).get_account()
        self.assertEqual(seen["timeout"], net_timeouts.DEFAULT_TIMEOUT)

    def test_explicit_timeout_is_kept(self):
        seen = {}

        def fake_send(adapter, request, **kwargs):
            seen["timeout"] = kwargs.get("timeout")
            raise requests.exceptions.ConnectTimeout("stop here")

        with mock.patch("requests.adapters.HTTPAdapter.send", fake_send):
            with self.assertRaises(requests.exceptions.ConnectTimeout):
                requests.get("https://example.invalid/", timeout=2)
        self.assertEqual(seen["timeout"], 2)


if __name__ == "__main__":
    unittest.main()
