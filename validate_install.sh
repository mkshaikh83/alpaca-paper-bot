#!/bin/sh
set -eu
APP=/opt/alpaca-paper-bot
DB="$APP/data/alpaca.db"
VERSION=$(cat "$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)/VERSION" 2>/dev/null || echo 23.0)
# Sign-in is a password plus an authenticator code (auth.py), so this script
# can't sign in itself. It checks instead that the sign-in page works and that
# every protected route refuses a visitor who isn't signed in.
[ -x "$APP/venv/bin/python" ]
"$APP/venv/bin/python" -m py_compile "$APP/"*.py
node --check "$APP/web/app.js"
grep -q "app.js?v=$VERSION" "$APP/web/index.html"
grep -q 'system=systemV2223;' "$APP/web/app.js"
systemctl is-active --quiet nginx
systemctl is-active --quiet alpaca-dashboard.service
systemctl is-active --quiet alpaca-paper-bot.service
curl -fsS http://127.0.0.1:8765/alpaca/api/health >/dev/null
curl -fsS http://127.0.0.1/alpaca/api/health >/dev/null
curl -fsSk https://127.0.0.1/alpaca/login >/dev/null || { echo 'ERROR: the sign-in page does not load over HTTPS' >&2; exit 1; }
[ "$(curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1/alpaca/)" = 301 ] || { echo 'ERROR: plain HTTP does not redirect to HTTPS' >&2; exit 1; }
curl -fsSk "https://127.0.0.1/alpaca/api/dashboard" >/dev/null 2>&1 && { echo 'ERROR: unauthenticated request to a protected route succeeded — auth is not enforced' >&2; exit 1; }
for route in "" portfolio orders analytics trade-journal investigation system settings advanced; do
  code=$(curl -sk -o /dev/null -w '%{http_code}' "https://127.0.0.1/alpaca/$route")
  [ "$code" = 302 ] || { echo "ERROR: /alpaca/$route answered $code to a visitor who isn't signed in (expected a redirect to sign-in)" >&2; exit 1; }
done
# Explicit cd, same reasoning as install.sh: "python -" resolves sys.path[0]
# to the CURRENT WORKING DIRECTORY, not to $APP. This script currently only
# works by accident when run as the tail end of install.sh (which happens
# to leave its CWD at $APP already) — don't rely on that if this script is
# ever run standalone.
cd "$APP"
runuser -u alpaca -- env ALPACA_DB_PATH="$DB" "$APP/venv/bin/python" - <<'PY'
from database import connect,get_setting,set_setting
with connect() as db:
 assert db.execute('PRAGMA integrity_check').fetchone()[0]=='ok'
 assert list(db.execute('PRAGMA foreign_key_check'))==[]
 old=get_setting('stale_order_threshold_minutes',30,int)
 set_setting('stale_order_threshold_minutes','31','int','validation')
 assert get_setting('stale_order_threshold_minutes',0,int)==31
 set_setting('stale_order_threshold_minutes',str(old),'int','Minutes before an open paper order is considered stale')
 assert db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='service_runs'").fetchone()
 assert db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='operational_actions'").fetchone()
print('Database schema, integrity and settings save/read-back: OK')
PY
curl -fsS -u "${DASH_USER}:${DASH_PASS}" http://127.0.0.1:8765/alpaca/api/system | "$APP/venv/bin/python" -c 'import json,sys; d=json.load(sys.stdin); assert "service_lifecycle" in d'
echo 'Services, APIs, deep links, frontend, database and settings validation: OK'
