# Alpaca Paper Bot V22.2.3 Clean Installer

Run `sudo ./install.sh` on a clean Debian, Ubuntu, or Raspberry Pi OS host. Read `docs/INSTALLATION_GUIDE.md` first.

This package contains the complete application source, Python requirements, systemd services, Nginx proxy, log rotation, validation, uninstall tooling and documentation. No credentials or previous database are included.

## Stop-loss ATR persistence and Trade Journal reasons

**The stop level no longer changes when the bot restarts.** A long position's stop is
`entry price - (ATR at entry x ATR stop multiplier)`. The ATR measured at entry used to live
only in memory, so any restart silently replaced it with the *current* ATR, moving the stop of
every open position. It is now stored in the `position_entries` table (`app/entry_store.py`).

- If an open position has no stored entry (it predates this feature, or was opened by hand),
  the bot adopts the **current** ATR once, logs that it did, and keeps it fixed from then on.
  The true entry ATR of such a position cannot be recovered.
- Stop-loss exits are now submitted with `reason="stop-loss"`, and every bot order's id is saved
  in the `trades` table.
- An entry record whose position has vanished (closed by hand or by the broker) is retired so
  its old ATR can never be reused for a later position.

**The Trade Journal now shows why a trade closed.** Journal rows are built from the realised-P&L
ledger, which has prices and times but no reasons, so they used to read "Historical realised
close". The journal now links each row back to the bot's own log line (by order id where one
exists, otherwise the closest log line within two minutes) and shows `Stop-loss`, `Strategy
exit` or `Manual close`, plus the entry ATR and stop level when a `position_entries` record
exists. Existing rows are repaired the next time the Trade Journal page loads. Trades that cannot
be matched say "reason not recorded" instead of a vague placeholder.

Run the tests with `python3 -m unittest discover -s tests -v` (21 tests, including one that
drives the real trading loop with a fake broker through buy, restart, dip and stop-out).

## Market-hours gate (v22.2.3+)

Stock orders are only sent while the US market is open, and not in the first 15 minutes after the open.
Decisions made overnight or at the weekend wait for the session instead of queueing a market order that fills at the
next opening print. Protective stop-loss exits are the exception: they go out as soon as the market is open, with no settle delay,
so a stock that gaps through its stop is sold at once. Crypto symbols (`BTC/USD`) are never gated. If the broker clock cannot be read,
entries and strategy exits wait while stop-loss exits still go through.

| setting | default | meaning |
|---|---|---|
| `market_hours_only` | `true` | `false` restores the old always-submit behaviour |
| `open_settle_minutes` | `15` | minutes after 09:30 New York before entries/strategy exits are sent |

The log shows `Market gate: closed: ...` once per cycle and `SYMBOL: SELL signal deferred; ...` per deferred signal.

## Exit rules: loss protection, max-loss stop, trailing stop

Added after SPCX was sold at -13.7% by an ADX/SMA reversal while its ATR stop (2.5 x ATR) sat even lower.

| setting | default | meaning |
|---|---|---|
| `protect_signal_exit_at_loss` | `true` | the SMA/ADX exit only sells when the position is at a profit; at a loss the bot holds and the protective stop decides |
| `min_exit_profit_pct` | `0` | gain over entry required before a strategy exit may sell (0 = break-even) |
| `max_loss_pct` | `10` | hard stop: sell if the price falls this % below entry even when the ATR stop is wider (0 disables) |
| `trailing_atr_mult` | `0` | trailing stop this many entry-ATRs below the highest price since entry (0 = off) |

The stop is the highest of the ATR stop, the max-loss floor and the trailing stop, and it only ever moves up. Stops are the only exits
allowed to take a loss. Blocking signal exits at a loss WITHOUT the max-loss floor is risky on volatile stocks (the loser would run to a
very wide ATR stop), which is why the floor is on by default. Stop exits are labelled `stop-loss`, `stop-loss:max-loss` or
`stop-loss:trailing` in the Trade Journal. The highest price since entry is stored in `position_entries.high_water` (added automatically).
Change settings in the dashboard or with `database.set_setting`. Run the exit study in the backtest folder before turning on trailing.
