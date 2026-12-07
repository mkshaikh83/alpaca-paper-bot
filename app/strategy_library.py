"""
Switchable entry/exit strategies for the daily-bar bot.

Every strategy answers the same two questions from the last COMPLETED daily bar:
    entry  - should a flat symbol be bought?
    exit   - should a held long be sold (a "strategy exit")?

What does NOT change between strategies (it lives elsewhere and applies to all of them):
    * protective stops: ATR stop / max-loss floor / trailing stop        (exit_policy.py)
    * the loss guard on strategy exits                                   (exit_policy.py)
    * market-hours gate, position sizing, pools, short selling           (market_hours.py, main.py)
      Short selling keeps its own SMA/ADX bearish rule whatever strategy is chosen.

A position is exited by the strategy that OPENED it (stored in position_entries.strategy). Switching
strategy changes how new positions are entered; it never makes an open position follow a different
exit rule halfway through (e.g. switching to RSI(2) would otherwise sell a trend position the first day
the price is above its 5-day average).

Pure module: pandas only, no broker, no database, no config import, so the backtest study uses the same code.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
import pandas as pd

DEFAULT_STRATEGY = "sma_adx"

# Parameters every strategy can read. The database settings of the same name override these defaults.
DEFAULT_PARAMS = {
    "short_window": 20, "long_window": 50, "adx_period": 14, "adx_threshold": 25.0,
    "donchian_entry_days": 20, "donchian_exit_days": 10,
    "rsi_period": 2, "rsi_entry_below": 10.0, "rsi_trend_sma": 200, "rsi_exit_sma": 5,
    "macd_fast": 12, "macd_slow": 26, "macd_signal": 9,
}


@dataclass(frozen=True)
class StrategyInfo:
    key: str
    name: str
    style: str
    entry_rule: str
    exit_rule: str
    best_in: str
    weak_in: str
    params: tuple = field(default_factory=tuple)


STRATEGIES = {
    "sma_adx": StrategyInfo(
        "sma_adx", "SMA crossover + ADX (current)", "Trend following",
        "Short SMA above long SMA while ADX >= threshold",
        "Short SMA below long SMA while ADX >= threshold",
        "Long, steady trends; stepping aside in sustained declines",
        "Choppy, sideways markets (whipsaws); late into fast moves",
        ("short_window", "long_window", "adx_period", "adx_threshold")),
    "donchian": StrategyInfo(
        "donchian", "Donchian channel breakout (Turtle-style)", "Trend following / breakout",
        "Close above the highest high of the previous N days (default 20)",
        "Close below the lowest low of the previous M days (default 10)",
        "Breakouts into strong new trends; reacts faster than SMA crossovers",
        "Range-bound markets with false breakouts",
        ("donchian_entry_days", "donchian_exit_days")),
    "rsi2": StrategyInfo(
        "rsi2", "RSI(2) pullback (Connors-style)", "Mean reversion",
        "RSI(2) below 10 while the close is above the 200-day SMA (a dip in an uptrend)",
        "Close above the 5-day SMA (the bounce)",
        "Liquid stocks and ETFs in long-term uptrends; many short trades of a few days",
        "Strong downtrends (filtered out by the 200-day SMA) and crashes; needs 200+ days of history",
        ("rsi_period", "rsi_entry_below", "rsi_trend_sma", "rsi_exit_sma")),
    "macd": StrategyInfo(
        "macd", "MACD momentum", "Momentum / trend",
        "MACD line above its signal line and above zero",
        "MACD line below its signal line",
        "Accelerating trends; earlier exits than SMA crossovers",
        "Sideways markets (frequent crosses)",
        ("macd_fast", "macd_slow", "macd_signal")),
}


@dataclass(frozen=True)
class Decision:
    signal: str          # BUY, SELL or HOLD
    strategy: str
    ready: bool
    reason: str


def is_known(key) -> bool:
    return key in STRATEGIES


def resolve(key) -> str:
    """A valid strategy key: unknown or empty values fall back to the default."""
    return key if key in STRATEGIES else DEFAULT_STRATEGY


def params_from(source: dict | None = None, get_setting=None) -> dict:
    """Defaults, then database settings (if get_setting is given), then explicit values in `source` (per-symbol)."""
    p = dict(DEFAULT_PARAMS)
    if get_setting is not None:
        for k, v in DEFAULT_PARAMS.items():
            p[k] = get_setting(k, v, type(v))
    for k, v in (source or {}).items():
        if k in DEFAULT_PARAMS and v is not None:
            p[k] = type(DEFAULT_PARAMS[k])(v)
    return p


def min_bars(key: str, p: dict) -> int:
    key = resolve(key)
    if key == "sma_adx":
        return int(max(p["long_window"], 3 * p["adx_period"])) + 1
    if key == "donchian":
        return int(max(p["donchian_entry_days"], p["donchian_exit_days"])) + 1
    if key == "rsi2":
        return int(max(p["rsi_trend_sma"], p["rsi_exit_sma"], 10 * p["rsi_period"])) + 1
    if key == "macd":
        return int(p["macd_slow"] + 3 * p["macd_signal"]) + 1
    raise ValueError(key)


def history_days(keys, p: dict) -> int:
    """Calendar days of daily bars to request so every strategy in `keys` (and the base indicators) is warmed up."""
    need = max([min_bars(k, p) for k in keys] + [min_bars("sma_adx", p)])
    return max(90, int(need * 1.6) + 15)          # ~252 trading days a year, plus holidays and a margin


# ---------------------------------------------------------------- indicators

def _wilder(s: pd.Series, n: int) -> pd.Series:
    return s.ewm(alpha=1 / n, adjust=False).mean()


def add_base_indicators(df: pd.DataFrame, p: dict) -> pd.DataFrame:
    """sma_short, sma_long, atr and adx: logged every cycle, used by the ATR stop and by short selling.
    Identical arithmetic to strategy.add_moving_averages/add_adx (checked in tests)."""
    df = df.copy()
    df["sma_short"] = df["close"].rolling(int(p["short_window"])).mean()
    df["sma_long"] = df["close"].rolling(int(p["long_window"])).mean()
    n = int(p["adx_period"])
    high, low, close = df["high"], df["low"], df["close"]
    prev_close = close.shift(1)
    tr = pd.concat([high - low, (high - prev_close).abs(), (low - prev_close).abs()], axis=1).max(axis=1)
    up, down = high.diff(), -low.diff()
    plus_dm = pd.Series(np.where((up > down) & (up > 0), up, 0.0), index=df.index)
    minus_dm = pd.Series(np.where((down > up) & (down > 0), down, 0.0), index=df.index)
    atr = _wilder(tr, n)
    plus_di = 100 * _wilder(plus_dm, n) / atr
    minus_di = 100 * _wilder(minus_dm, n) / atr
    dx = 100 * (plus_di - minus_di).abs() / (plus_di + minus_di)
    df["atr"] = atr
    df["adx"] = _wilder(dx, n)
    return df


def rsi(close: pd.Series, n: int) -> pd.Series:
    delta = close.diff()
    gain = _wilder(delta.clip(lower=0), n)
    loss = _wilder((-delta).clip(lower=0), n)
    rs = gain / loss
    out = 100 - 100 / (1 + rs)
    out = out.where(loss != 0, 100.0)                      # no losses at all -> maximally overbought
    out.iloc[:n] = np.nan                                  # not enough bars yet
    return out


def conditions(df: pd.DataFrame, key: str, p: dict) -> tuple[pd.Series, pd.Series, pd.Series]:
    """Vectorised (entry, exit, ready) boolean series for strategy `key`. `df` must have base indicators."""
    key = resolve(key)
    c = df["close"]
    idx = df.index
    enough = pd.Series(np.arange(len(df)) + 1 >= min_bars(key, p), index=idx)
    if key == "sma_adx":
        ready = enough & df[["sma_short", "sma_long", "adx"]].notna().all(axis=1)
        trending = df["adx"] >= float(p["adx_threshold"])
        above = df["sma_short"] > df["sma_long"]
        return ready & trending & above, ready & trending & ~above, ready
    if key == "donchian":
        upper = df["high"].rolling(int(p["donchian_entry_days"])).max().shift(1)
        lower = df["low"].rolling(int(p["donchian_exit_days"])).min().shift(1)
        ready = enough & upper.notna() & lower.notna()
        return ready & (c > upper), ready & (c < lower), ready
    if key == "rsi2":
        r = rsi(c, int(p["rsi_period"]))
        trend = c.rolling(int(p["rsi_trend_sma"])).mean()
        exit_ma = c.rolling(int(p["rsi_exit_sma"])).mean()
        ready = enough & r.notna() & trend.notna() & exit_ma.notna()
        return ready & (r < float(p["rsi_entry_below"])) & (c > trend), ready & (c > exit_ma), ready
    if key == "macd":
        fast = c.ewm(span=int(p["macd_fast"]), adjust=False).mean()
        slow = c.ewm(span=int(p["macd_slow"]), adjust=False).mean()
        line = fast - slow
        sig = line.ewm(span=int(p["macd_signal"]), adjust=False).mean()
        ready = enough
        return ready & (line > sig) & (line > 0), ready & (line < sig), ready
    raise ValueError(key)


def describe_last(df: pd.DataFrame, key: str, p: dict) -> str:
    """Short indicator read-out for the log line."""
    key = resolve(key)
    c = df["close"]
    last = df.iloc[-1]
    try:
        if key == "sma_adx":
            return f"SMA{p['short_window']} {last['sma_short']:.2f} / SMA{p['long_window']} {last['sma_long']:.2f}, ADX {last['adx']:.1f}"
        if key == "donchian":
            up = df["high"].rolling(int(p["donchian_entry_days"])).max().shift(1).iloc[-1]
            lo = df["low"].rolling(int(p["donchian_exit_days"])).min().shift(1).iloc[-1]
            return f"close {last['close']:.2f}, {p['donchian_entry_days']}d high {up:.2f}, {p['donchian_exit_days']}d low {lo:.2f}"
        if key == "rsi2":
            r = rsi(c, int(p["rsi_period"])).iloc[-1]
            t = c.rolling(int(p["rsi_trend_sma"])).mean().iloc[-1]
            e = c.rolling(int(p["rsi_exit_sma"])).mean().iloc[-1]
            return f"RSI({p['rsi_period']}) {r:.1f}, close {last['close']:.2f}, SMA{p['rsi_trend_sma']} {t:.2f}, SMA{p['rsi_exit_sma']} {e:.2f}"
        if key == "macd":
            fast = c.ewm(span=int(p["macd_fast"]), adjust=False).mean()
            slow = c.ewm(span=int(p["macd_slow"]), adjust=False).mean()
            line = fast - slow
            sig = line.ewm(span=int(p["macd_signal"]), adjust=False).mean()
            return f"MACD {line.iloc[-1]:.3f}, signal {sig.iloc[-1]:.3f}"
    except (KeyError, TypeError, ValueError):
        pass
    return ""


def decide(df: pd.DataFrame, key: str, p: dict, holding: bool) -> Decision:
    """BUY/SELL/HOLD for the last bar of `df` (base indicators included) given whether a long is held.

    holding -> SELL when the exit rule is true, else HOLD.
    flat    -> BUY when the entry rule is true, else HOLD. For sma_adx only, a flat symbol in a confirmed
               downtrend still reports SELL, as the bot always has (dashboards and logs show it; nothing is sold).
    """
    key = resolve(key)
    if df.empty:
        return Decision("HOLD", key, False, "no bars")
    entry, exit_, ready = conditions(df, key, p)
    info = describe_last(df, key, p)
    if not bool(ready.iloc[-1]):
        return Decision("HOLD", key, False, f"not enough history yet ({len(df)} of {min_bars(key, p)} bars)")
    if holding:
        return Decision("SELL" if bool(exit_.iloc[-1]) else "HOLD", key, True, info)
    if bool(entry.iloc[-1]):
        return Decision("BUY", key, True, info)
    if key == "sma_adx" and bool(exit_.iloc[-1]):
        return Decision("SELL", key, True, info)
    return Decision("HOLD", key, True, info)


def fresh_signal_since(df: pd.DataFrame, key: str, p: dict, since_date) -> bool:
    """True if the strategy's entry rule has been OFF on at least one completed daily bar dated on or after
    `since_date` (a date). Used after a stop-out: the bot only buys the symbol again once the BUY signal has
    switched off and back on, instead of re-entering the next morning because a trend signal is still 'on'."""
    if df.empty:
        return False
    entry, _, _ = conditions(df, key, p)
    dates = pd.Series([pd.Timestamp(t).date() for t in df.index], index=df.index)
    after = dates >= since_date
    return bool((~entry[after]).any())


def exit_note(key: str) -> str:
    """Trade note for a strategy exit: plain 'strategy' for the original strategy (unchanged history), else tagged."""
    key = resolve(key)
    return "strategy" if key == "sma_adx" else f"strategy:{key}"


def catalogue() -> list:
    return [{"key": s.key, "name": s.name, "style": s.style, "entry_rule": s.entry_rule, "exit_rule": s.exit_rule,
             "best_in": s.best_in, "weak_in": s.weak_in, "params": list(s.params)} for s in STRATEGIES.values()]
