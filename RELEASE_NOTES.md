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
