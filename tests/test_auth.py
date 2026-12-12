"""
Kestrel sign-in (auth.py): password + authenticator code, sessions, lockouts,
forged-request protection and security headers.

Run from the project root:   python3 -m unittest discover -s tests -v
"""
import os
import re
import sys
import tempfile
import time
import unittest
from unittest import mock

_TMP = tempfile.mkdtemp()
os.environ["ALPACA_DB_PATH"] = os.path.join(_TMP, "data", "alpaca.db")
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))

import pyotp                                   # noqa: E402
from werkzeug.security import generate_password_hash  # noqa: E402

import auth                                    # noqa: E402
import database                                # noqa: E402

database.initialize()
import web_app                                 # noqa: E402

SECRET = pyotp.random_base32()
B = "/alpaca"


def csrf_from(resp):
    return re.search(r'name="csrf" value="([^"]+)"', resp.get_data(as_text=True)).group(1)


class AuthTests(unittest.TestCase):
    def setUp(self):
        database.set_credential("dashboard_username", "khurram")
        database.set_credential("dashboard_password_hash", generate_password_hash("correct horse battery"))
        database.set_credential("totp_secret", SECRET)
        database.set_credential("totp_last_step", "0")
        database.set_credential("session_epoch", "e1")
        database.set_credential("require_2fa", "1")
        with database.connect() as db:
            db.execute("DELETE FROM login_attempts")
        self.c = web_app.app.test_client()

    # ---- helpers
    def password_step(self, user="khurram", pw="correct horse battery", c=None, **kw):
        c = c or self.c
        token = csrf_from(c.get(B + "/login"))
        return c.post(B + "/login", data={"csrf": token, "username": user, "password": pw, "next": kw.get("next", "")},
                      headers=kw.get("headers", {}))

    def code_step(self, code, c=None):
        c = c or self.c
        token = csrf_from(c.get(B + "/login/code"))
        return c.post(B + "/login/code", data={"csrf": token, "code": code})

    def sign_in(self, c=None):
        c = c or self.c
        r = self.password_step(c=c)
        self.assertEqual(r.status_code, 302)
        step = int(time.time()) // 30
        return self.code_step(pyotp.TOTP(SECRET).at(step * 30), c=c)

    # ---- the guard
    def test_pages_redirect_and_api_refuses_when_signed_out(self):
        r = self.c.get(B + "/settings")
        self.assertEqual(r.status_code, 302)
        self.assertIn("/alpaca/login?next=/alpaca/settings", r.headers["Location"])
        r = self.c.get(B + "/api/dashboard")
        self.assertEqual(r.status_code, 401)
        self.assertEqual(self.c.get(B + "/api/health").status_code, 200)

    def test_basic_auth_no_longer_works(self):
        import base64
        hdr = {"Authorization": "Basic " + base64.b64encode(b"khurram:correct horse battery").decode()}
        self.assertEqual(self.c.get(B + "/api/dashboard", headers=hdr).status_code, 401)

    def test_no_2fa_means_nobody_signs_in(self):
        database.set_credential("totp_secret", "")
        r = self.c.get(B + "/login", headers={"X-Forwarded-For": "192.168.50.31"})
        self.assertIn("setup_2fa.py", r.get_data(as_text=True))
        r = self.c.get(B + "/login", headers={"X-Forwarded-For": "81.2.69.160"})
        self.assertNotIn("setup_2fa.py", r.get_data(as_text=True))   # no server details for the internet
        r = self.c.post(B + "/login", data={"username": "khurram", "password": "correct horse battery"})
        self.assertNotEqual(r.status_code, 302)
        self.assertEqual(self.c.get(B + "/api/dashboard").status_code, 401)

    # ---- the happy path
    def test_full_sign_in_then_sign_out(self):
        r = self.sign_in()
        self.assertEqual(r.status_code, 302)
        self.assertEqual(r.headers["Location"], B + "/")
        self.assertEqual(self.c.get(B + "/").status_code, 200)
        r = self.c.post(B + "/logout", headers={"X-Requested-With": "AlpacaAdmin"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self.c.get(B + "/api/dashboard").status_code, 401)

    def test_password_alone_is_not_enough(self):
        self.password_step()
        self.assertEqual(self.c.get(B + "/").status_code, 302)
        self.assertEqual(self.c.get(B + "/api/dashboard").status_code, 401)

    def test_next_goes_back_to_the_page_but_never_off_site(self):
        self.assertEqual(auth.safe_next(B, B + "/orders"), B + "/orders")
        for bad in ("https://evil.example/", "//evil.example/", B + "/../x\\y", "/elsewhere", B + "/login"):
            self.assertEqual(auth.safe_next(B, bad), B + "/", bad)

    # ---- wrong answers and limits
    def test_wrong_password_and_wrong_username_look_the_same(self):
        a = self.password_step(pw="nope").get_data(as_text=True)
        b = self.password_step(user="someone", pw="nope").get_data(as_text=True)
        self.assertIn("Wrong username or password", a)
        self.assertIn("Wrong username or password", b)

    def test_a_code_works_only_once(self):
        step = int(time.time()) // 30
        code = pyotp.TOTP(SECRET).at(step * 30)
        self.password_step()
        self.assertEqual(self.code_step(code).status_code, 302)
        c2 = web_app.app.test_client()
        self.password_step(c=c2)
        self.assertEqual(self.code_step(code, c=c2).status_code, 401)

    def test_recovery_code_works_once(self):
        codes = auth.new_recovery_codes()
        self.password_step()
        self.assertEqual(self.code_step(codes[0]).status_code, 302)
        c2 = web_app.app.test_client()
        self.password_step(c=c2)
        self.assertEqual(self.code_step(codes[0], c=c2).status_code, 401)

    def test_account_locks_after_five_failures(self):
        for _ in range(5):
            self.password_step(pw="wrong")
        r = self.password_step()  # right password, but locked
        self.assertEqual(r.status_code, 429)
        self.assertIn("paused", r.get_data(as_text=True))

    def test_wrong_codes_count_towards_the_lock(self):
        for _ in range(5):
            self.password_step()
            self.code_step("000000")
        self.assertEqual(self.password_step().status_code, 429)

    def test_lock_expires(self):
        for _ in range(5):
            self.password_step(pw="wrong")
        later = time.time() + auth.ACCOUNT_LOCK_MINUTES * 60 + 5
        with mock.patch("auth.time.time", return_value=later):
            self.assertEqual(auth.account_locked_for(), 0)

    # ---- sessions
    def test_session_ends_after_12_hours(self):
        self.sign_in()
        later = time.time() + 12 * 3600 + 60
        with mock.patch("auth.time.time", return_value=later):
            self.assertEqual(self.c.get(B + "/api/dashboard").status_code, 401)

    def test_password_or_2fa_change_signs_everyone_out(self):
        self.sign_in()
        auth.sign_out_everywhere()
        self.assertEqual(self.c.get(B + "/api/dashboard").status_code, 401)

    def test_pending_password_step_expires(self):
        self.password_step()
        later = time.time() + auth.PENDING_MINUTES * 60 + 5
        with mock.patch("auth.time.time", return_value=later):
            self.assertEqual(self.c.get(B + "/login/code").status_code, 302)

    # ---- forged requests
    def test_changes_need_the_app_header(self):
        self.sign_in()
        r = self.c.put(B + "/api/admin/settings", json={"settings": {}})
        self.assertEqual(r.status_code, 403)

    def test_changes_from_another_site_are_refused(self):
        self.sign_in()
        r = self.c.put(B + "/api/admin/settings", json={"settings": {}},
                       headers={"X-Requested-With": "AlpacaAdmin", "Origin": "https://evil.example"})
        self.assertEqual(r.status_code, 403)

    def test_login_form_needs_its_token(self):
        r = self.c.post(B + "/login", data={"username": "khurram", "password": "correct horse battery"})
        self.assertEqual(r.status_code, 400)

    # ---- two-step sign-in switched off (home network only)
    def lan(self):
        return {"X-Forwarded-For": "192.168.50.31"}

    def internet(self):
        return {"X-Forwarded-For": "81.2.69.160, 192.168.50.20"}

    def test_2fa_off_password_signs_in_from_home_network(self):
        database.set_credential("require_2fa", "0")
        database.set_credential("totp_secret", "")
        c = self.c
        token = csrf_from(c.get(B + "/login", headers=self.lan()))
        r = c.post(B + "/login", headers=self.lan(),
                   data={"csrf": token, "username": "khurram", "password": "correct horse battery"})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(r.headers["Location"], B + "/")
        self.assertEqual(c.get(B + "/api/strategies", headers=self.lan()).status_code, 200)

    def test_2fa_off_refuses_the_internet(self):
        database.set_credential("require_2fa", "0")
        r = self.c.get(B + "/login", headers=self.internet())
        self.assertEqual(r.status_code, 403)
        self.assertIn("Home network only", r.get_data(as_text=True))
        r = self.c.post(B + "/login", headers=self.internet(),
                        data={"csrf": "x", "username": "khurram", "password": "correct horse battery"})
        self.assertNotEqual(r.status_code, 302)

    def test_2fa_off_session_does_not_work_from_the_internet(self):
        database.set_credential("require_2fa", "0")
        token = csrf_from(self.c.get(B + "/login", headers=self.lan()))
        self.c.post(B + "/login", headers=self.lan(),
                    data={"csrf": token, "username": "khurram", "password": "correct horse battery"})
        self.assertEqual(self.c.get(B + "/api/strategies", headers=self.lan()).status_code, 200)
        self.assertEqual(self.c.get(B + "/api/strategies", headers=self.internet()).status_code, 401)

    def test_turning_2fa_back_on_ends_password_only_sessions(self):
        database.set_credential("require_2fa", "0")
        token = csrf_from(self.c.get(B + "/login", headers=self.lan()))
        self.c.post(B + "/login", headers=self.lan(),
                    data={"csrf": token, "username": "khurram", "password": "correct horse battery"})
        database.set_credential("require_2fa", "1")
        self.assertEqual(self.c.get(B + "/api/strategies", headers=self.lan()).status_code, 401)

    def test_2fa_is_on_unless_switched_off(self):
        database.set_credential("require_2fa", "")
        self.assertTrue(auth.two_factor_required())

    # ---- transport
    def test_security_headers_and_https_cookie(self):
        r = self.c.get(B + "/login")
        for h in ("Content-Security-Policy", "X-Frame-Options", "X-Content-Type-Options", "Referrer-Policy"):
            self.assertIn(h, r.headers)
        self.assertNotIn("Strict-Transport-Security", r.headers)
        https = {"X-Forwarded-Proto": "https"}
        r = self.c.get(B + "/login", headers=https)
        self.assertIn("Strict-Transport-Security", r.headers)
        token = csrf_from(r)
        r = self.c.post(B + "/login", headers=https,
                        data={"csrf": token, "username": "khurram", "password": "correct horse battery"})
        cookie = r.headers.get("Set-Cookie", "")
        for flag in ("Secure", "HttpOnly", "SameSite=Lax"):
            self.assertIn(flag, cookie)

    def test_client_ip_through_haproxy_and_nginx(self):
        app = web_app.app
        cases = [
            # (X-Forwarded-For seen by the app, expected client)
            ("81.2.69.160, 192.168.50.20", "81.2.69.160"),                 # internet -> HAProxy -> nginx
            ("1.2.3.4, 81.2.69.160, 192.168.50.20", "81.2.69.160"),        # spoofed header can't hide the real one
            ("192.168.50.31", "192.168.50.31"),                            # LAN, direct to nginx
        ]
        for xff, expected in cases:
            with app.test_request_context(B + "/login", headers={"X-Forwarded-For": xff},
                                          environ_base={"REMOTE_ADDR": "127.0.0.1"}):
                self.assertEqual(auth.client_ip(), expected, xff)


if __name__ == "__main__":
    unittest.main()
