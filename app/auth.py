"""
Kestrel sign-in: password, then a 6-digit authenticator code, then a 12-hour session.

Replaces HTTP Basic Auth. Designed to be safe to put on the internet behind a
TLS-terminating proxy (HAProxy -> nginx -> waitress):

- Two steps: password, then a TOTP code (or a one-time recovery code). 2FA is
  set up from the server's command line (setup_2fa.py), never over the web, so
  nobody who only has the password can enrol a device.
- 2FA can be switched off for home-network-only use (setup_2fa.py --off). Then
  sign-in, and every session, only works from private (LAN/VPN) addresses: a
  password alone is never enough from the internet.
- Session: a signed cookie (HttpOnly, SameSite=Lax, Secure on HTTPS) that ends
  12 hours after sign-in. Changing the password or 2FA signs every device out.
- Guessing: 5 wrong attempts on the account locks it for 15 minutes; 20 failures
  from one address in 15 minutes blocks that address for the rest of the window.
  Every sign-in, failure and lock is written to the service events log.
- Forged requests: every change (POST/PUT/PATCH/DELETE) must carry the app's
  X-Requested-With header and, if the browser sends an Origin, come from this site.
- Fails closed: with no password or no 2FA set up, nobody can sign in.
"""
import hashlib
import hmac
import ipaddress
import json
import secrets
import time
from datetime import timedelta

import pyotp
from flask import Response, jsonify, redirect, request, session
from flask.sessions import SecureCookieSessionInterface
from werkzeug.security import check_password_hash

from database import connect, event, get_credential, initialize, set_credential

SESSION_HOURS = 12
PENDING_MINUTES = 5
ACCOUNT_MAX_FAILS = 5
ACCOUNT_LOCK_MINUTES = 15
IP_MAX_FAILS = 20
IP_WINDOW_MINUTES = 15
CSRF_HEADER = ("X-Requested-With", "AlpacaAdmin")
SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}


# ---------------------------------------------------------------- storage
def _ensure_schema():
    initialize()
    with connect() as db:
        db.execute("CREATE TABLE IF NOT EXISTS login_attempts (id INTEGER PRIMARY KEY AUTOINCREMENT, at REAL NOT NULL, "
                   "ip TEXT, username TEXT, stage TEXT NOT NULL, ok INTEGER NOT NULL)")
        db.execute("CREATE INDEX IF NOT EXISTS login_attempts_at ON login_attempts(at)")


def session_secret():
    """The key that signs session cookies; made once and kept in the credentials table."""
    secret = get_credential("session_secret")
    if not secret:
        secret = secrets.token_hex(32)
        set_credential("session_secret", secret)
    return secret


def session_epoch():
    return get_credential("session_epoch") or "0"


def sign_out_everywhere():
    """Invalidate every existing session (used when the password or 2FA changes)."""
    set_credential("session_epoch", secrets.token_hex(8))


def two_factor_ready():
    return bool(get_credential("totp_secret"))


def two_factor_required():
    """On unless someone has switched it off on the server (fail safe: unset means on)."""
    return get_credential("require_2fa") != "0"


def from_private_network():
    try:
        ip = ipaddress.ip_address(client_ip())
    except ValueError:
        return False
    return ip.is_private or ip.is_loopback


# ---------------------------------------------------------------- who is asking
def client_ip():
    """The real client address. Walks X-Forwarded-For from the right, skipping our own
    proxies (nginx on this host, HAProxy on the LAN), and stops at the first public address.
    A client can prepend anything it likes, but cannot hide the address HAProxy saw."""
    chain = [p.strip() for p in (request.headers.get("X-Forwarded-For") or "").split(",") if p.strip()]
    chain.append(request.remote_addr or "")
    for i in range(len(chain) - 1, -1, -1):
        try:
            ip = ipaddress.ip_address(chain[i])
        except ValueError:
            continue
        if not (ip.is_private or ip.is_loopback) or i == 0:
            return str(ip)
    return request.remote_addr or "unknown"


