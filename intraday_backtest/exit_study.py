"""
Exit-policy study on DAILY bars: same entries, different exits.

Entries are the bot's own (daily SMA20/50 + ADX state turns BUY -> buy at the next open, ATR measured at entry).
Only the way a position is closed changes between policies, so any difference in results is down to the exit rule.

    py exit_study.py --symbols ACN,AAPL,SPY,NVDA,SMCI,CRWD --cost-bps 5

Needs only the *_1day.csv files that fetch_data.py already downloads. Outputs results_exit/report.md and trades.csv.

Policies
  current          the old bot: strategy (SMA/ADX) exit at any price, ATR stop only
  max_loss_only    old bot + a hard stop 10% under entry
  guard_only       strategy exits only at a profit, ATR stop only          (blocking losses WITHOUT a cap)
  loss_guard       strategy exits only at a profit + 10% hard stop          (what the bot now does by default)
  guard_trail_2/3/4   loss_guard + a trailing stop 2/3/4 ATRs under the highest price since entry

Fill rules: orders fill at the next open, a stop that is gapped through fills at that open, a stop inside the day fills
at the stop price, the high-water mark only counts days that have finished (the live bot uses intraday highs, so
trailing stops here react a little later than they will live).
"""
from __future__ import annotations

import argparse
import os
import sys

import numpy as np
import pandas as pd

from daily_signal import add_indicators
from data_io import daily_frame, read_csv_bars
from exit_policy import ExitSettings, signal_exit_allowed, stop_levels
from metrics import summarize

POLICIES = {
    "current": dict(protect_signal_exit_at_loss=False, max_loss_pct=0.0, trailing_atr_mult=0.0),
    "max_loss_only": dict(protect_signal_exit_at_loss=False, max_loss_pct=10.0, trailing_atr_mult=0.0),
    "guard_only": dict(protect_signal_exit_at_loss=True, max_loss_pct=0.0, trailing_atr_mult=0.0),
    "loss_guard": dict(protect_signal_exit_at_loss=True, max_loss_pct=10.0, trailing_atr_mult=0.0),
    "guard_trail_2": dict(protect_signal_exit_at_loss=True, max_loss_pct=10.0, trailing_atr_mult=2.0),
    "guard_trail_3": dict(protect_signal_exit_at_loss=True, max_loss_pct=10.0, trailing_atr_mult=3.0),
    "guard_trail_4": dict(protect_signal_exit_at_loss=True, max_loss_pct=10.0, trailing_atr_mult=4.0),
}


def simulate(symbol: str, d: pd.DataFrame, s: ExitSettings, policy: str) -> list:
    """d: daily bars with open/high/low/close plus signal and atr (from add_indicators). Long only."""
    out, pos = [], None
    n = len(d)
    o_, h_, l_, c_ = (d[k].to_numpy(float) for k in ("open", "high", "low", "close"))
    sig, atr = d["signal"].to_numpy(), d["atr"].to_numpy(float)
    idx = list(d.index)

    def close(p, t, px, why):
        out.append({"symbol": symbol, "strategy": policy, "entry_time": p["t"], "exit_time": idx[t], "entry_px": p["px"],
                    "exit_px": float(px), "entry_reason": "signal", "exit_reason": why})

    for t in range(1, n):
        o, h, l = o_[t], h_[t], l_[t]
        prev_sig, prev_atr = sig[t - 1], atr[t - 1]
        stopped = False
        if pos is not None:
            lv = stop_levels(pos["px"], pos["atr"], pos["hw"], s)
            why = "stop" if lv.binding == "atr" else f"stop-{lv.binding}"
            if o <= lv.effective:
                close(pos, t, o, why + "-gap"); pos, stopped = None, True
            elif prev_sig == "SELL" and signal_exit_allowed(o, pos["px"], s)[0]:
                close(pos, t, o, "strategy"); pos = None
            elif l <= lv.effective:
                close(pos, t, lv.effective, why); pos, stopped = None, True
        if pos is None and not stopped and prev_sig == "BUY" and prev_atr == prev_atr and prev_atr > 0:
            pos = {"t": idx[t], "px": o, "atr": prev_atr, "hw": o}
            lv = stop_levels(pos["px"], pos["atr"], pos["hw"], s)
            if l <= lv.effective:
                close(pos, t, lv.effective, "stop" if lv.binding == "atr" else f"stop-{lv.binding}"); pos = None
        if pos is not None:
            pos["hw"] = max(pos["hw"], h)
    if pos is not None:
        close(pos, n - 1, c_[-1], "end-of-data")
    return out


