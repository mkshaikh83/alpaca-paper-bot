"""
Download and cache 5-minute and daily bars from Alpaca (split-adjusted) into ./data.

    set ALPACA_API_KEY / ALPACA_SECRET_KEY (paper keys are fine) in the environment or a .env file here, then:
    py fetch_data.py --symbols ACN,AAPL,SPY,NVDA,SMCI --days 365

Free accounts get the IEX feed (a fraction of market volume: prices are fine, volume and VWAP are approximate).
Use --feed sip only if your Alpaca plan includes it.
"""
from __future__ import annotations

import argparse
import os
import sys
from datetime import datetime, timedelta, timezone

import pandas as pd


def load_keys():
    key, secret = os.getenv("ALPACA_API_KEY"), os.getenv("ALPACA_SECRET_KEY")
    if (not key or not secret) and os.path.exists(".env"):
        for line in open(".env", encoding="utf-8"):
            if "=" in line and not line.lstrip().startswith("#"):
                k, v = line.strip().split("=", 1)
                os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))
        key, secret = os.getenv("ALPACA_API_KEY"), os.getenv("ALPACA_SECRET_KEY")
    if not key or not secret:
        sys.exit("Set ALPACA_API_KEY and ALPACA_SECRET_KEY (environment or .env file).")
    return key, secret


def normalize(df: pd.DataFrame, symbol: str) -> pd.DataFrame:
    """alpaca-py returns a (symbol, timestamp) MultiIndex; return one symbol with a timestamp column."""
    if isinstance(df.index, pd.MultiIndex):
        df = df.xs(symbol, level="symbol")
    df = df.reset_index().rename(columns={"index": "timestamp"})
    keep = [c for c in ("timestamp", "open", "high", "low", "close", "volume") if c in df.columns]
    return df[keep].sort_values("timestamp").drop_duplicates("timestamp")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--symbols", required=True)
    ap.add_argument("--days", type=int, default=365, help="days of 5-minute history (daily history adds 400 more for indicator warm-up)")
    ap.add_argument("--feed", default="iex", choices=["iex", "sip"])
    ap.add_argument("--data-dir", default="data")
    a = ap.parse_args(argv)

    from alpaca.data.enums import Adjustment, DataFeed
    from alpaca.data.historical import StockHistoricalDataClient
    from alpaca.data.requests import StockBarsRequest
    from alpaca.data.timeframe import TimeFrame, TimeFrameUnit

    key, secret = load_keys()
    client = StockHistoricalDataClient(key, secret)
    feed = DataFeed.IEX if a.feed == "iex" else DataFeed.SIP
    end = datetime.now(timezone.utc) - timedelta(minutes=20)       # stay clear of the delayed-data boundary
    os.makedirs(a.data_dir, exist_ok=True)
    for sym in [s.strip().upper() for s in a.symbols.split(",") if s.strip()]:
        for label, tf, start in (("5min", TimeFrame(5, TimeFrameUnit.Minute), end - timedelta(days=a.days)),
                                 ("1day", TimeFrame.Day, end - timedelta(days=a.days + 400))):
            req = StockBarsRequest(symbol_or_symbols=sym, timeframe=tf, start=start, end=end, feed=feed,
                                   adjustment=Adjustment.SPLIT)
            df = normalize(client.get_stock_bars(req).df, sym)
            path = os.path.join(a.data_dir, f"{sym}_{label}.csv")
            df.to_csv(path, index=False)
            print(f"{sym} {label}: {len(df):,} bars -> {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
