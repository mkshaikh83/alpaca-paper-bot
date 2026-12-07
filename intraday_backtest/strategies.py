"""
Five long-only strategies on 5-minute bars. Every one trades at the OPEN of a bar using only information
from bars that have already closed (no look-ahead), and daily signals come from the last COMPLETED
daily bar before the session.

  trend_baseline  today's bot with the market-hours gate: daily SMA/ADX state decides, entry/exit at the first
                  bar after the opening-settle window, held overnight. Exits follow the bot's exit_policy.py:
                  protective stop = highest of ATR stop / max-loss floor / trailing floor, checked on every bar;
                  a SELL signal only closes the position at or above min_exit_profit_pct (loss guard).
  trend_timed     same direction and exits; entry waits for a pullback to session VWAP (fallback at a cutoff).
  orb             opening-range breakout, stop at range midpoint, target 1R, flat at the close, 1 trade/day.
  vwap_pullback   in daily-BUY names: dip below VWAP, then reclaim -> long; stop under the dip, target 1.5R.

Fill rules (deliberately pessimistic): a stop that is gapped through fills at the bar's OPEN; if a bar
touches both stop and target the STOP is assumed to hit first; entries/exits happen at the next bar's open.
Costs are not applied here (they are applied afterwards from the raw prices, see metrics.py).
After a stop-out a trend strategy does not re-enter until the next session.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

from exit_policy import ExitSettings, signal_exit_allowed, stop_levels

OPEN_MIN = 9 * 60 + 30


@dataclass
class Params:
    settle_min: int = 15            # minutes after the open before entries / strategy exits (stops never wait)
    atr_mult: float = 2.5           # trend strategies: stop = entry - atr_mult * daily ATR
    protect_signal_exit_at_loss: bool = True   # trend strategies, as the bot's exit_policy.ExitSettings defaults
    min_exit_profit_pct: float = 0.0
    max_loss_pct: float = 10.0
    trailing_atr_mult: float = 0.0
    or_bars: int = 6                # ORB: opening range = first N five-minute bars (6 = 09:30-10:00)
    last_entry_min: int = 15 * 60   # no new intraday entries after 15:00 ET
    target_r: float = 1.0           # ORB target in multiples of risk
    vwap_target_r: float = 1.5
    min_risk_bps: float = 10.0      # skip intraday trades whose stop is closer than this (costs would dominate)
    max_risk_pct: float = 3.0       # ... or farther than this
    timed_cutoff_min: int = 11 * 60 + 30
    dip_atr_k: float = 0.25         # vwap_pullback: dip must reach VWAP - k * ATR(5min)
    atr5_len: int = 14


def prior_daily(daily_ind: pd.DataFrame, d):
    """(signal, atr) from the last daily bar strictly BEFORE date d, or None."""
    pos = daily_ind.index.searchsorted(pd.Timestamp(d), side="left") - 1
    if pos < 0:
        return None
    row = daily_ind.iloc[pos]
    return str(row["signal"]), float(row["atr"])


def _arr(day: pd.DataFrame) -> dict:
    return {"ts": list(day.index), "o": day["open"].to_numpy(float), "h": day["high"].to_numpy(float),
            "l": day["low"].to_numpy(float), "c": day["close"].to_numpy(float),
            "v": day["volume"].to_numpy(float), "m": day["minute"].to_numpy(int)}


def _check_exit(o, h, l, stop, target=None):
    if o <= stop:
        return o, "stop-gap"
    if l <= stop:
        return stop, "stop"
    if target is not None:
        if o >= target:
            return o, "target-gap"
        if h >= target:
            return target, "target"
    return None


def _trade(symbol, strat, pos, ts, px, why):
    return {"symbol": symbol, "strategy": strat, "entry_time": pos["t_in"], "exit_time": ts,
            "entry_px": pos["px_in"], "exit_px": float(px), "entry_reason": pos["why_in"], "exit_reason": why}


def exit_settings(p: Params) -> ExitSettings:
    return ExitSettings(stop_mult=p.atr_mult, protect_signal_exit_at_loss=p.protect_signal_exit_at_loss,
                        min_exit_profit_pct=p.min_exit_profit_pct, max_loss_pct=p.max_loss_pct,
                        trailing_atr_mult=p.trailing_atr_mult)


def _trend_stop(pos, o, l, s: ExitSettings):
    """Protective stop from exit_policy; the high-water mark only includes bars that have already closed."""
    lv = stop_levels(pos["px_in"], pos["atr"], pos["hw"], s)
    why = "stop" if lv.binding == "atr" else f"stop-{lv.binding}"
    if o <= lv.effective:
        return o, why + "-gap"
    if l <= lv.effective:
        return lv.effective, why
    return None


def run_trend(symbol, sessions, daily_ind, p: Params, timed: bool = False) -> list:
    name = "trend_timed" if timed else "trend_baseline"
    s = exit_settings(p)
    out, pos = [], None
    first_ok = OPEN_MIN + p.settle_min
    last_ts = last_c = None
    for d, day in sessions:
        prior = prior_daily(daily_ind, d)
        if prior is None:
            continue
        sig, atr_d = prior
        a = _arr(day)
        stopped = False
        cum_pv = cum_v = 0.0
        prev_c = prev_vwap = None
        for i in range(len(a["o"])):
            o, h, l, c, v, m, ts = a["o"][i], a["h"][i], a["l"][i], a["c"][i], a["v"][i], a["m"][i], a["ts"][i]
            if pos is not None:
                ex = _trend_stop(pos, o, l, s)
                if ex:
                    out.append(_trade(symbol, name, pos, ts, *ex)); pos = None; stopped = True
            if pos is not None and sig == "SELL" and m >= first_ok and signal_exit_allowed(o, pos["px_in"], s)[0]:
                out.append(_trade(symbol, name, pos, ts, o, "strategy")); pos = None
            if pos is None and not stopped and sig == "BUY" and m >= first_ok and atr_d == atr_d:
                why = None
                if not timed:
                    why = "signal"
                elif prev_vwap is not None and prev_c <= prev_vwap:
                    why = "pullback"
                elif m >= p.timed_cutoff_min:
                    why = "fallback"
                if why:
                    pos = {"t_in": ts, "px_in": o, "atr": atr_d, "hw": o, "why_in": why}
                    ex = _trend_stop(pos, o, l, s)
                    if ex:
                        out.append(_trade(symbol, name, pos, ts, *ex)); pos = None; stopped = True
            if pos is not None:
                pos["hw"] = max(pos["hw"], h)       # live bot trails intraday highs; this bar counts from the next one
            cum_pv += (h + l + c) / 3 * v
            cum_v += v
            prev_vwap = cum_pv / cum_v if cum_v > 0 else None
            prev_c = c
            last_ts, last_c = ts, c
    if pos is not None:
        out.append(_trade(symbol, name, pos, last_ts, last_c, "end-of-data"))
    return out


def _risk_ok(entry, stop, p: Params) -> bool:
    r = entry - stop
    return r > 0 and (r / entry * 1e4) >= p.min_risk_bps and (r / entry * 100) <= p.max_risk_pct


def run_orb(symbol, sessions, daily_ind, p: Params, daily_filter: bool = False) -> list:
    name = "orb_daily" if daily_filter else "orb"
    out = []
    for d, day in sessions:
        if daily_filter:
            prior = prior_daily(daily_ind, d)
            if prior is None or prior[0] != "BUY":
                continue
        a = _arr(day)
        n = len(a["o"])
        if n < p.or_bars + 3:
            continue
        or_high = a["h"][:p.or_bars].max()
        or_mid = (or_high + a["l"][:p.or_bars].min()) / 2
        pos, traded = None, False
        for i in range(p.or_bars + 1, n):
            o, h, l, c, m, ts = a["o"][i], a["h"][i], a["l"][i], a["c"][i], a["m"][i], a["ts"][i]
            if pos is None and not traded and m <= p.last_entry_min and a["c"][i - 1] > or_high:
                traded = True
                if o > or_mid and _risk_ok(o, or_mid, p):
                    pos = {"t_in": ts, "px_in": o, "stop": or_mid, "target": o + p.target_r * (o - or_mid), "why_in": "breakout"}
            if pos is not None:
                ex = _check_exit(o, h, l, pos["stop"], pos["target"])
                if ex:
                    out.append(_trade(symbol, name, pos, ts, *ex)); pos = None
                elif i == n - 1:
                    out.append(_trade(symbol, name, pos, ts, c, "eod")); pos = None
    return out


def run_vwap_pullback(symbol, sessions, daily_ind, p: Params) -> list:
    name = "vwap_pullback"
    out = []
    for d, day in sessions:
        prior = prior_daily(daily_ind, d)
        if prior is None or prior[0] != "BUY":
            continue
        a = _arr(day)
        n = len(a["o"])
        cum_pv = cum_v = 0.0
        prev_c = prev_vwap = None
        trs, dip_low, pos, traded = [], None, None, False
        for i in range(n):
            o, h, l, c, v, m, ts = a["o"][i], a["h"][i], a["l"][i], a["c"][i], a["v"][i], a["m"][i], a["ts"][i]
            atr5 = float(np.mean(trs[-p.atr5_len:])) if len(trs) >= 5 else None
            if (pos is None and not traded and dip_low is not None and prev_vwap is not None and prev_c > prev_vwap
                    and 600 <= m <= p.last_entry_min):
                traded = True
                stop = dip_low - 0.1 * (atr5 or 0.0)
                if o > stop and _risk_ok(o, stop, p):
                    pos = {"t_in": ts, "px_in": o, "stop": stop, "target": o + p.vwap_target_r * (o - stop), "why_in": "vwap-reclaim"}
                dip_low = None
            if pos is not None:
                ex = _check_exit(o, h, l, pos["stop"], pos["target"])
                if ex:
                    out.append(_trade(symbol, name, pos, ts, *ex)); pos = None
                elif i == n - 1:
                    out.append(_trade(symbol, name, pos, ts, c, "eod")); pos = None
            prev_close_for_tr = a["c"][i - 1] if i > 0 else o
            trs.append(max(h - l, abs(h - prev_close_for_tr), abs(l - prev_close_for_tr)))
            cum_pv += (h + l + c) / 3 * v
            cum_v += v
            vwap = cum_pv / cum_v if cum_v > 0 else None
            if vwap is not None and not traded:
                if dip_low is not None:
                    dip_low = min(dip_low, l)
                elif atr5 is not None and c < vwap - p.dip_atr_k * atr5:
                    dip_low = l
            prev_vwap, prev_c = vwap, c
    return out


STRATEGIES = ("trend_baseline", "trend_timed", "orb", "orb_daily", "vwap_pullback")


def run_strategy(name, symbol, sessions, daily_ind, p: Params) -> list:
    if name == "trend_baseline":
        return run_trend(symbol, sessions, daily_ind, p, timed=False)
    if name == "trend_timed":
        return run_trend(symbol, sessions, daily_ind, p, timed=True)
    if name == "orb":
        return run_orb(symbol, sessions, daily_ind, p, daily_filter=False)
    if name == "orb_daily":
        return run_orb(symbol, sessions, daily_ind, p, daily_filter=True)
    if name == "vwap_pullback":
        return run_vwap_pullback(symbol, sessions, daily_ind, p)
    raise ValueError(f"unknown strategy {name!r}; choose from {STRATEGIES}")
