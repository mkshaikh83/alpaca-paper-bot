#!/bin/sh
set -eu
ROOT=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
APP=/opt/alpaca-paper-bot
DB="$APP/data/alpaca.db"
VERSION=$(cat "$ROOT/VERSION" 2>/dev/null || echo unknown)

# Print the addresses the dashboard can be reached on: every IPv4 address
# this machine has (from its network settings), plus its hostname.
show_dashboard_urls() {
    found=0
    for ip in $(hostname -I 2>/dev/null); do
        case "$ip" in *:*|127.*|169.254.*|172.17.*) continue;; esac
        echo "  https://$ip/alpaca/"
        found=1
    done
    [ "$found" -eq 1 ] || echo '  http://<this server address>/alpaca/ (no IPv4 address found; check: ip -4 addr)'
    echo "  https://$(hostname)/alpaca/ (if your network resolves the name $(hostname))"
    echo "  (self-signed certificate: your browser will ask you to accept it the first time)"
}
[ "$(id -u)" -eq 0 ] || { echo 'ERROR: run with sudo' >&2; exit 1; }
# Some zip clients/download paths don't preserve the executable bit on
# extraction. Re-assert it here rather than depend on that, since this
# script directly execs validate_install.sh later.
chmod +x "$ROOT/install.sh" "$ROOT/uninstall.sh" "$ROOT/validate_install.sh" "$ROOT/update.sh" 2>/dev/null || true
[ -f "$ROOT/app/main.py" ] && [ -f "$ROOT/app/web_app.py" ] && [ -f "$ROOT/systemd/alpaca-paper-bot.service" ] || { echo 'ERROR: incomplete package' >&2; exit 1; }
command -v apt-get >/dev/null 2>&1 || { echo 'ERROR: this installer requires Debian, Ubuntu, or Raspberry Pi OS with apt-get' >&2; exit 1; }
for script in "$ROOT/install.sh" "$ROOT/uninstall.sh" "$ROOT/validate_install.sh"; do sh -n "$script"; done
printf 'Alpaca paper API key: '
IFS= read -r API_KEY
[ -n "$API_KEY" ] || { echo 'ERROR: API key is required' >&2; exit 1; }
printf 'Alpaca paper secret key: '
stty -echo
IFS= read -r SECRET_KEY
stty echo
printf '\nInitial symbol [AAPL]: '
IFS= read -r INITIAL_SYMBOL
INITIAL_SYMBOL=${INITIAL_SYMBOL:-AAPL}
printf 'Initial long pool [1000]: '
IFS= read -r INITIAL_POOL
INITIAL_POOL=${INITIAL_POOL:-1000}
case "$INITIAL_SYMBOL" in *[!A-Za-z0-9.-]*|'') echo 'ERROR: invalid symbol' >&2; exit 1;; esac
case "$INITIAL_POOL" in *[!0-9.]*|'') echo 'ERROR: invalid pool' >&2; exit 1;; esac
printf '\nThe dashboard needs a username and password.\n'
printf 'Dashboard username: '
IFS= read -r DASH_USER
[ -n "$DASH_USER" ] || { echo 'ERROR: dashboard username is required' >&2; exit 1; }
printf 'Dashboard password (min 8 characters): '
stty -echo
IFS= read -r DASH_PASS
stty echo
printf '\n'
[ ${#DASH_PASS} -ge 8 ] || { echo 'ERROR: dashboard password must be at least 8 characters' >&2; exit 1; }
printf '\nTwo-step sign-in asks for a 6-digit code from an authenticator app as well as the password.\n'
printf 'It is needed to use Kestrel from the internet. Without it, Kestrel only accepts sign-ins\n'
printf 'from your home network. Use two-step sign-in? [Y/n] '
IFS= read -r USE_2FA
case "$USE_2FA" in [Nn]*) USE_2FA=no;; *) USE_2FA=yes;; esac
export DEBIAN_FRONTEND=noninteractive
apt-get update
apt-get install -y python3 python3-venv python3-pip nginx curl nodejs sqlite3 unzip ca-certificates openssl
python3 -m py_compile "$ROOT/app/"*.py
node --check "$ROOT/app/web/app.js"
if ! id alpaca >/dev/null 2>&1; then useradd --system --home-dir "$APP" --shell /usr/sbin/nologin alpaca; fi
install -d -o alpaca -g alpaca -m 0750 "$APP" "$APP/data" "$APP/data/backups" "$APP/logs" "$APP/reports" "$APP/web"
cp "$ROOT/app/"*.py "$APP/"
cp "$ROOT/app/requirements.txt" "$APP/"
cp "$ROOT/app/web/"* "$APP/web/"
install -o root -g root -m 0755 "$ROOT/app/alpaca-bot-control" /usr/local/sbin/alpaca-bot-control
python3 -m venv "$APP/venv"
"$APP/venv/bin/pip" install --upgrade pip setuptools wheel
"$APP/venv/bin/pip" install -r "$APP/requirements.txt"
chown -R alpaca:alpaca "$APP"
chmod 0750 "$APP" "$APP/data" "$APP/logs" "$APP/reports"
chmod 0640 "$APP/"*.py "$APP/requirements.txt" "$APP/web/"*
# cd into $APP first: when a script is piped into python via stdin ("python -"),
# sys.path[0] resolves to the CURRENT WORKING DIRECTORY at the time python
# runs, not to $APP. Without this, "import database" fails with
# ModuleNotFoundError on a fresh install, because the shell's CWD at this
# point is wherever install.sh was invoked from (e.g. the extracted zip's
# own directory), not $APP where database.py actually lives. runuser does
# not change the working directory on its own in this invocation form, so
# this has to be set explicitly rather than relied upon.
cd "$APP"
API_KEY="$API_KEY" SECRET_KEY="$SECRET_KEY" INITIAL_SYMBOL="$INITIAL_SYMBOL" INITIAL_POOL="$INITIAL_POOL" DASH_USER="$DASH_USER" DASH_PASS="$DASH_PASS" runuser -u alpaca -- env ALPACA_DB_PATH="$DB" "$APP/venv/bin/python" - <<'PY'
import os
from database import initialize,connect,now,set_credential
from werkzeug.security import generate_password_hash
initialize()
set_credential('alpaca_api_key',os.environ['API_KEY'])
set_credential('alpaca_secret_key',os.environ['SECRET_KEY'])
set_credential('dashboard_username',os.environ['DASH_USER'])
set_credential('dashboard_password_hash',generate_password_hash(os.environ['DASH_PASS']))
symbol=os.environ['INITIAL_SYMBOL'].upper();pool=float(os.environ['INITIAL_POOL'])
with connect() as db:
    db.execute("INSERT INTO symbols(symbol,enabled,pool_limit,updated_at) VALUES(?,?,?,?) ON CONFLICT(symbol) DO UPDATE SET enabled=1,pool_limit=excluded.pool_limit,updated_at=excluded.updated_at",(symbol,1,pool,now()))
    assert db.execute('PRAGMA integrity_check').fetchone()[0]=='ok'
