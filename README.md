# Kestrel V23.4

A trading bot for Alpaca (paper trading today). The code, services and install folder keep the name `alpaca-paper-bot`, so existing installs update in place.

Kestrel is served over HTTPS (self-signed certificate by default). Sign-in needs a password and, unless you switch it off for home-network-only use, an authenticator code. Set up two-step sign-in on the server: `sudo -u alpaca /opt/alpaca-paper-bot/venv/bin/python /opt/alpaca-paper-bot/setup_2fa.py`. To reach Kestrel from the internet, see [docs/INTERNET_ACCESS.md](docs/INTERNET_ACCESS.md).

**User guide:** [docs/Kestrel_User_Guide.pdf](docs/Kestrel_User_Guide.pdf) covers installing, the dashboard, strategies, stops, sign-in and HTTPS, HAProxy, backtesting and troubleshooting. The V22.2.3 documents in `docs/` are kept for reference and describe the older version.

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
| `reentry_requires_fresh_signal` | `true` | after any stop-loss, only buy that symbol again once its BUY signal has switched off on a completed day and back on |

The stop is the highest of the ATR stop, the max-loss floor and the trailing stop, and it only ever moves up. Stops are the only exits
allowed to take a loss. Blocking signal exits at a loss WITHOUT the max-loss floor is risky on volatile stocks (the loser would run to a
very wide ATR stop), which is why the floor is on by default. Stop exits are labelled `stop-loss`, `stop-loss:max-loss` or
`stop-loss:trailing` in the Trade Journal. The highest price since entry is stored in `position_entries.high_water` (added automatically).
Change settings in the dashboard or with `database.set_setting`. Run the exit study in the backtest folder before turning on trailing.

## Switchable strategies

Choose how the bot decides when to buy and when to sell, globally or per symbol, from **Settings → Strategy**
(or a symbol's page in Portfolio). The code is in `app/strategy_library.py`.

| key | strategy | buys when | sells when | suits |
|---|---|---|---|---|
| `sma_adx` (default) | SMA crossover + ADX | short SMA > long SMA, ADX ≥ threshold | short SMA < long SMA, ADX ≥ threshold | steady trends |
| `donchian` | Donchian breakout | close above the previous 20-day high | close below the previous 10-day low | breakouts into new trends |
| `rsi2` | RSI(2) pullback | RSI(2) < 10 while above the 200-day SMA | close above the 5-day SMA | dips in long-term uptrends |
| `macd` | MACD momentum | MACD above its signal line and above zero | MACD below its signal line | accelerating trends |

- **What every strategy shares:** the protective stops (ATR, max-loss, trailing), the loss guard on strategy exits, the
  market-hours gate, pools and sizing. Short selling keeps its own SMA/ADX bearish rule whatever strategy is chosen.
- **Open positions keep their exit rules.** The strategy that opened a position is stored in `position_entries.strategy`, and it
  decides that position's strategy exit until it is sold. A switch changes new entries only. Positions opened before this version
  have no recorded strategy and follow the current one.
- **History:** the bot requests enough daily bars for the chosen strategy (RSI pullback needs 200+ trading days). Until a
  strategy has enough history it gives no signal, but stops still run.
- **Settings:** `strategy` (global), a per-symbol choice in `symbol_strategy_overrides.strategy` (empty = follow global), and the
  parameters `donchian_entry_days`, `donchian_exit_days`, `rsi_period`, `rsi_entry_below`, `rsi_trend_sma`, `rsi_exit_sma`,
  `macd_fast`, `macd_slow`, `macd_signal`, all editable on the Settings page. Every switch is written to the configuration audit.
- **Logs and journal:** each cycle logs `strategy=<key>` and the indicator values behind the signal. Strategy exits are labelled
  `strategy` (SMA/ADX, unchanged) or `strategy:<key>`. BUY notes carry `strategy=<key>`.
- **API:** `GET /api/strategies`, `PUT /api/strategies/global {"strategy": key}`, `PUT /api/strategies/symbol/<SYMBOL> {"strategy": key|null}`.
- **Before switching**, compare them on real history: `py intraday_backtest\strategy_study.py --symbols ...` (see that folder's README).

## Installing and updating from GitHub

**New server** (Debian, Ubuntu or Raspberry Pi OS):

```bash
git clone https://github.com/mkshaikh83/alpaca-paper-bot.git
cd alpaca-paper-bot
sudo sh install.sh
```

The repository is private, so the server needs GitHub access to clone (a personal access token or a deploy key).
`install.sh` asks for the Alpaca paper keys, the first symbol and pool, and the dashboard login, then installs everything.

**Existing server** (keeps your keys, settings, symbols, trades and history):

```bash
cd ~/alpaca-paper-bot
git pull
sudo sh update.sh
```

`update.sh` checks the package, backs up the installed code and the database to `/opt/alpaca-paper-bot/data/backups`,
copies the new code, updates Python packages only when `requirements.txt` changed, refreshes the systemd, nginx and
logrotate files only when they changed, restarts both services and checks they stay up and answer the health check. If
any of that fails it puts the previous code back automatically. It keeps the 10 newest backups.

- Undo the last update: `sudo sh update.sh --rollback` (or `--rollback /opt/alpaca-paper-bot/data/backups/code-YYYYMMDD-HHMMSS`).
- A rollback restores code, not the database: schema changes are additive, so older code still runs on the newer database.
  To restore data as well, stop both services and copy a `alpaca-YYYYMMDD-HHMMSS.db` backup over `data/alpaca.db`.
- Do not re-run `install.sh` to update: it asks for the keys again and resets the initial symbol's pool.

## Fresh signal after a stop

A trend signal stays "on" for weeks, so after a stop-loss the bot used to buy the same symbol back the next morning and
could be stopped out again and again (SMCI did this four times in two weeks in February 2025 in the backtest). With
`reentry_requires_fresh_signal` on (the default), a symbol whose last position ended in any stop-loss is only bought again
once its entry signal has been off on at least one completed daily bar since the stop, and is on again. The log shows
`BUY held; stopped out on <date> ...` while it waits. It uses the strategy that would make the new purchase, is worked out
from the database and the bars each cycle (so restarts don't reset it), and is switched on or off on the Settings page
(Strategy panel).

Backtest on ACN, AAPL, SPY, NVDA, SMCI and CRWD over two years (daily bars, 5 bps per side, same stops and loss guard):
SMA + ADX went from 33 trades, 30% winners, about $0 and a -$19,115 worst drawdown to 19 trades, 47% winners, +$12,254 and
-$6,868, better or equal on every symbol. It also helped RSI(2) and made Donchian no different, but reduced MACD's result.
Still only 19 trades for SMA + ADX: a strong lead, not proof. `strategy_study.py --allow-immediate-reentry` shows the old behaviour.
