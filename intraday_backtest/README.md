# Intraday backtester

Tests five long-only strategies on 5-minute bars **after trading costs**, against the same daily signal your bot uses.
It does not place orders and does not touch the bot or your Alpaca account (it only downloads historical bars).

| name | what it is |
|---|---|
| `trend_baseline` | today's bot incl. the market-hours gate: daily SMA20/50 + ADX state, entry/exit 15 min after the open, held overnight; exits use the bot's `exit_policy.py` (2.5 x ATR stop, 10% max-loss floor, SELL only closes at break-even or better) |
| `trend_timed` | same direction and exits, but entry waits for a pullback to session VWAP (fallback 11:30 ET) |
| `orb` | opening-range breakout (09:30-10:00 range), stop at range midpoint, target 1R, flat at the close, one trade a day |
| `orb_daily` | `orb` only on days when the daily signal is BUY |
| `vwap_pullback` | in daily-BUY names: dip under VWAP then reclaim; stop under the dip, target 1.5R, flat at the close |

## Run it (Windows PowerShell, in this folder)

```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt

$env:ALPACA_API_KEY    = "your paper key"        # or put both in a .env file in this folder
$env:ALPACA_SECRET_KEY = "your paper secret"

py fetch_data.py --symbols ACN,AAPL,SPY,NVDA,SMCI,CRWD --days 365
py run_backtest.py --symbols ACN,AAPL,SPY,NVDA,SMCI,CRWD --cost-bps 5
```

Trend exit settings mirror the bot's: `--max-loss-pct 10`, `--trailing-atr-mult 0`, `--min-exit-profit-pct 0`;
add `--no-loss-guard` to test the old bot (SELL exits at any price).

Results land in `results/`: `report.md` (read this first), `summary.csv`, `trades.csv` (times are New York local).
Run the tests with `py -m unittest discover -s tests -v`.

## Exit-policy study (daily bars): is there a better way to sell?

```powershell
py exit_study.py --symbols ACN,AAPL,SPY,NVDA,SMCI,CRWD,SPCX --cost-bps 5
```

Needs only the `*_1day.csv` files from `fetch_data.py`. It runs the bot's own entries under seven exit rules
(`current`, `max_loss_only`, `guard_only`, `loss_guard`, `guard_trail_2/3/4`) and writes `results_exit\report.md`.
`exit_policy.py` here is a copy of the bot's `app/exit_policy.py`, so the study tests the live rules exactly.
Prefer a policy that wins on most symbols AND in total; daily trading makes few trades, so one stock proves nothing.

## Strategy comparison (daily bars): which strategy suits which stock?

```powershell
py strategy_study.py --symbols ACN,AAPL,SPY,NVDA,SMCI,CRWD --cost-bps 5
```

Runs the bot's four switchable strategies (`sma_adx`, `donchian`, `rsi2`, `macd`) with the same stops, loss guard and costs, using
the bot's own `../app/strategy_library.py`. Writes `results_strategies\report.md` with results, per-symbol returns, buy and hold,
and the best strategy per symbol. `--strategies donchian,rsi2` limits the list; the exit options match `run_backtest.py`.
The bot's fresh-signal-after-a-stop rule is applied by default; `--allow-immediate-reentry` turns it off for comparison.
Choose by the pattern across many symbols, not by one stock's best number.

## Reading the report

1. **Look at the cost table first.** If average profit per trade is not clearly positive at 5 and 10 bps per side, stop there.
2. A strategy only gets the verdict **CANDIDATE** if it has 50+ trades, a bootstrap 95% range above zero, and is profitable in
   both halves of the period. Anything else is **NOT PROVEN**. CANDIDATE means "worth paper-trading", never "will make money".
3. Use many symbols and at least a year. A handful of trades proves nothing (the report says so).

## Assumptions (all deliberately pessimistic)

- Trades at the open of the bar after the signal bar; daily signals use the last completed daily bar only (no look-ahead).
- A stop gapped through fills at the bar's open; a bar touching both stop and target counts as the stop.
- No re-entry on the same session after a stop-out. Long only. Fixed $10,000 per trade for comparability.
- Cost = `--cost-bps` per side (spread + slippage). Alpaca charges no commission on US stocks.
- Free Alpaca data is the IEX feed: prices are fine, but volume (so VWAP) is approximate and bars can be missing for thin stocks.
- Backtests are in-sample. Passing one is the start of paper-testing, not the end.

## Sanity check

On pure random-walk data the intraday strategies average about 0 bps before costs and lose after costs.
That is the correct result: the tool should not find an edge where none exists.
