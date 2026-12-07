"""
Strategy comparison on DAILY bars: the bot's switchable strategies, side by side, with the bot's exits and costs.

    py strategy_study.py --symbols ACN,AAPL,SPY,NVDA,SMCI,CRWD --cost-bps 5

Uses the bot's own code (../app/strategy_library.py for entries and strategy exits, exit_policy.py for stops and
the loss guard), so what is tested is what the bot would do. Needs only the *_1day.csv files from fetch_data.py.
Outputs results_strategies/report.md and trades.csv.

Simulation rules (same as exit_study.py, plus the bot's fresh-signal-after-a-stop rule unless --allow-immediate-reentry): a signal seen at a day's close trades at the NEXT open; a stop gapped
through fills at that open, a stop inside the day fills at the stop price; the trailing high-water mark only counts
finished days; no re-entry on the day of a stop-out; long only; fixed notional per trade; cost per side in bps.
"""
from __future__ import annotations

import argparse
import os
import sys

import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(1, os.path.join(HERE, "..", "app"))   # strategy_library lives with the bot

import strategy_library as sl                         # noqa: E402
from data_io import daily_frame, read_csv_bars        # noqa: E402
from exit_policy import ExitSettings, signal_exit_allowed, stop_levels  # noqa: E402
from metrics import summarize                         # noqa: E402


def simulate(symbol: str, d: pd.DataFrame, key: str, p: dict, s: ExitSettings, fresh_signal_after_stop: bool = True) -> list:
    d = sl.add_base_indicators(d, p)
    entry, exit_, ready = (x.to_numpy() for x in sl.conditions(d, key, p))
    o_, h_, l_, c_ = (d[k].to_numpy(float) for k in ("open", "high", "low", "close"))
    atr = d["atr"].to_numpy(float)
    idx = list(d.index)
    out, pos = [], None
    need_reset = False          # after a stop: wait until the entry signal has been off on a completed day

    def close(t, px, why):
        out.append({"symbol": symbol, "strategy": key, "entry_time": pos["t"], "exit_time": idx[t], "entry_px": pos["px"],
                    "exit_px": float(px), "entry_reason": "signal", "exit_reason": why})

    for t in range(1, len(d)):
        o, h, l = o_[t], h_[t], l_[t]
        stopped = False
        if pos is not None:
            lv = stop_levels(pos["px"], pos["atr"], pos["hw"], s)
            why = "stop" if lv.binding == "atr" else f"stop-{lv.binding}"
            if o <= lv.effective:
                close(t, o, why + "-gap"); pos, stopped = None, True
            elif exit_[t - 1] and signal_exit_allowed(o, pos["px"], s)[0]:
                close(t, o, "strategy"); pos = None
            elif l <= lv.effective:
                close(t, lv.effective, why); pos, stopped = None, True
        if stopped and fresh_signal_after_stop:
            need_reset = True
        if need_reset and not stopped and not entry[t - 1]:
            need_reset = False
        if pos is None and not stopped and not need_reset and entry[t - 1] and atr[t - 1] == atr[t - 1] and atr[t - 1] > 0:
            pos = {"t": idx[t], "px": o, "atr": atr[t - 1], "hw": o}
            lv = stop_levels(pos["px"], pos["atr"], pos["hw"], s)
            if l <= lv.effective:
                close(t, lv.effective, "stop" if lv.binding == "atr" else f"stop-{lv.binding}"); pos = None
                need_reset = fresh_signal_after_stop
        if pos is not None:
            pos["hw"] = max(pos["hw"], h)
    if pos is not None:
        close(len(d) - 1, c_[-1], "end-of-data")
    return out


def run(symbols, data_dir, strategies, p, s, fresh_signal_after_stop=True):
    trades, frames = [], {}
    for sym in symbols:
        path = os.path.join(data_dir, f"{sym}_1day.csv")
        if not os.path.exists(path):
            raise FileNotFoundError(f"{sym}: missing {path} - run fetch_data.py first")
        frames[sym] = daily_frame(read_csv_bars(path))
        for key in strategies:
            trades.extend(simulate(sym, frames[sym], key, p, s, fresh_signal_after_stop))
    cols = ["symbol", "strategy", "entry_time", "exit_time", "entry_px", "exit_px", "entry_reason", "exit_reason"]
    return pd.DataFrame(trades, columns=cols), frames


def _net(t, cost_bps):
    c = cost_bps / 1e4
    return t["exit_px"] * (1 - c) / (t["entry_px"] * (1 + c)) - 1


