# V23.4: HTTPS by default, optional two-step sign-in

- The installer and update.sh create a self-signed certificate (make_cert.sh) for the Pi's name and addresses; nginx serves Kestrel on HTTPS and redirects HTTP to it; your own certificate at the same path is never replaced
- Two-step sign-in is now a choice at install time; switched off (setup_2fa.py --off) Kestrel accepts a password alone only from your home network, never from the internet
- Fix: waitress was dropping the forwarded headers, so sign-in attempts were logged and rate-limited as coming from the Pi itself and HTTPS wasn't detected; it now keeps them (it only listens on 127.0.0.1 behind nginx)

# V23.3: secure sign-in

- New sign-in page with the Kestrel logo, replacing the browser's Basic Auth box
- Two-step sign-in: password, then a 6-digit authenticator code, every time; 8 one-time recovery codes
- 2FA is set up from the server's command line (setup_2fa.py), never over the web
- Sessions last 12 hours; changing the password or 2FA signs every device out; Sign out button in the header
- 5 wrong attempts lock sign-in for 15 minutes; 20 failures from one address block it; all logged
- Protection against forged cross-site requests on every change (previously missing)
- Security headers on every page (CSP, frame, sniffing, referrer; HSTS over HTTPS)
- Ready for HTTPS behind HAProxy: see docs/INTERNET_ACCESS.md
- New dependencies: pyotp, qrcode (installed by update.sh)

# V23.2: Alpaca status

- New "Alpaca" pill in the header (normal, maintenance, slow, outage) from Alpaca's public status page; click it to open the page
- A banner on every page during Alpaca maintenance or incidents, with the times in your time zone and Alpaca's own notice
- Only the parts of Alpaca the bot uses count (the trading API for paper or live, and stock market data)
- The status page is checked every 5 minutes with a short time limit, and needs no API keys
- Since V23.1: time limits on every Alpaca call, the bot waits out Alpaca outages at start-up, the System page loads during an outage, 30-day position charts

# V23.1: Kestrel

- New name and look: Kestrel, with a new logo, colours and fonts on every page
- A PAPER badge on every page (it will turn into a red LIVE badge once live trading exists)
- Five menu sections (Overview, Positions, Activity, Research, Settings); the older pages sit in a second row under their section
- New Overview page: equity chart with 1W/1M/3M/All, open P&L, pool in use, each open position with its strategy, stop level and distance, a plain-English feed of what the bot did, and closed-trade stats
- Market open/closed and bot status in the header; the page still loads when Alpaca is unreachable
- Fix: the Strategy panel on Settings appeared four times
- New endpoint: GET /api/overview

# V23.0

- Four switchable strategies (SMA+ADX, Donchian 20/10, RSI(2) pullback, MACD), chosen globally or per symbol in Settings
- Smarter stops: ATR stop, 10% max-loss floor, optional trailing stop, and a loss guard so a strategy exit never sells below entry
- Fresh signal after a stop: no immediate re-buy after a stop-loss
- Market-hours gate: no orders while the market is closed, stops only in the first 15 minutes
- `update.sh`: one-command update from git with backups and automatic rollback
- The version now lives in one `VERSION` file; install and update print the server's real addresses

# V22.2.3 Clean Installation Release

This is the first clean-machine installer for the cumulative V22.2.3 baseline. It includes long and short position integrity, authoritative order intent, symbol overrides, Investigation workflow, service lifecycle evidence, the Operational Control Centre and the consolidated System page.
