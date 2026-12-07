"""Costs, summary statistics and an automatic 'is this actually proven?' verdict."""
from __future__ import annotations

import numpy as np
import pandas as pd


def net_returns(trades: pd.DataFrame, cost_bps: float) -> pd.Series:
    """Per-trade return after paying `cost_bps` (half-spread + slippage) on EACH side."""
    c = cost_bps / 1e4
    return trades["exit_px"] * (1 - c) / (trades["entry_px"] * (1 + c)) - 1.0


def summarize(trades: pd.DataFrame, cost_bps: float, notional: float, seed: int = 0) -> dict:
    empty = {"trades": 0, "win_rate_pct": np.nan, "avg_net_bps": np.nan, "median_net_bps": np.nan, "profit_factor": np.nan,
             "total_pnl": 0.0, "max_drawdown": 0.0, "ci95_lo_bps": np.nan, "ci95_hi_bps": np.nan,
             "first_half_bps": np.nan, "second_half_bps": np.nan, "avg_hold_hours": np.nan, "verdict": "NO TRADES"}
    if trades.empty:
        return empty
    t = trades.sort_values("entry_time").reset_index(drop=True)
    r = net_returns(t, cost_bps).to_numpy()
    n = len(r)
    wins, losses = r[r > 0].sum(), -r[r < 0].sum()
    pnl = np.cumsum(net_returns(t.sort_values("exit_time"), cost_bps).to_numpy() * notional)
    pnl = np.concatenate([[0.0], pnl])
    out = {"trades": n, "win_rate_pct": float((r > 0).mean() * 100), "avg_net_bps": float(r.mean() * 1e4),
           "median_net_bps": float(np.median(r) * 1e4), "profit_factor": float(wins / losses) if losses > 0 else np.inf,
           "total_pnl": float(pnl[-1]), "max_drawdown": float((pnl - np.maximum.accumulate(pnl)).min()),
           "avg_hold_hours": float(((t["exit_time"] - t["entry_time"]).dt.total_seconds() / 3600).mean())}
    if n >= 20:
        rng = np.random.default_rng(seed)
        means = rng.choice(r, size=(2000, n), replace=True).mean(axis=1) * 1e4
        out["ci95_lo_bps"], out["ci95_hi_bps"] = float(np.percentile(means, 2.5)), float(np.percentile(means, 97.5))
    else:
        out["ci95_lo_bps"] = out["ci95_hi_bps"] = np.nan
    h = n // 2
    out["first_half_bps"] = float(r[:h].mean() * 1e4) if h else np.nan
    out["second_half_bps"] = float(r[h:].mean() * 1e4) if n - h else np.nan
    out["verdict"] = verdict(out)
    return out


def verdict(s: dict) -> str:
    """Deliberately strict. A backtest that doesn't clear all four is NOT evidence of an edge."""
    if s["trades"] < 50:
        return "NOT PROVEN (fewer than 50 trades)"
    if not (s["ci95_lo_bps"] > 0):
        return "NOT PROVEN (confidence interval includes zero or negative)"
    if not (s["first_half_bps"] > 0 and s["second_half_bps"] > 0):
        return "NOT PROVEN (not profitable in both halves of the period)"
    return "CANDIDATE (worth paper-testing, not worth trusting yet)"


def buy_and_hold(sessions, cost_bps: float, settle_min: int = 15) -> float:
    """Return of buying the first settled bar and selling the last close, after costs (context only)."""
    first_ok = 9 * 60 + 30 + settle_min
    day0 = sessions[0][1]
    ok = day0[day0["minute"] >= first_ok]
    entry = float((ok if len(ok) else day0)["open"].iloc[0])
    exit_ = float(sessions[-1][1]["close"].iloc[-1])
    c = cost_bps / 1e4
    return exit_ * (1 - c) / (entry * (1 + c)) - 1.0
