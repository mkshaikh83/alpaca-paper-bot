#!/bin/sh
# Update an EXISTING installation from this folder (a git clone or an unzipped package):
#
#     cd ~/alpaca-paper-bot && git pull && sudo sh update.sh
#
# What it does, in order:
#   1. checks the package (Python compiles, dashboard JS parses) and that an installation exists
#   2. backs up the installed code and takes a consistent copy of the database
#   3. stops the bot, copies the new code and dashboard files, updates Python packages only if
#      requirements.txt changed, refreshes systemd/nginx/logrotate files only if they changed
#   4. starts both services, waits, and checks they stay up and answer the health check
#   5. if anything in steps 3-4 fails, it puts the previous code back and restarts it
#   6. keeps the 10 newest code and database backups in data/backups and removes older ones
#
# What it does NOT touch: the database contents (your keys, settings, symbols, trades and history),
# the dashboard login, logs and reports. Database schema changes are additive and are applied by the
# bot itself when it starts.
#
#     sudo sh update.sh --rollback            restore the code from the most recent backup
#     sudo sh update.sh --rollback DIR        restore the code from a specific backup folder
#
# A fresh server needs install.sh instead (it creates the user, keys, services and database).
set -eu

ROOT=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
APP=${ALPACA_APP_DIR:-/opt/alpaca-paper-bot}       # overridable only for testing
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
ETC=${ALPACA_ETC_DIR:-/etc}
SBIN=${ALPACA_SBIN_DIR:-/usr/local/sbin}
DB="$APP/data/alpaca.db"
BACKUPS="$APP/data/backups"
STAMP=$(date +%Y%m%d-%H%M%S)
CODE_BACKUP="$BACKUPS/code-$STAMP"

say() { printf '%s\n' "$*"; }
die() { printf 'ERROR: %s\n' "$*" >&2; exit 1; }

[ "$(id -u)" -eq 0 ] || die 'run with sudo'

restore_code() {   # $1 = backup folder
    src=$1
    [ -d "$src" ] && [ -f "$src/main.py" ] || die "no usable code backup at $src"
    say "Restoring code from $src"
    systemctl stop alpaca-paper-bot.service 2>/dev/null || true
    cp "$src/"*.py "$APP/"
    [ -f "$src/requirements.txt" ] && cp "$src/requirements.txt" "$APP/"
    if [ -d "$src/web" ]; then cp "$src/web/"* "$APP/web/"; fi
    if [ -f "$src/alpaca-bot-control" ]; then install -o root -g root -m 0755 "$src/alpaca-bot-control" "$SBIN/alpaca-bot-control"; fi
    if [ -f "$src/requirements.txt" ]; then "$APP/venv/bin/pip" install -q -r "$APP/requirements.txt" || true; fi
    chown -R alpaca:alpaca "$APP/"*.py "$APP/requirements.txt" "$APP/web"
    chmod 0640 "$APP/"*.py "$APP/requirements.txt" "$APP/web/"*
    systemctl restart alpaca-dashboard.service alpaca-paper-bot.service
    say "Code restored. The database was not changed; its backup from the same run is next to the code backup."
}

if [ "${1:-}" = "--rollback" ]; then
    target=${2:-$(ls -1d "$BACKUPS"/code-* 2>/dev/null | sort | tail -n 1 || true)}
    [ -n "$target" ] || die "no code backups found in $BACKUPS"
    restore_code "$target"
    exit 0
