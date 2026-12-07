"""Reading cached bars and shaping them into regular-hours sessions (New York time)."""
from __future__ import annotations

import os
from zoneinfo import ZoneInfo

import pandas as pd

NY = ZoneInfo("America/New_York")
OPEN_MIN, CLOSE_MIN = 9 * 60 + 30, 16 * 60          # 09:30 - 16:00 ET, minutes since midnight


def read_csv_bars(path: str) -> pd.DataFrame:
    df = pd.read_csv(path)
    df["timestamp"] = pd.to_datetime(df["timestamp"], utc=True)
    df = df.set_index("timestamp").sort_index()
    return df[~df.index.duplicated(keep="first")]


def session_frame(df5: pd.DataFrame) -> pd.DataFrame:
    """UTC 5-minute bars -> New York time, regular session only, with `date` and `minute` columns."""
    df = df5.copy()
    idx = df.index.tz_convert(NY)
    minute = idx.hour * 60 + idx.minute
    keep = (minute >= OPEN_MIN) & (minute < CLOSE_MIN)
    df = df[keep]
    df.index = idx[keep]
    df["minute"] = minute[keep]
    df["date"] = [t.date() for t in df.index]
    return df


def split_sessions(df: pd.DataFrame) -> list:
    """-> [(date, that day's bars)] in date order."""
    return [(d, g) for d, g in df.groupby("date", sort=True)]


def daily_frame(df1d: pd.DataFrame) -> pd.DataFrame:
    """Daily bars indexed by the (naive) New York calendar date of the session."""
    df = df1d.copy()
    df.index = df.index.tz_convert(NY).normalize().tz_localize(None)
    return df[~df.index.duplicated(keep="first")].sort_index()


def load_symbol(data_dir: str, symbol: str):
    p5 = os.path.join(data_dir, f"{symbol}_5min.csv")
    p1 = os.path.join(data_dir, f"{symbol}_1day.csv")
    missing = [p for p in (p5, p1) if not os.path.exists(p)]
    if missing:
        raise FileNotFoundError(f"{symbol}: missing {', '.join(missing)} - run fetch_data.py first")
    return split_sessions(session_frame(read_csv_bars(p5))), daily_frame(read_csv_bars(p1))
