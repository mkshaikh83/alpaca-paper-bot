"""The System page's /api/operations must still answer when Alpaca can't be reached."""
import os
import sys
import tempfile
import unittest
from unittest import mock

_TMP = tempfile.mkdtemp()
os.environ["ALPACA_DB_PATH"] = os.path.join(_TMP, "data", "alpaca.db")
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))

import database  # noqa: E402
from werkzeug.security import generate_password_hash  # noqa: E402

database.initialize()

import web_app  # noqa: E402



class OperationsOutageTests(unittest.TestCase):
    def setUp(self):
        # other test files share and reset the database, so set the logins for each test
        database.set_credential("dashboard_username", "u")
        database.set_credential("dashboard_password_hash", generate_password_hash("password1"))
        database.set_credential("alpaca_api_key", "k")
        database.set_credential("alpaca_secret_key", "s")
        from signin_helper import signed_in_client
        self.client = signed_in_client(web_app.app, "u")

    def test_alpaca_down_still_returns_history_and_a_reason(self):
        with mock.patch("executor.Executor"), mock.patch.object(web_app, "stale_orders", side_effect=ConnectionError("timed out")):
            r = self.client.get("/alpaca/api/operations")
        self.assertEqual(r.status_code, 200)
        body = r.get_json()
        self.assertEqual(body["stale"], [])
        self.assertIn("Could not reach Alpaca", body["stale_error"])
        self.assertIn("history", body)

    def test_alpaca_up_has_no_error(self):
        with mock.patch("executor.Executor"), mock.patch.object(web_app, "stale_orders", return_value=[]):
            r = self.client.get("/alpaca/api/operations")
        self.assertEqual(r.status_code, 200)
        self.assertIsNone(r.get_json()["stale_error"])


if __name__ == "__main__":
    unittest.main()
