"""
Trend-following strategy: moving-average crossover, gated by ADX trend
strength so signals only fire when there's an actual trend to ride (helps
avoid whipsaws in choppy/sideways markets).

Signal logic is STATE-based, not event-based, and ADX gates BOTH entry
and exit:
- BUY  whenever SMA20 is above SMA50 AND ADX >= threshold (checked every
  bar, not just the bar the crossover happened on)
- SELL whenever SMA20 is below SMA50 AND ADX >= threshold
- HOLD otherwise — including while SMA has crossed below but ADX hasn't
  confirmed yet; the ATR stop-loss (see risk.py) is what protects you
  during that gap, not this signal

Why state-based: an earlier version only fired BUY/SELL on the exact bar
a crossover occurred, gated by ADX on that same bar. If ADX was still
climbing toward the threshold when the crossover happened (a common
pattern — price often moves before ADX confirms it's a real trend), the
strategy would correctly hold off, but then never re-evaluate once ADX
caught up days later, because the "crossing" moment had already passed.
Checking state every bar instead of only the crossing bar fixes that on
both entry and exit.

Why ADX gates the exit too: an intermediate version of this fix removed
the ADX gate from the exit only, reasoning that the ATR stop-loss already
covers downside risk. Backtesting showed this let the strategy bail on
minor pullbacks within an otherwise-healthy uptrend and re-buy shortly
after, generating more whipsaw losses than it prevented (confirmed on
both ACN and AAPL — trade count roughly doubled and performance vs.
buy-and-hold got worse on both). Gating the exit on ADX again, same as
the original design, fixed that while keeping the entry-side bug fix.

This is a scaffold to prove the pipeline works and is a step up from a
bare crossover — it is not a strategy proven to be profitable. Keep
iterating and validating on out-of-sample data before trusting it with
real money.
"""
import pandas as pd
import config


def add_moving_averages(df: pd.DataFrame,
                         short_window: int = config.SHORT_WINDOW,
                         long_window: int = config.LONG_WINDOW) -> pd.DataFrame:
    df = df.copy()
    df["sma_short"] = df["close"].rolling(window=short_window).mean()
    df["sma_long"] = df["close"].rolling(window=long_window).mean()
    return df


def add_adx(df: pd.DataFrame, period: int = config.ADX_PERIOD) -> pd.DataFrame:
    """
    Adds an 'adx' column measuring trend strength (0-100, Wilder's method).
    Above ~25 is generally considered "trending"; below ~20 is choppy/flat.
    Requires 'high', 'low', 'close' columns.
    """
    df = df.copy()
    high, low, close = df["high"], df["low"], df["close"]

    prev_close = close.shift(1)
    tr = pd.concat([
        high - low,
        (high - prev_close).abs(),
        (low - prev_close).abs(),
    ], axis=1).max(axis=1)

    up_move = high.diff()
    down_move = -low.diff()
    plus_dm = pd.Series(0.0, index=df.index)
    minus_dm = pd.Series(0.0, index=df.index)
    plus_dm[(up_move > down_move) & (up_move > 0)] = up_move[(up_move > down_move) & (up_move > 0)]
    minus_dm[(down_move > up_move) & (down_move > 0)] = down_move[(down_move > up_move) & (down_move > 0)]

    # Wilder's smoothing (equivalent to an EMA with alpha = 1/period)
    atr = tr.ewm(alpha=1 / period, adjust=False).mean()
    df["atr"] = atr  # exposed for volatility-based stop-loss sizing (see risk.py)
    plus_di = 100 * plus_dm.ewm(alpha=1 / period, adjust=False).mean() / atr
    minus_di = 100 * minus_dm.ewm(alpha=1 / period, adjust=False).mean() / atr

    dx = 100 * (plus_di - minus_di).abs() / (plus_di + minus_di)
    df["adx"] = dx.ewm(alpha=1 / period, adjust=False).mean()
    return df


def generate_signal(df: pd.DataFrame, adx_threshold: float = config.ADX_THRESHOLD) -> str:
    """
    Given a DataFrame with sma_short/sma_long/adx columns (most recent row
    last), return 'BUY', 'SELL', or 'HOLD' based on the CURRENT state —
    not just whether a crossover happened on this exact bar. See module
    docstring for why this matters.
    """
    if len(df) < 1:
        return "HOLD"

    curr = df.iloc[-1]

    if pd.isna(curr["sma_short"]) or pd.isna(curr["sma_long"]) or pd.isna(curr["adx"]):
        return "HOLD"

    above = curr["sma_short"] > curr["sma_long"]
    trending = curr["adx"] >= adx_threshold

    # ADX gates BOTH entry and exit — not just entry. An early version of
    # this fix removed the gate on exit (reasoning that the ATR stop-loss
    # covers downside risk anyway), but backtesting showed that let the
    # strategy exit on minor pullbacks within a still-healthy uptrend and
    # re-buy shortly after, racking up whipsaw losses on both ACN and
    # AAPL. Requiring ADX confirmation on the way out too — same as the
    # original design — cut that down significantly.
    if above and trending:
        return "BUY"
    if not above and trending:
        return "SELL"
    return "HOLD"


def generate_signals_series(df: pd.DataFrame,
                             adx_threshold: float = config.ADX_THRESHOLD) -> pd.Series:
    """Vectorized version used by the backtester — returns a signal per row."""
    df = df.copy()
    above = df["sma_short"] > df["sma_long"]
    trending = df["adx"] >= adx_threshold

    signals = pd.Series("HOLD", index=df.index)
    signals[above & trending] = "BUY"
    signals[(~above) & trending] = "SELL"
    return signals

