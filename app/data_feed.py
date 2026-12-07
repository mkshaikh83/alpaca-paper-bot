"""
Wraps Alpaca's historical + latest bar data so the rest of the bot doesn't
need to know about the API details.
"""
from datetime import datetime, timedelta
import pandas as pd
from alpaca.data.historical import StockHistoricalDataClient
from alpaca.data.requests import StockBarsRequest, StockLatestBarRequest
from alpaca.data.timeframe import TimeFrame

import config


class DataFeed:
    def __init__(self):
        config.require_api_credentials()
        self.client = StockHistoricalDataClient(
            config.ALPACA_API_KEY, config.ALPACA_SECRET_KEY
        )

    def get_historical_bars(self, symbol: str, days: int = 180) -> pd.DataFrame:
        """Return a DataFrame of daily bars for the last `days` days."""
        request = StockBarsRequest(
            symbol_or_symbols=symbol,
            timeframe=TimeFrame.Day,
            start=datetime.now() - timedelta(days=days),
        )
        bars = self.client.get_stock_bars(request)
        df = bars.df
        if df.empty:
            raise ValueError(f"No historical data returned for {symbol}")
        # df is multi-indexed by (symbol, timestamp) when multiple symbols
        # are requested; normalize to a flat index for a single symbol.
        if isinstance(df.index, pd.MultiIndex):
            df = df.xs(symbol, level=0)
        return df

    def get_latest_bar(self, symbol: str):
        """Return the most recent bar for a symbol (used in the live loop)."""
        request = StockLatestBarRequest(symbol_or_symbols=symbol)
        latest = self.client.get_stock_latest_bar(request)
        return latest[symbol]

