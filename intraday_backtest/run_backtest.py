"""
Run the intraday strategies on cached 5-minute + daily bars and write a report.

    py run_backtest.py --symbols ACN,AAPL,SPY,NVDA,SMCI --cost-bps 5

Outputs (in --out, default results/): trades.csv, summary.csv, report.md
"""
from __future__ import annotations

import argparse
import os
import sys

import pandas as pd

from daily_signal import add_indicators
from data_io import load_symbol
from metrics import buy_and_hold, summarize
from strategies import STRATEGIES, Params, run_strategy

COST_GRID = (0, 2, 5, 10)


def run_all(symbols, data_dir, params: Params, strategies, notional=10_000.0, cost_bps=5.0):
    trades, bench = [], {}
    for sym in symbols:
        sessions, daily = load_symbol(data_dir, sym)
        if not sessions:
            raise ValueError(f"{sym}: no regular-hours 5-minute bars found")
        daily_ind = add_indicators(daily)
        bench[sym] = buy_and_hold(sessions, cost_bps, params.settle_min)
        for name in strategies:
            trades.extend(run_strategy(name, sym, sessions, daily_ind, params))
    cols = ["symbol", "strategy", "entry_time", "exit_time", "entry_px", "exit_px", "entry_reason", "exit_reason"]
    df = pd.DataFrame(trades, columns=cols)
    return df, bench


def build_report(trades, bench, symbols, strategies, params, cost_bps, notional):
    rows = []
    for name in strategies:
        s = summarize(trades[trades.strategy == name], cost_bps, notional)
        s["strategy"] = name
        for c in COST_GRID:
            s[f"avg_bps_at_{c}bps_cost"] = summarize(trades[trades.strategy == name], c, notional)["avg_net_bps"]
        rows.append(s)
    summary = pd.DataFrame(rows).set_index("strategy")

    per_sym = {}
    for name in strategies:
        per_sym[name] = {sym: summarize(trades[(trades.strategy == name) & (trades.symbol == sym)], cost_bps, notional)["avg_net_bps"]
                         for sym in symbols}
    per_sym = pd.DataFrame(per_sym).T

    L = []
    L.append(f"# Intraday backtest report\n")
    L.append(f"Symbols: {', '.join(symbols)}  |  cost per side: {cost_bps:g} bps  |  notional per trade: ${notional:,.0f}  |  "
             f"opening settle: {params.settle_min} min  |  stop: {params.atr_mult:g} x daily ATR\n")
    guard = (f"SELL exits only at {params.min_exit_profit_pct:+g}% or better" if params.protect_signal_exit_at_loss
             else "SELL exits at any price")
    L.append(f"Trend exits: {guard}  |  max loss: {f'{params.max_loss_pct:g}%' if params.max_loss_pct > 0 else 'off'}  |  "
             f"trailing: {f'{params.trailing_atr_mult:g} x ATR' if params.trailing_atr_mult > 0 else 'off'}\n")
    L.append("## Results (after costs)\n")
    show = summary[["trades", "win_rate_pct", "avg_net_bps", "median_net_bps", "profit_factor", "total_pnl", "max_drawdown",
                    "ci95_lo_bps", "ci95_hi_bps", "first_half_bps", "second_half_bps", "avg_hold_hours"]].round(2)
    L.append(show.to_markdown() + "\n")
    L.append("## Verdicts\n")
    for name, v in summary["verdict"].items():
        L.append(f"- **{name}**: {v}")
    L.append("\n## Does it survive trading costs? (average net bps per trade)\n")
    L.append(summary[[f"avg_bps_at_{c}bps_cost" for c in COST_GRID]].round(2).to_markdown() + "\n")
    L.append("## By symbol (average net bps per trade at the chosen cost)\n")
    L.append(per_sym.round(2).to_markdown() + "\n")
    L.append("## Buy and hold over the same period (context only, after costs)\n")
    L.append(pd.Series(bench).mul(100).round(2).rename("return %").to_frame().to_markdown() + "\n")
    L.append("## How to read this\n")
    L.append("- **avg_net_bps**: average profit per trade in basis points (100 bps = 1%) after costs. Zero or negative = no edge.\n"
             "- **ci95**: a bootstrap 95% range for that average. If the low end is not above zero, the result could be luck.\n"
             "- **first_half / second_half**: the same average on the earlier and later half of the trades. A real edge should show in both.\n"
             "- A verdict of CANDIDATE means only 'worth paper-trading'. It is in-sample, on free (IEX) data, with assumed costs.\n"
             "- Fills are pessimistic: gapped stops fill at the open, stop beats target within a bar, and no re-entry after a stop the same day.\n"
             "- Intraday strategies usually fail on costs and slippage. Check the cost table before anything else.\n")
    return summary, "\n".join(L)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--symbols", required=True, help="comma separated, e.g. ACN,AAPL,SPY")
    ap.add_argument("--data-dir", default="data")
    ap.add_argument("--out", default="results")
    ap.add_argument("--strategies", default=",".join(STRATEGIES))
    ap.add_argument("--cost-bps", type=float, default=5.0, help="cost per side in bps (default 5 = 10 bps round trip)")
    ap.add_argument("--notional", type=float, default=10_000.0)
    ap.add_argument("--settle-min", type=int, default=15)
    ap.add_argument("--atr-mult", type=float, default=2.5)
    ap.add_argument("--max-loss-pct", type=float, default=10.0, help="trend hard stop under entry, %% (0 = off)")
    ap.add_argument("--trailing-atr-mult", type=float, default=0.0, help="trend trailing stop in daily ATRs (0 = off)")
    ap.add_argument("--min-exit-profit-pct", type=float, default=0.0, help="trend SELL signal only exits at this gain or more")
    ap.add_argument("--no-loss-guard", action="store_true", help="trend SELL signal exits at any price (the old bot)")
    a = ap.parse_args(argv)

    symbols = [s.strip().upper() for s in a.symbols.split(",") if s.strip()]
    strategies = [s.strip() for s in a.strategies.split(",") if s.strip()]
    params = Params(settle_min=a.settle_min, atr_mult=a.atr_mult, max_loss_pct=a.max_loss_pct,
                    trailing_atr_mult=a.trailing_atr_mult, min_exit_profit_pct=a.min_exit_profit_pct,
                    protect_signal_exit_at_loss=not a.no_loss_guard)
    trades, bench = run_all(symbols, a.data_dir, params, strategies, a.notional, a.cost_bps)
    summary, report = build_report(trades, bench, symbols, strategies, params, a.cost_bps, a.notional)
    os.makedirs(a.out, exist_ok=True)
    out_trades = trades.copy()          # plain New York local times: no mixed daylight-saving offsets in the CSV
    for col in ("entry_time", "exit_time"):
        out_trades[col] = out_trades[col].dt.strftime("%Y-%m-%d %H:%M") if len(out_trades) else out_trades[col]
    out_trades.to_csv(os.path.join(a.out, "trades.csv"), index=False)
    summary.to_csv(os.path.join(a.out, "summary.csv"))
    with open(os.path.join(a.out, "report.md"), "w", encoding="utf-8") as f:
        f.write(report)
    print(report)
    print(f"\nWrote {a.out}/report.md, summary.csv, trades.csv")
    return 0


if __name__ == "__main__":
    sys.exit(main())