def request_is_https():
    return request.is_secure or request.headers.get("X-Forwarded-Proto", "").split(",")[0].strip().lower() == "https"


class KestrelSessionInterface(SecureCookieSessionInterface):
    """Mark the cookie Secure when the visitor came in over HTTPS (through HAProxy), and not on
    plain-HTTP LAN access, where a Secure cookie would never be sent back."""

    def get_cookie_secure(self, app):
        try:
            return request_is_https()
        except RuntimeError:
            return False


# ---------------------------------------------------------------- guessing limits
def _record(username, stage, ok):
    with connect() as db:
        db.execute("INSERT INTO login_attempts(at,ip,username,stage,ok) VALUES(?,?,?,?,?)",
                   (time.time(), client_ip(), (username or "")[:64], stage, 1 if ok else 0))
        db.execute("DELETE FROM login_attempts WHERE at < ?", (time.time() - 86400 * 30,))


def account_locked_for():
    """Seconds until the account unlocks, or 0. Counts consecutive failures since the last success."""
    with connect() as db:
        last_ok = db.execute("SELECT MAX(at) FROM login_attempts WHERE ok=1").fetchone()[0] or 0
        fails = db.execute("SELECT at FROM login_attempts WHERE ok=0 AND at>? ORDER BY at DESC LIMIT ?",
                           (last_ok, ACCOUNT_MAX_FAILS)).fetchall()
    if len(fails) < ACCOUNT_MAX_FAILS:
        return 0
    remaining = fails[0][0] + ACCOUNT_LOCK_MINUTES * 60 - time.time()
    return max(0, int(remaining))


def ip_blocked():
    with connect() as db:
        n = db.execute("SELECT COUNT(*) FROM login_attempts WHERE ok=0 AND ip=? AND at>?",
                       (client_ip(), time.time() - IP_WINDOW_MINUTES * 60)).fetchone()[0]
    return n >= IP_MAX_FAILS


def _fail(username, stage, message):
    _record(username, stage, False)
    event("WARNING", "auth", f"Failed sign-in ({stage}) for '{(username or '')[:64]}' from {client_ip()}: {message}")
    if account_locked_for():
        event("WARNING", "auth", f"Account locked for {ACCOUNT_LOCK_MINUTES} minutes after {ACCOUNT_MAX_FAILS} failed attempts")


# ---------------------------------------------------------------- checks
def check_password(username, password):
    stored_user = get_credential("dashboard_username")
    stored_hash = get_credential("dashboard_password_hash")
    if not stored_user or not stored_hash:
        return False
    user_ok = hmac.compare_digest((username or "").encode(), stored_user.encode())
    pass_ok = check_password_hash(stored_hash, password or "")  # always run, so timing doesn't reveal the username
    return user_ok and pass_ok


def _hash_code(code):
    return hashlib.sha256(("kestrel-recovery:" + code).encode()).hexdigest()


def check_code(code):
    """A current authenticator code (each usable once), or an unused recovery code."""
    code = "".join(ch for ch in (code or "") if ch.isalnum()).lower()
    secret = get_credential("totp_secret")
    if not secret:
        return False, None
    if code.isdigit() and len(code) == 6:
        totp = pyotp.TOTP(secret)
        now = int(time.time())
        last_used = int(get_credential("totp_last_step") or 0)
        for drift in (-1, 0, 1):  # allow 30 s of clock difference either way
            step = now // 30 + drift
            if step > last_used and hmac.compare_digest(totp.at(step * 30), code):
                set_credential("totp_last_step", str(step))
                return True, "authenticator"
        return False, None
    if len(code) == 10:
        hashes = json.loads(get_credential("recovery_codes") or "[]")
        h = _hash_code(code)
        if h in hashes:
            hashes.remove(h)
            set_credential("recovery_codes", json.dumps(hashes))
            event("WARNING", "auth", f"Recovery code used; {len(hashes)} left")
            return True, "recovery code"
    return False, None


