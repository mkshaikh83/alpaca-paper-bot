# V23.0

- Four switchable strategies (SMA+ADX, Donchian 20/10, RSI(2) pullback, MACD), chosen globally or per symbol in Settings
- Smarter stops: ATR stop, 10% max-loss floor, optional trailing stop, and a loss guard so a strategy exit never sells below entry
- Fresh signal after a stop: no immediate re-buy after a stop-loss
- Market-hours gate: no orders while the market is closed, stops only in the first 15 minutes
- `update.sh`: one-command update from git with backups and automatic rollback
- The version now lives in one `VERSION` file; install and update print the server's real addresses

# V22.2.3 Clean Installation Release

This is the first clean-machine installer for the cumulative V22.2.3 baseline. It includes long and short position integrity, authoritative order intent, symbol overrides, Investigation workflow, service lifecycle evidence, the Operational Control Centre and the consolidated System page.
