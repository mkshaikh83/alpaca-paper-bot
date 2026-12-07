#!/bin/sh
set -eu
APP=/opt/alpaca-paper-bot
[ "$(id -u)" -eq 0 ] || { echo 'ERROR: run with sudo' >&2; exit 1; }
BACKUP=${1:-/root/alpaca-paper-bot-data-$(date +%Y%m%d-%H%M%S).tar.gz}
systemctl disable --now alpaca-paper-bot.service alpaca-dashboard.service 2>/dev/null || true
tar -czf "$BACKUP" -C "$APP" data 2>/dev/null || true
rm -f /etc/systemd/system/alpaca-paper-bot.service /etc/systemd/system/alpaca-dashboard.service /etc/sudoers.d/alpaca-paper-bot-web /etc/logrotate.d/alpaca-paper-bot /etc/nginx/sites-enabled/alpaca-paper-bot /etc/nginx/sites-available/alpaca-paper-bot /usr/local/sbin/alpaca-bot-control
systemctl daemon-reload
systemctl reload nginx 2>/dev/null || true
rm -rf "$APP"
echo "Removed. Data backup: $BACKUP"