def new_recovery_codes(n=8):
    codes = [secrets.token_hex(5) for _ in range(n)]  # 10 hex characters each
    set_credential("recovery_codes", json.dumps([_hash_code(c) for c in codes]))
    return [f"{c[:5]}-{c[5:]}" for c in codes]


# ---------------------------------------------------------------- session state
def signed_in():
    user = session.get("u")
    if not user or session.get("ep") != session_epoch():
        return False
    if time.time() - float(session.get("at", 0)) > SESSION_HOURS * 3600:
        return False
    if session.get("m") == "password-only" and (two_factor_required() or not from_private_network()):
        return False  # a password-only session never works from the internet, or once 2FA is back on
    return hmac.compare_digest(user, get_credential("dashboard_username") or "\0")


def csrf_token():
    if "csrf" not in session:
        session["csrf"] = secrets.token_urlsafe(24)
    return session["csrf"]


def form_csrf_ok():
    sent = request.form.get("csrf", "")
    return bool(sent) and hmac.compare_digest(sent, session.get("csrf", ""))


def same_origin():
    origin = request.headers.get("Origin")
    if not origin or origin == "null":
        return origin is None
    host = origin.split("://", 1)[-1].split("/", 1)[0]
    return host == request.host


def safe_next(base_path, target):
    """Only ever send people back to a page of this app after sign-in."""
    if target and target.startswith(base_path + "/") and not target.startswith("//") and "\\" not in target \
            and not target.startswith(base_path + "/login"):
        return target
    return base_path + "/"


