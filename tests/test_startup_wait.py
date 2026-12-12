"""The bot waits for Alpaca at start-up instead of crashing during an outage."""
import os
import sys
import tempfile
import unittest

os.environ.setdefault("ALPACA_DB_PATH", os.path.join(tempfile.mkdtemp(), "data", "alpaca.db"))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))

import requests  # noqa: E402
import main      # noqa: E402


class StartupWaitTests(unittest.TestCase):
    def test_retries_through_an_outage_with_backoff(self):
        calls, sleeps = [], []

        def step():
            calls.append(1)
            if len(calls) < 4:
                raise requests.exceptions.ConnectTimeout("paper-api.alpaca.markets timed out")
            return 100000.0

        self.assertEqual(main.wait_for_alpaca(step, "Startup", sleep=sleeps.append, first_delay=15, max_delay=40), 100000.0)
        self.assertEqual(sleeps, [15, 30, 40])

    def test_server_errors_are_retried(self):
        class APIError(Exception):
            status_code = 503
        calls = []

        def step():
            calls.append(1)
            if len(calls) == 1:
                raise APIError("maintenance")
            return "ok"

        self.assertEqual(main.wait_for_alpaca(step, "Startup", sleep=lambda s: None), "ok")

    def test_bad_keys_still_stop_the_bot(self):
        class APIError(Exception):
            status_code = 401

        def step():
            raise APIError("unauthorized")

        with self.assertRaises(APIError):
            main.wait_for_alpaca(step, "Startup", sleep=lambda s: self.fail("should not wait"))

    def test_config_errors_still_stop_the_bot(self):
        def step():
            raise ValueError("no symbols configured")

        with self.assertRaises(ValueError):
            main.wait_for_alpaca(step, "Startup", sleep=lambda s: self.fail("should not wait"))


if __name__ == "__main__":
    unittest.main()
