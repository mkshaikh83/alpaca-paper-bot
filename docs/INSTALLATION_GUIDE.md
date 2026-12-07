# Alpaca Paper Bot V22.2.3 Clean Installation Guide

## Scope

This package installs Alpaca Paper Bot V22.2.3 on a clean Debian, Ubuntu, or Raspberry Pi OS host. The installer creates the service account, application folders, Python environment, SQLite database, Nginx reverse proxy, systemd services, log rotation and initial configuration.

## Requirements

- Debian, Ubuntu, or Raspberry Pi OS with `apt-get`
- Root or sudo access
- Internet access during installation for operating-system and Python packages
- Alpaca paper API key and secret
- An initial symbol and long pool allocation
- Port 80 available for Nginx

## Install

```bash
unzip alpaca_paper_bot_v22_2_3_clean_install.zip
cd alpaca_paper_bot_v22_2_3_clean_install
sudo ./install.sh
```

The installer prompts for the Alpaca paper API key, secret, initial symbol and initial pool. The secret is entered without terminal echo.

## Automated work

1. Checks the package and operating system.
2. Installs Python, venv, pip, Nginx, curl, Node.js, SQLite and supporting packages.
3. Creates the `alpaca` system account.
4. Creates `/opt/alpaca-paper-bot` and protected data, log and report folders.
5. Installs the complete application and web interface.
6. Creates the Python virtual environment and installs dependencies.
7. Creates the SQLite database and all current schemas.
8. Stores the supplied credentials in the protected SQLite database.
9. Creates the initial symbol configuration.
10. Installs systemd services, Nginx proxy, sudo control rule and log rotation.
11. Enables and starts Nginx, dashboard and bot services.
12. Validates syntax, services, APIs, deep links, database integrity, settings save/read-back and frontend version.

## Access

Open:

```text
http://SERVER_ADDRESS/alpaca/
```

## Verification

```bash
sudo ./validate_install.sh
sudo systemctl status alpaca-paper-bot.service alpaca-dashboard.service nginx --no-pager
```

## Uninstall

```bash
sudo ./uninstall.sh
```

A database backup archive is created under `/root` before removal.

## Troubleshooting

```bash
sudo journalctl -u alpaca-paper-bot.service -n 100 --no-pager
sudo journalctl -u alpaca-dashboard.service -n 100 --no-pager
sudo nginx -t
curl -fsS http://127.0.0.1/alpaca/api/health
```

If installation stops, retain the full console output. The installer does not report success until all validation checks pass.