# ---------------------------------------------------------------- wiring
def install(app, base_path, render_login):
    """Hook sign-in into the Flask app. render_login(step, **context) returns the page HTML."""
    _ensure_schema()
    app.secret_key = session_secret()
    app.session_interface = KestrelSessionInterface()
    app.config.update(SESSION_COOKIE_NAME="kestrel_session", SESSION_COOKIE_HTTPONLY=True,
                      SESSION_COOKIE_SAMESITE="Lax", SESSION_COOKIE_PATH=base_path or "/",
                      PERMANENT_SESSION_LIFETIME=timedelta(hours=SESSION_HOURS))

    login_path, code_path, logout_path = base_path + "/login", base_path + "/login/code", base_path + "/logout"
    public = {base_path + "/api/health", login_path, code_path}

    @app.before_request
    def _guard():
        path = request.path
        if path in public:
            if request.method not in SAFE_METHODS and not same_origin():
                return Response("Cross-site request refused.", 403)
            return None
        if not signed_in():
            if path.startswith(base_path + "/api/"):
                return jsonify({"error": "Signed out. Please sign in again.", "login": login_path}), 401
            if request.method in SAFE_METHODS:
                return redirect(f"{login_path}?next={path}")
            return Response("Signed out.", 401)
        if request.method not in SAFE_METHODS:
            name, value = CSRF_HEADER
            if request.headers.get(name) != value or not same_origin():
                return jsonify({"error": "Request refused: it did not come from the Kestrel page."}), 403
        return None

    @app.after_request
    def _security_headers(resp):
        h = resp.headers
        h.setdefault("X-Frame-Options", "DENY")
        h.setdefault("X-Content-Type-Options", "nosniff")
        h.setdefault("Referrer-Policy", "same-origin")
        h.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
        h.setdefault("Content-Security-Policy",
                     "default-src 'self'; script-src 'self' 'unsafe-inline'; "
                     "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; font-src 'self' https://fonts.gstatic.com; "
                     "img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; form-action 'self'; base-uri 'self'")
        if request_is_https():
            h.setdefault("Strict-Transport-Security", "max-age=31536000")
        if request.path.startswith((login_path, logout_path)):
            h["Cache-Control"] = "no-store"
        return resp

    def page(step, status=200, **ctx):
        return Response(render_login(step, csrf=csrf_token(), two_step=two_factor_required(), lan=from_private_network(), **ctx), status,
                        {"Content-Type": "text/html; charset=utf-8"})

    def password_only_refused():
        return (not two_factor_required()) and not from_private_network()

    @app.get(login_path)
    def login_form():
        if signed_in():
            return redirect(safe_next(base_path, request.args.get("next")))
        if two_factor_required() and not two_factor_ready():
            return page("setup")
        if password_only_refused():
            return page("lan-only", 403)
        return page("password", next=request.args.get("next", ""))

    @app.post(login_path)
    def login_submit():
        nxt = request.form.get("next", "")
        if not form_csrf_ok():
            return page("password", 400, next=nxt, error="Your sign-in page had expired. Please try again.")
        if two_factor_required() and not two_factor_ready():
            return page("setup")
        if password_only_refused():
            return page("lan-only", 403)
        username = request.form.get("username", "")
        if ip_blocked():
            return page("password", 429, next=nxt, error="Too many failed attempts from your network. Try again in 15 minutes.")
        locked = account_locked_for()
        if locked:
            return page("password", 429, next=nxt, username=username,
                        error=f"Too many failed attempts. Sign-in is paused for {max(1, locked // 60)} more minutes.")
        if not check_password(username, request.form.get("password", "")):
            _fail(username, "password", "wrong username or password")
            return page("password", 401, next=nxt, username=username, error="Wrong username or password.")
        session.clear()
        if not two_factor_required():  # home network only (checked above)
            _record(username, "password", True)
            event("INFO", "auth", f"Signed in as '{username}' from {client_ip()} with a password (two-step sign-in is off; home network only)")
            session.permanent = True
            session.update(u=username, at=time.time(), ep=session_epoch(), m="password-only", csrf=secrets.token_urlsafe(24))
            return redirect(safe_next(base_path, nxt))
        session.update(pending=username, pending_at=time.time(), pending_ep=session_epoch(), csrf=secrets.token_urlsafe(24))
        return redirect(f"{code_path}?next={nxt}" if nxt else code_path)

    def pending_ok():
        return (session.get("pending") and session.get("pending_ep") == session_epoch()
                and time.time() - float(session.get("pending_at", 0)) < PENDING_MINUTES * 60)

    @app.get(code_path)
    def code_form():
        if not pending_ok():
            return redirect(login_path)
        return page("code", next=request.args.get("next", ""))

    @app.post(code_path)
    def code_submit():
        nxt = request.form.get("next", "")
        if not pending_ok():
            return page("password", 401, next=nxt, error="That took too long. Please sign in again.")
        if not form_csrf_ok():
            return page("code", 400, next=nxt, error="Your sign-in page had expired. Please try again.")
        username = session["pending"]
        if ip_blocked() or account_locked_for():
            session.clear()
            return page("password", 429, next=nxt, error="Too many failed attempts. Sign-in is paused for 15 minutes.")
        ok, how = check_code(request.form.get("code", ""))
        if not ok:
            _fail(username, "code", "wrong or reused code")
            return page("code", 401, next=nxt, error="That code didn't work. Codes change every 30 seconds and each works once.")
        _record(username, "code", True)
        event("INFO", "auth", f"Signed in as '{username}' from {client_ip()} with {how}")
        session.clear()
        session.permanent = True
        session.update(u=username, at=time.time(), ep=session_epoch(), csrf=secrets.token_urlsafe(24))
        return redirect(safe_next(base_path, nxt))

    @app.post(logout_path)
    def logout():
        user = session.get("u")
        session.clear()
        if user:
            event("INFO", "auth", f"Signed out '{user}' from {client_ip()}")
        if request.headers.get(CSRF_HEADER[0]) == CSRF_HEADER[1]:
            return jsonify({"ok": True, "login": login_path})
        return redirect(login_path)