fi
[ $# -eq 0 ] || die "unknown option: $1 (use --rollback [DIR])"

# ---- 1. checks: nothing is changed until all of these pass
[ -f "$ROOT/app/main.py" ] && [ -f "$ROOT/app/web_app.py" ] && [ -f "$ROOT/app/web/app.js" ] || die 'incomplete package (run this from the repo folder)'
[ -d "$APP" ] && [ -x "$APP/venv/bin/python" ] && [ -f "$DB" ] || die "no installation found at $APP - use install.sh for a new server"
id alpaca >/dev/null 2>&1 || die "user 'alpaca' is missing - use install.sh"
for script in "$ROOT/install.sh" "$ROOT/uninstall.sh" "$ROOT/validate_install.sh" "$ROOT/update.sh"; do
    [ -f "$script" ] && sh -n "$script"
done
"$APP/venv/bin/python" -m py_compile "$ROOT/app/"*.py
find "$ROOT/app" -name __pycache__ -prune -exec rm -rf {} + 2>/dev/null || true
if command -v node >/dev/null 2>&1; then node --check "$ROOT/app/web/app.js"; fi
say "Package checks passed."

# ---- 2. backups
install -d -o alpaca -g alpaca -m 0750 "$BACKUPS" "$CODE_BACKUP" "$CODE_BACKUP/web"
cp "$APP/"*.py "$CODE_BACKUP/"
cp "$APP/requirements.txt" "$CODE_BACKUP/" 2>/dev/null || true
cp "$APP/web/"* "$CODE_BACKUP/web/" 2>/dev/null || true
[ -f "$SBIN/alpaca-bot-control" ] && cp "$SBIN/alpaca-bot-control" "$CODE_BACKUP/"
chown -R alpaca:alpaca "$CODE_BACKUP"
DB_BACKUP="$BACKUPS/alpaca-$STAMP.db"
# SQLite's online backup: a consistent copy even while the bot or dashboard is writing.
runuser -u alpaca -- "$APP/venv/bin/python" -c '
import sqlite3, sys
src = sqlite3.connect(sys.argv[1]); dst = sqlite3.connect(sys.argv[2])
src.backup(dst); dst.close(); src.close()
chk = sqlite3.connect(sys.argv[2]); assert chk.execute("PRAGMA integrity_check").fetchone()[0] == "ok"; chk.close()
' "$DB" "$DB_BACKUP"
chmod 0600 "$DB_BACKUP"
say "Backed up code to $CODE_BACKUP and the database to $DB_BACKUP"

# ---- 3. install (any failure from here restores the previous code)
UPDATING=1
on_exit() {
    status=$?
    if [ "${UPDATING:-0}" = 1 ] && [ "$status" -ne 0 ]; then
        printf '\nUpdate failed (exit %s). Putting the previous version back.\n' "$status" >&2
        restore_code "$CODE_BACKUP" || printf 'Automatic restore failed: run  sudo sh %s --rollback %s\n' "$ROOT/update.sh" "$CODE_BACKUP" >&2
    fi
}
trap on_exit EXIT

systemctl stop alpaca-paper-bot.service
cp "$ROOT/app/"*.py "$APP/"
cp "$ROOT/app/web/"* "$APP/web/"
if ! cmp -s "$ROOT/app/requirements.txt" "$APP/requirements.txt"; then
    say "requirements.txt changed: updating Python packages"
    cp "$ROOT/app/requirements.txt" "$APP/"
    "$APP/venv/bin/pip" install -q -r "$APP/requirements.txt"
fi
install -o root -g root -m 0755 "$ROOT/app/alpaca-bot-control" "$SBIN/alpaca-bot-control"
chown -R alpaca:alpaca "$APP/"*.py "$APP/requirements.txt" "$APP/web"
chmod 0640 "$APP/"*.py "$APP/requirements.txt" "$APP/web/"*

units_changed=0
for unit in alpaca-paper-bot.service alpaca-dashboard.service; do
    if ! cmp -s "$ROOT/systemd/$unit" "$ETC/systemd/system/$unit"; then
        install -o root -g root -m 0644 "$ROOT/systemd/$unit" "$ETC/systemd/system/$unit"
        units_changed=1; say "Updated $unit"
    fi
done
[ "$units_changed" = 1 ] && systemctl daemon-reload
if ! cmp -s "$ROOT/logrotate/alpaca-paper-bot" "$ETC/logrotate.d/alpaca-paper-bot"; then
    install -o root -g root -m 0644 "$ROOT/logrotate/alpaca-paper-bot" "$ETC/logrotate.d/alpaca-paper-bot"
fi
# HTTPS: create the self-signed certificate if there is none (never replaces an existing one)
KESTREL_TLS_DIR="$ETC/ssl/kestrel" sh "$ROOT/make_cert.sh" || die 'could not create the TLS certificate'
if ! cmp -s "$ROOT/nginx/alpaca-paper-bot.conf" "$ETC/nginx/sites-available/alpaca-paper-bot"; then
    cp "$ETC/nginx/sites-available/alpaca-paper-bot" "$CODE_BACKUP/nginx-alpaca-paper-bot.conf" 2>/dev/null || true
    install -o root -g root -m 0644 "$ROOT/nginx/alpaca-paper-bot.conf" "$ETC/nginx/sites-available/alpaca-paper-bot"
    if ! nginx -t; then
        cp "$CODE_BACKUP/nginx-alpaca-paper-bot.conf" "$ETC/nginx/sites-available/alpaca-paper-bot" 2>/dev/null || true
        die 'the new nginx configuration failed nginx -t; kept the old one'
    fi
    systemctl reload nginx; say "Updated nginx site"
fi

# ---- 4. start and verify
systemctl restart alpaca-dashboard.service
systemctl start alpaca-paper-bot.service
WAIT=${ALPACA_UPDATE_WAIT:-20}
say "Waiting ${WAIT}s to make sure both services stay up..."
sleep "$WAIT"
systemctl is-active --quiet alpaca-dashboard.service || die 'the dashboard service did not stay up (journalctl -u alpaca-dashboard)'
systemctl is-active --quiet alpaca-paper-bot.service || die 'the bot service did not stay up (see logs/bot-error.log)'
curl -fsS "http://127.0.0.1:8765/alpaca/api/health" >/dev/null || die 'the dashboard does not answer its health check'
curl -fsS "http://127.0.0.1/alpaca/api/health" >/dev/null || die 'nginx does not reach the dashboard'
curl -fsSk "https://127.0.0.1/alpaca/api/health" >/dev/null || die 'nginx does not answer over HTTPS'

UPDATING=0
# keep the 10 newest code and database backups
KEEP=${ALPACA_KEEP_BACKUPS:-10}
for pattern in 'code-*' 'alpaca-*.db'; do
    ls -1d "$BACKUPS"/$pattern 2>/dev/null | sort | head -n "-$KEEP" | while IFS= read -r old; do rm -rf -- "$old"; done
done
version=""
if command -v git >/dev/null 2>&1 && git -C "$ROOT" rev-parse --short HEAD >/dev/null 2>&1; then
    version=" to $(git -C "$ROOT" rev-parse --abbrev-ref HEAD)@$(git -C "$ROOT" rev-parse --short HEAD)"
fi
say ""
say "Kestrel update to V$VERSION complete${version}. Both services are running."
say "Open the dashboard at:"
show_dashboard_urls
say "Backups: $CODE_BACKUP (code), $DB_BACKUP (database)"
say "Undo with: sudo sh $ROOT/update.sh --rollback"
if ! runuser -u alpaca -- env ALPACA_DB_PATH="$APP/data/alpaca.db" "$APP/venv/bin/python" -c "import sys; sys.path.insert(0, '$APP'); from database import get_credential; sys.exit(0 if get_credential('totp_secret') or get_credential('require_2fa') == '0' else 1)" 2>/dev/null; then
    say ""
    say "ACTION NEEDED: sign-in now needs an authenticator code, and it isn't set up yet."
    say "Nobody can sign in to the dashboard until you run (have your authenticator app ready):"
    say "    sudo -u alpaca $APP/venv/bin/python $APP/setup_2fa.py"
    say "Or, for home-network-only use without codes:"
    say "    sudo -u alpaca $APP/venv/bin/python $APP/setup_2fa.py --off"
fi