def run(symbols, data_dir, cost_bps, stop_mult, notional):
    frames, trades = {}, []
    for sym in symbols:
        p = os.path.join(data_dir, f"{sym}_1day.csv")
        if not os.path.exists(p):
            raise FileNotFoundError(f"{sym}: missing {p} - run fetch_data.py first")
        frames[sym] = add_indicators(daily_frame(read_csv_bars(p)))
        for name, kw in POLICIES.items():
            trades.extend(simulate(sym, frames[sym], ExitSettings(stop_mult=stop_mult, **kw), name))
    cols = ["symbol", "strategy", "entry_time", "exit_time", "entry_px", "exit_px", "entry_reason", "exit_reason"]
    return pd.DataFrame(trades, columns=cols), frames


def report(trades, symbols, cost_bps, notional, stop_mult):
    rows = {}
    for name in POLICIES:
        t = trades[trades.strategy == name]
        s = summarize(t, cost_bps, notional)
        net = (t["exit_px"] * (1 - cost_bps / 1e4) / (t["entry_px"] * (1 + cost_bps / 1e4)) - 1) if len(t) else pd.Series(dtype=float)
        s["worst_trade_pct"] = float(net.min() * 100) if len(net) else np.nan
        s["avg_hold_days"] = s["avg_hold_hours"] / 24 if len(t) else np.nan
        rows[name] = s
    summ = pd.DataFrame(rows).T
    cols = ["trades", "win_rate_pct", "avg_net_bps", "median_net_bps", "profit_factor", "total_pnl", "max_drawdown", "worst_trade_pct", "avg_hold_days"]
    per = {}
    for name in POLICIES:
        per[name] = {sym: float((trades[(trades.strategy == name) & (trades.symbol == sym)].pipe(
            lambda t: (t["exit_px"] * (1 - cost_bps / 1e4) / (t["entry_px"] * (1 + cost_bps / 1e4)) - 1).sum() * 100)))
            for sym in symbols}
    per = pd.DataFrame(per).T
    base = per.loc["current"]
    wins = {name: int((per.loc[name] > base).sum()) for name in POLICIES if name != "current"}
    ties = {name: int((per.loc[name] == base).sum()) for name in POLICIES if name != "current"}
    mix = trades.groupby(["strategy", "exit_reason"]).size().unstack(fill_value=0).reindex(list(POLICIES))

    L = ["# Exit-policy study (daily bars)\n",
         f"Symbols: {', '.join(symbols)}  |  cost per side: {cost_bps:g} bps  |  ATR stop: {stop_mult:g} x ATR at entry  |  "
         f"${notional:,.0f} per trade\n",
         "Same entries for every policy. Only the exit rule differs.\n",
         "## Results after costs\n", summ[cols].astype(float).round(2).to_markdown() + "\n",
         "## Total return per symbol, summed over its trades (%)\n", per.round(1).to_markdown() + "\n",
         "## Does it beat the old exit?\n"]
    for name in wins:
        diff = float((per.loc[name] - base).sum())
        L.append(f"- **{name}**: better than `current` on {wins[name]} of {len(symbols)} symbols ({ties[name]} tied); "
                 f"summed difference {diff:+.1f} percentage points")
    L += ["\n## How trades ended (count)\n", mix.to_markdown() + "\n",
          "## Read this before acting on it\n",
          "- Daily trend trading makes few trades per symbol. Differences between policies on a handful of trades are noise.\n"
          "  Prefer a policy that is better on most symbols AND in aggregate, and don't read much into one stock.\n"
          "- `guard_only` shows what blocking loss exits does WITHOUT a hard cap: compare its worst_trade_pct with `loss_guard`.\n"
          "- Trailing stops usually cut the size of winners given back, at the cost of more early exits in choppy trends.\n"
          "- This is in-sample on past data. Pick by robustness, then paper-trade it.\n"]
    return summ, "\n".join(L)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--symbols", required=True)
    ap.add_argument("--data-dir", default="data")
    ap.add_argument("--out", default="results_exit")
    ap.add_argument("--cost-bps", type=float, default=5.0)
    ap.add_argument("--stop-mult", type=float, default=2.5)
    ap.add_argument("--notional", type=float, default=10_000.0)
    a = ap.parse_args(argv)
    symbols = [x.strip().upper() for x in a.symbols.split(",") if x.strip()]
    trades, _ = run(symbols, a.data_dir, a.cost_bps, a.stop_mult, a.notional)
    summ, text = report(trades, symbols, a.cost_bps, a.notional, a.stop_mult)
    os.makedirs(a.out, exist_ok=True)
    out = trades.copy()
    for c in ("entry_time", "exit_time"):
        out[c] = out[c].dt.strftime("%Y-%m-%d") if len(out) else out[c]
    out.to_csv(os.path.join(a.out, "trades.csv"), index=False)
    with open(os.path.join(a.out, "report.md"), "w", encoding="utf-8") as f:
        f.write(text)
    print(text)
    print(f"\nWrote {a.out}/report.md and trades.csv")
    return 0


if __name__ == "__main__":
    sys.exit(main())
