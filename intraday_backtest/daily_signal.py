"""
The bot's daily trend signal, copied into this folder so the backtester has no dependency on the bot's
database-backed config. Logic is identical to the bot's strategy.py:

    BUY  = SMA20 > SMA50 and ADX >= 25      SELL = SMA20 < SMA50 and ADX >= 25      otherwise HOLD

Like the bot's live generate_signal(), the signal is HOLD while any indicator is still warming up (NaN).
"""
import pandas as pd


def add_indicators(daily: pd.DataFrame, short_window: int = 20, long_window: int = 50,
                   adx_period: int = 14, adx_threshold: float = 25.0) -> pd.DataFrame:
    df = daily.copy()
    df["sma_short"] = df["close"].rolling(window=short_window).mean()
    df["sma_long"] = df["close"].rolling(window=long_window).mean()

    high, low, close = df["high"], df["low"], df["close"]
    prev_close = close.shift(1)
    tr = pd.concat([high - low, (high - prev_close).abs(), (low - prev_close).abs()], axis=1).max(axis=1)
    up_move, down_move = high.diff(), -low.diff()
    plus_dm = pd.Series(0.0, index=df.index)
    minus_dm = pd.Series(0.0, index=df.index)
    plus_dm[(up_move > down_move) & (up_move > 0)] = up_move[(up_move > down_move) & (up_move > 0)]
    minus_dm[(down_move > up_move) & (down_move > 0)] = down_move[(down_move > up_move) & (down_move > 0)]
    atr = tr.ewm(alpha=1 / adx_period, adjust=False).mean()
    df["atr"] = atr
    plus_di = 100 * plus_dm.ewm(alpha=1 / adx_period, adjust=False).mean() / atr
    minus_di = 100 * minus_dm.ewm(alpha=1 / adx_period, adjust=False).mean() / atr
    dx = 100 * (plus_di - minus_di).abs() / (plus_di + minus_di)
    df["adx"] = dx.ewm(alpha=1 / adx_period, adjust=False).mean()

    ready = df["sma_short"].notna() & df["sma_long"].notna() & df["adx"].notna()
    above = df["sma_short"] > df["sma_long"]
    trending = df["adx"] >= adx_threshold
    sig = pd.Series("HOLD", index=df.index)
    sig[ready & above & trending] = "BUY"
    sig[ready & ~above & trending] = "SELL"
    df["signal"] = sig
    return df