def report(trades, frames, symbols, strategies, cost_bps, notional, s, fresh_signal_after_stop=True):
    rows = {}
    for key in strategies:
        t = trades[trades.strategy == key]
        r = summarize(t, cost_bps, notional)
        r["worst_trade_pct"] = float(_net(t, cost_bps).min() * 100) if len(t) else np.nan
        r["avg_hold_days"] = r["avg_hold_hours"] / 24 if len(t) else np.nan
        rows[key] = r
    summ = pd.DataFrame(rows).T
    cols = ["trades", "win_rate_pct", "avg_net_bps", "median_net_bps", "profit_factor", "total_pnl", "max_drawdown",
            "worst_trade_pct", "avg_hold_days", "verdict"]
    per = pd.DataFrame({key: {sym: float(_net(trades[(trades.strategy == key) & (trades.symbol == sym)], cost_bps).sum() * 100)
                              for sym in symbols} for key in strategies}).T
    bh = pd.Series({sym: float((frames[sym]["close"].iloc[-1] / frames[sym]["open"].iloc[1] - 1) * 100) for sym in symbols},
                   name="buy & hold %")
    best = per.idxmax(axis=0)
    names = {k: sl.STRATEGIES[k].name for k in strategies}
    L = ["# Strategy comparison (daily bars)\n",
         f"Symbols: {', '.join(symbols)}  |  cost per side: {cost_bps:g} bps  |  ${notional:,.0f} per trade  |  "
         f"stops: {s.stop_mult:g} x ATR, max loss {s.max_loss_pct:g}%, trailing "
         f"{f'{s.trailing_atr_mult:g} x ATR' if s.trailing_atr_mult else 'off'}  |  loss guard "
         f"{'on' if s.protect_signal_exit_at_loss else 'off'}  |  fresh signal after a stop "
         f"{'on' if fresh_signal_after_stop else 'off'}\n",
         "Same stops, costs and loss guard for every strategy. Only the entry and strategy-exit rules differ.\n",
         "## Results after costs\n",
         summ[cols].rename(index=names).to_markdown(floatfmt=".2f") + "\n",
         "## Total return per symbol, summed over its trades (%)\n",
         per.rename(index=names).round(1).to_markdown() + "\n",
         "## Buy and hold over the same period (context)\n", bh.round(1).to_frame().to_markdown() + "\n",
         "## Best strategy per symbol\n"]
    L += [f"- **{sym}**: {names[best[sym]]} ({per.loc[best[sym], sym]:+.1f}%)" for sym in symbols]
    L += ["\n## Read this before switching\n",
          "- A daily strategy makes few trades per symbol: a lead built on a handful of trades is noise. The verdict column needs "
          "50+ trades, a bootstrap range above zero and profit in both halves of the period.\n"
          "- Trend strategies (SMA/ADX, Donchian, MACD) and mean reversion (RSI pullback) win in different markets. "
          "One that is best on every symbol is rare; per-symbol choices are allowed for that reason, but pick by the pattern "
          "across many symbols, not by the single best number (that is curve-fitting).\n"
          "- RSI pullback needs 200+ days of history before its first trade; fetch_data.py's default covers that.\n"
          "- In-sample on past data with assumed costs. Paper-trade a switch before trusting it.\n"]
    return summ, "\n".join(L)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--symbols", required=True)
    ap.add_argument("--strategies", default=",".join(sl.STRATEGIES), help=f"comma separated, from {', '.join(sl.STRATEGIES)}")
    ap.add_argument("--data-dir", default="data")
    ap.add_argument("--out", default="results_strategies")
    ap.add_argument("--cost-bps", type=float, default=5.0)
    ap.add_argument("--notional", type=float, default=10_000.0)
    ap.add_argument("--stop-mult", type=float, default=2.5)
    ap.add_argument("--max-loss-pct", type=float, default=10.0)
    ap.add_argument("--trailing-atr-mult", type=float, default=0.0)
    ap.add_argument("--min-exit-profit-pct", type=float, default=0.0)
    ap.add_argument("--no-loss-guard", action="store_true", help="strategy exits sell at any price")
    ap.add_argument("--allow-immediate-reentry", action="store_true",
                    help="after a stop, buy again as soon as the entry signal is on (the bot before this setting)")
    a = ap.parse_args(argv)
    symbols = [x.strip().upper() for x in a.symbols.split(",") if x.strip()]
    strategies = [x.strip() for x in a.strategies.split(",") if x.strip()]
    unknown = [k for k in strategies if not sl.is_known(k)]
    if unknown:
        ap.error(f"unknown strategy {', '.join(unknown)}; choose from {', '.join(sl.STRATEGIES)}")
    s = ExitSettings(stop_mult=a.stop_mult, protect_signal_exit_at_loss=not a.no_loss_guard,
                     min_exit_profit_pct=a.min_exit_profit_pct, max_loss_pct=a.max_loss_pct, trailing_atr_mult=a.trailing_atr_mult)
    fresh = not a.allow_immediate_reentry
    trades, frames = run(symbols, a.data_dir, strategies, sl.params_from(), s, fresh)
    _, text = report(trades, frames, symbols, strategies, a.cost_bps, a.notional, s, fresh)
    os.makedirs(a.out, exist_ok=True)
    out = trades.copy()
    for col in ("entry_time", "exit_time"):
        out[col] = out[col].dt.strftime("%Y-%m-%d") if len(out) else out[col]
    out.to_csv(os.path.join(a.out, "trades.csv"), index=False)
    with open(os.path.join(a.out, "report.md"), "w", encoding="utf-8") as f:
        f.write(text)
    print(text)
    print(f"\nWrote {a.out}/report.md and trades.csv")
    return 0


if __name__ == "__main__":
    sys.exit(main())