print('Database and initial symbol created:',symbol)
print('Dashboard credentials set for user:',os.environ['DASH_USER'])
PY
install -o root -g root -m 0644 "$ROOT/systemd/alpaca-paper-bot.service" /etc/systemd/system/alpaca-paper-bot.service
install -o root -g root -m 0644 "$ROOT/systemd/alpaca-dashboard.service" /etc/systemd/system/alpaca-dashboard.service
install -o root -g root -m 0644 "$ROOT/logrotate/alpaca-paper-bot" /etc/logrotate.d/alpaca-paper-bot
sh "$ROOT/make_cert.sh"
install -o root -g root -m 0644 "$ROOT/nginx/alpaca-paper-bot.conf" /etc/nginx/sites-available/alpaca-paper-bot
rm -f /etc/nginx/sites-enabled/default
ln -sfn /etc/nginx/sites-available/alpaca-paper-bot /etc/nginx/sites-enabled/alpaca-paper-bot
cat > /etc/sudoers.d/alpaca-paper-bot-web <<'EOF'
alpaca ALL=(root) NOPASSWD: /usr/local/sbin/alpaca-bot-control restart, /usr/local/sbin/alpaca-bot-control status
EOF
chmod 0440 /etc/sudoers.d/alpaca-paper-bot-web
nginx -t
systemctl daemon-reload
systemctl enable --now nginx alpaca-dashboard.service alpaca-paper-bot.service
# "enable --now" is a no-op if nginx is already running, which it usually
# is by this point (the earlier "apt-get install nginx" auto-starts it
# with the stock default config via its postinst script). Without an
# explicit reload here, nginx keeps serving that original default config
# forever and never picks up the /alpaca/ site we just installed — every
# request through it 404s even though the Flask app itself is fine.
systemctl reload nginx
sleep 5
"$ROOT/validate_install.sh"
unset DASH_PASS API_KEY SECRET_KEY
echo ''
if [ "$USE_2FA" = yes ]; then
    echo 'Now set up two-step sign-in. Have your authenticator app ready.'
    runuser -u alpaca -- env ALPACA_DB_PATH="$DB" "$APP/venv/bin/python" "$APP/setup_2fa.py" || echo 'Two-step sign-in is not set up yet; nobody can sign in until it is. Run: sudo -u alpaca /opt/alpaca-paper-bot/venv/bin/python /opt/alpaca-paper-bot/setup_2fa.py'
else
    runuser -u alpaca -- env ALPACA_DB_PATH="$DB" "$APP/venv/bin/python" "$APP/setup_2fa.py" --off --yes
fi
echo "Kestrel V$VERSION clean installation completed successfully."
echo 'Open the dashboard at:'
show_dashboard_urls
echo "Sign in with your username and password (and authenticator code, if you turned it on). To change the password later: sudo -u alpaca ALPACA_DB_PATH=$DB $APP/venv/bin/python $APP/set_dashboard_password.py"
