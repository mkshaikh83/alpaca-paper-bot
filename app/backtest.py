"""
Backtest an SMA-crossover strategy over one or more symbols.

Multiple symbols use one shared cash pot and are processed chronologically,
so capital cannot be reused simultaneously by different symbols.

Examples:
    python backtest.py --symbol AAPL --days 180 --capital 10000

    python backtest.py \
        --symbols AAPL NVDA AVGO \
        --days 730 \
        --capital 100

    python backtest.py \
        --symbols AAPL NVDA AVGO \
        --days 730 \
        --short 10 \
        --long 30

    python backtest.py \
        --symbols AAPL NVDA AVGO \
        --days 730 \
        --adx-threshold 20
"""

from __future__ import annotations

import argparse
from collections import defaultdict
from dataclasses import dataclass
from typing import Dict, List, Optional, Sequence, Tuple

import pandas as pd

import risk
from data_feed import DataFeed
from strategy import (
    add_adx,
    add_moving_averages,
    generate_signals_series,
)


@dataclass
class Position:
    """
    Represents an open position.
    """

    qty: float
    entry_price: float
    entry_atr: float
    entry_time: pd.Timestamp


@dataclass
class Trade:
    """
    Represents an executed trade.
    """

    symbol: str
    timestamp: pd.Timestamp
    action: str
    qty: float
    price: float
    pnl: Optional[float] = None


def normalise_symbols(symbols: Sequence[str]) -> List[str]:
    """
    Convert symbols to uppercase, remove blanks and remove duplicates.

    The first-seen symbol order d.
    """

    cleaned_symbols: List[str] = []
    seen_symbols = set()

    for value in symbols:
        symbol = value.strip().upper()

        if not symbol:
            continue

        if symbol in seen_symbols:
            continue

        cleaned_symbols.append(symbol)
        seen_symbols.add(symbol)

    return cleaned_symbols


def validate_arguments(
    symbols: Sequence[str],
    days: int,
    starting_capital: float,
    short_window: int,
    long_window: int,
    adx_threshold: float,
) -> None:
    """
    Validate command-line and backtest parameters.
    """

    if not symbols:
        raise ValueError("At least one symbol is required.")

    if days <= 0:
        raise ValueError("--days must be greater than zero.")

    if starting_capital <= 0:
        raise ValueError("--capital must be greater than zero.")

    if short_window <= 0:
        raise ValueError("--short must be greater than zero.")

    if long_window <= 0:
        raise ValueError("--long must be greater than zero.")

    if short_window >= long_window:
        raise ValueError("--short must be smaller than --long.")

    if adx_threshold < 0:
        raise ValueError("--adx-threshold cannot be negative.")


def prepare_symbol_data(
    feed: DataFeed,
    symbol: str,
    days: int,
    short_window: int,
    long_window: int,
    adx_threshold: float,
) -> pd.DataFrame:
    """
    Fetch and prepare historical data for one symbol.
    """

    df = feed.get_historical_bars(
        symbol,
        days=days,
    )

    if df is None or df.empty:
        raise ValueError(
            f"No historical data was returned for {symbol}."
        )

    df = df.copy()

    # Ensure all indexes use the same timezone-aware timestamp format.
    df.index = pd.to_datetime(
        df.index,
        utc=True,
    )

    # Remove duplicate timestamps and ensure chronological order.
    df = df[~df.index.duplicated(keep="last")]
    df = df.sort_index()

    if "close" not in df.columns:
        raise ValueError(
            f"Historical data for {symbol} does not contain "
            "a 'close' column."
        )

    df = add_moving_averages(
        df,
        short_window=short_window,
        long_window=long_window,
    )

    df = add_adx(df)

    if "atr" not in df.columns:
        raise ValueError(
            f"add_adx() did not add the required 'atr' "
            f"column for {symbol}."
        )

    df["signal"] = generate_signals_series(
        df,
        adx_threshold=adx_threshold,
    )

    df["close"] = pd.to_numeric(
        df["close"],
        errors="coerce",
    )

    df["atr"] = pd.to_numeric(
        df["atr"],
        errors="coerce",
    )

    df["signal"] = (
        df["signal"]
        .fillna("")
        .astype(str)
        .str.strip()
        .str.upper()
    )

    df = df.dropna(
        subset=["close"],
    )

    if df.empty:
        raise ValueError(
            f"No usable historical rows remained for {symbol} "
            "after preparing the data."
        )

    return df


def calculate_position_size(
    available_cash: float,
    price: float,
    multi_symbol: bool,
) -> float:
    """
    Calculate the quantity to purchase.

    The function uses the position-sizing functions already defined in
    risk.py. The resulting quantity is limited so that the trade cannot
    spend more than the currently available cash.
    """

    if available_cash <= 0:
        return 0.0

    if price <= 0:
        return 0.0

    if (
        multi_symbol
        and hasattr(
            risk,
            "position_size_with_available_cash",
        )
    ):
        raw_qty = risk.position_size_with_available_cash(
            available_cash,
            price,
        )
    else:
        raw_qty = risk.position_size(
            available_cash,
            price,
        )

    try:
        qty = float(raw_qty)
    except (TypeError, ValueError) as exc:
        raise ValueError(
            "The risk position-sizing function returned an "
            f"invalid quantity: {raw_qty!r}"
        ) from exc

    if qty <= 0:
        return 0.0

    maximum_affordable_qty = available_cash / price

    qty = min(
        qty,
        maximum_affordable_qty,
    )

    return max(
        qty,
        0.0,
    )


def calculate_portfolio_equity(
    cash: float,
    positions: Dict[str, Position],
    latest_prices: Dict[str, float],
) -> float:
    """
    Calculate total portfolio equity.

    Portfolio equity consists of available cash plus the current market
    value of all open positions.
    """

    market_value = 0.0

    for symbol, position in positions.items():
        current_price = latest_prices.get(
            symbol,
            position.entry_price,
        )

        market_value += position.qty * current_price

    return cash + market_value


def calculate_max_drawdown(
    equity_curve: Sequence[Tuple[pd.Timestamp, float]],
) -> float:
    """
    Calculate maximum percentage drawdown from the portfolio equity curve.
    """

    if not equity_curve:
        return 0.0

    peak = equity_curve[0][1]
    maximum_drawdown_pct = 0.0

    for _, equity in equity_curve:
        peak = max(
            peak,
            equity,
        )

        if peak <= 0:
            continue

        drawdown_pct = (
            (peak - equity)
            / peak
            * 100.0
        )

        maximum_drawdown_pct = max(
            maximum_drawdown_pct,
            drawdown_pct,
        )

    return maximum_drawdown_pct


def calculate_equal_weight_buy_and_hold(
    data_by_symbol: Dict[str, pd.DataFrame],
    starting_capital: float,
) -> Tuple[float, float]:
    """
    Calculate an equal-weight buy-and-hold benchmark.

    Starting capital is divided equally across all symbols. Fractional
    quantities are used for the benchmark so each symbol receives exactly
    the same starting allocation.
    """

    valid_symbols = [
        symbol
        for symbol, df in data_by_symbol.items()
        if df is not None and not df.empty
    ]

    if not valid_symbols:
        return starting_capital, 0.0

    allocation_per_symbol = (
        starting_capital
        / len(valid_symbols)
    )

    final_value = 0.0

    for symbol in valid_symbols:
        df = data_by_symbol[symbol]

        first_price = float(
            df["close"].iloc[0]
        )

        last_price = float(
            df["close"].iloc[-1]
        )

        if first_price <= 0:
            continue

        symbol_final_value = (
            allocation_per_symbol
            * (last_price / first_price)
        )

        final_value += symbol_final_value

    return_pct = (
        (final_value - starting_capital)
        / starting_capital
        * 100.0
    )

    return final_value, return_pct


def run_backtest(
    symbols: Sequence[str],
    days: int,
    starting_capital: float,
    short_window: int,
    long_window: int,
    adx_threshold: float,
) -> dict:
    """
    Run a chronological shared-capital backtest.

    All symbol data is combined into a chronological event stream. This
    prevents the same cash from being reused independently by each symbol.
    """

    symbols = normalise_symbols(symbols)

    validate_arguments(
        symbols=symbols,
        days=days,
        starting_capital=starting_capital,
        short_window=short_window,
        long_window=long_window,
        adx_threshold=adx_threshold,
    )

    feed = DataFeed()

    data_by_symbol: Dict[str, pd.DataFrame] = {}

    print()
    print("=" * 72)
    print(
        f"Backtest: {', '.join(symbols)}"
    )
    print("=" * 72)

    for symbol in symbols:
        print(
            f"Loading {symbol}..."
        )

        data_by_symbol[symbol] = prepare_symbol_data(
            feed=feed,
            symbol=symbol,
            days=days,
            short_window=short_window,
            long_window=long_window,
            adx_threshold=adx_threshold,
        )

    # Build one chronological event collection for all symbols.
    #
    # Each timestamp contains a list of:
    #
    #     (symbol, dataframe row)
    #
    # This gives all symbols access to the same cash balance.
    events = defaultdict(list)

    for symbol, df in data_by_symbol.items():
        for timestamp, row in df.iterrows():
            events[timestamp].append(
                (
                    symbol,
                    row,
                )
            )

    cash = float(starting_capital)

    positions: Dict[str, Position] = {}

    latest_prices: Dict[str, float] = {}

    trades: List[Trade] = []

    equity_curve: List[
        Tuple[pd.Timestamp, float]
    ] = []

    stop_loss_exits = 0

    multi_symbol = len(symbols) > 1

    for timestamp in sorted(events):
        day_rows = sorted(
            events[timestamp],
            key=lambda item: item[0],
        )

        # Update all current prices before calculating portfolio equity.
        for symbol, row in day_rows:
            latest_prices[symbol] = float(
                row["close"]
            )

        # Process sells before buys.
        #
        # This means cash released by a sale can be used for another trade
        # occurring on the same timestamp.
        symbols_exited_this_timestamp = set()

        for symbol, row in day_rows:
            position = positions.get(symbol)

            if position is None:
                continue

            price = float(
                row["close"]
            )

            signal = str(
                row["signal"]
            ).strip().upper()

            stop_triggered = risk.stop_loss_triggered(
                position.entry_price,
                price,
                position.entry_atr,
            )

            sell_signal_triggered = (
                signal == "SELL"
            )

            if not stop_triggered and not sell_signal_triggered:
                continue

            if stop_triggered:
                action = "SELL (stop-loss)"
            else:
                action = "SELL"

            proceeds = (
                position.qty
                * price
            )

            pnl = (
                price
                - position.entry_price
            ) * position.qty

            cash += proceeds

            trades.append(
                Trade(
                    symbol=symbol,
                    timestamp=timestamp,
                    action=action,
                    qty=position.qty,
                    price=price,
                    pnl=pnl,
                )
            )

            del positions[symbol]

            symbols_exited_this_timestamp.add(symbol)

            if stop_triggered:
                stop_loss_exits += 1

        # Process buys after processing every sell at this timestamp.
        for symbol, row in day_rows:
            # Do not buy if the symbol already has an open position.
            if symbol in positions:
                continue

            # Avoid selling and immediately buying the same symbol on the
            # same timestamp.
            if symbol in symbols_exited_this_timestamp:
                continue

            signal = str(
                row["signal"]
            ).strip().upper()

            if signal != "BUY":
                continue

            price = float(
                row["close"]
            )

            atr = row["atr"]

            if pd.isna(atr):
                continue

            atr = float(atr)

            if atr <= 0:
                continue

            qty = calculate_position_size(
                available_cash=cash,
                price=price,
                multi_symbol=multi_symbol,
            )

            if qty <= 0:
                continue

            cost = (
                qty
                * price
            )

            # Protect against floating-point rounding or a risk sizing
            # function returning more than the portfolio can afford.
            if cost > cash + 1e-9:
                continue

            cash -= cost

            positions[symbol] = Position(
                qty=qty,
                entry_price=price,
                entry_atr=atr,
                entry_time=timestamp,
            )

            trades.append(
                Trade(
                    symbol=symbol,
                    timestamp=timestamp,
                    action="BUY",
                    qty=qty,
                    price=price,
                )
            )

        portfolio_equity = calculate_portfolio_equity(
            cash=cash,
            positions=positions,
            latest_prices=latest_prices,
        )

        equity_curve.append(
            (
                timestamp,
                portfolio_equity,
            )
        )

    # Close any positions still open when historical data ends.
    for symbol in sorted(
        list(positions)
    ):
        position = positions[symbol]

        df = data_by_symbol[symbol]

        timestamp = df.index[-1]

        price = float(
            df["close"].iloc[-1]
        )

        proceeds = (
            position.qty
            * price
        )

        pnl = (
            price
            - position.entry_price
        ) * position.qty

        cash += proceeds

        trades.append(
            Trade(
                symbol=symbol,
                timestamp=timestamp,
                action="SELL (close)",
                qty=position.qty,
                price=price,
                pnl=pnl,
            )
        )

        del positions[symbol]

    final_timestamp = max(
        df.index[-1]
        for df in data_by_symbol.values()
    )

    equity_curve.append(
        (
            final_timestamp,
            cash,
        )
    )

    total_return_pct = (
        (cash - starting_capital)
        / starting_capital
        * 100.0
    )

    (
        benchmark_final_value,
        benchmark_return_pct,
    ) = calculate_equal_weight_buy_and_hold(
        data_by_symbol=data_by_symbol,
        starting_capital=starting_capital,
    )

    maximum_drawdown_pct = calculate_max_drawdown(
        equity_curve
    )

    closed_trades = [
        trade
        for trade in trades
        if trade.pnl is not None
    ]

    winning_trades = [
        trade
        for trade in closed_trades
        if trade.pnl > 0
    ]

    if closed_trades:
        win_rate = (
            len(winning_trades)
            / len(closed_trades)
            * 100.0
        )
    else:
        win_rate = 0.0

    edge_vs_benchmark = (
        total_return_pct
        - benchmark_return_pct
    )

    print()
    print("=" * 72)
    print("Overall results")
    print("=" * 72)

    print(
        f"Starting capital:       "
        f"${starting_capital:,.2f}"
    )

    print(
        f"Ending capital:         "
        f"${cash:,.2f}"
    )

    print(
        f"Strategy return:         "
        f"{total_return_pct:.2f}%"
    )

    print(
        f"Buy-and-hold value:     "
        f"${benchmark_final_value:,.2f}"
    )

    print(
        f"Buy-and-hold return:     "
        f"{benchmark_return_pct:.2f}%"
    )

    print(
        f"Edge versus benchmark:   "
        f"{edge_vs_benchmark:+.2f} pp"
    )

    print(
        f"Maximum drawdown:        "
        f"-{maximum_drawdown_pct:.2f}%"
    )

    print(
        f"Completed trades:        "
        f"{len(closed_trades)}"
    )

    print(
        f"Winning trades:          "
        f"{len(winning_trades)}"
    )

    print(
        f"Win rate:                "
        f"{win_rate:.1f}%"
    )

    print(
        f"Stop-loss exits:         "
        f"{stop_loss_exits}"
    )

    print()
    print("=" * 72)
    print("Per-symbol results")
    print("=" * 72)

    for symbol in symbols:
        symbol_trades = [
            trade
            for trade in trades
            if trade.symbol == symbol
        ]

        symbol_buys = [
            trade
            for trade in symbol_trades
            if trade.action == "BUY"
        ]

        symbol_closed_trades = [
            trade
            for trade in symbol_trades
            if trade.pnl is not None
        ]

        symbol_winning_trades = [
            trade
            for trade in symbol_closed_trades
            if trade.pnl > 0
        ]

        symbol_pnl = sum(
            trade.pnl or 0.0
            for trade in symbol_closed_trades
        )

        if symbol_closed_trades:
            symbol_win_rate = (
                len(symbol_winning_trades)
                / len(symbol_closed_trades)
                * 100.0
            )
        else:
            symbol_win_rate = 0.0

        print()
        print(f"Symbol:                 {symbol}")

        print(
            f"  BUY trades:           "
            f"{len(symbol_buys)}"
        )

        print(
            f"  Completed trades:     "
            f"{len(symbol_closed_trades)}"
        )

        print(
            f"  Winning trades:       "
            f"{len(symbol_winning_trades)}"
        )

        print(
            f"  Win rate:             "
            f"{symbol_win_rate:.1f}%"
        )

        print(
            f"  Realised P&L:         "
            f"${symbol_pnl:,.2f}"
        )

    if trades:
        print()
        print("=" * 72)
        print("Trade history")
        print("=" * 72)

        for trade in sorted(
            trades,
            key=lambda item: (
                item.timestamp,
                item.symbol,
                item.action,
            ),
        ):
            timestamp_text = trade.timestamp.strftime(
                "%Y-%m-%d"
            )

            if trade.pnl is None:
                print(
                    f"{timestamp_text}  "
                    f"{trade.symbol:<8} "
                    f"{trade.action:<18} "
                    f"qty={trade.qty:,.6f} "
                    f"price=${trade.price:,.2f}"
                )
            else:
                print(
                    f"{timestamp_text}  "
                    f"{trade.symbol:<8} "
                    f"{trade.action:<18} "
                    f"qty={trade.qty:,.6f} "
                    f"price=${trade.price:,.2f} "
                    f"pnl=${trade.pnl:,.2f}"
                )
    else:
        print()
        print("No trades were generated during this backtest.")

    return {
        "symbols": symbols,
        "starting_capital": starting_capital,
        "ending_capital": cash,
        "total_return_pct": total_return_pct,
        "benchmark_final_value": benchmark_final_value,
        "benchmark_return_pct": benchmark_return_pct,
        "edge_vs_benchmark": edge_vs_benchmark,
        "max_drawdown_pct": maximum_drawdown_pct,
        "stop_loss_exits": stop_loss_exits,
        "trades": trades,
        "equity_curve": equity_curve,
    }


def build_parser() -> argparse.ArgumentParser:
    """
    Create the command-line argument parser.
    """

    parser = argparse.ArgumentParser(
        description=(
            "Backtest the SMA-crossover strategy over "
            "historical market data."
        )
    )

    symbol_group = parser.add_mutually_exclusive_group(
        required=True
    )

    symbol_group.add_argument(
        "--symbol",
        help=(
            "Run a single-symbol backtest, for example "
            "--symbol AAPL."
        ),
    )

    symbol_group.add_argument(
        "--symbols",
        nargs="+",
        help=(
            "Run a multi-symbol backtest using one shared "
            "capital pot."
        ),
    )

    parser.add_argument(
        "--days",
        type=int,
        default=180,
        help=(
            "Number of historical days or bars to request. "
            "Default: 180."
        ),
    )

    parser.add_argument(
        "--capital",
        type=float,
        default=10000.0,
        help=(
            "Starting capital. Default: 10000."
        ),
    )

    parser.add_argument(
        "--short",
        type=int,
        default=20,
        help=(
            "Short SMA window in bars. Default: 20."
        ),
    )

    parser.add_argument(
        "--long",
        type=int,
        default=50,
        help=(
            "Long SMA window in bars. Default: 50."
        ),
    )

    parser.add_argument(
        "--adx-threshold",
        type=float,
        default=25.0,
        help=(
            "Minimum ADX required to allow a trade. "
            "Default: 25."
        ),
    )

    return parser


def main() -> None:
    """
    Main command-line entry point.
    """

    parser = build_parser()

    args = parser.parse_args()

    if args.symbols:
        symbols = args.symbols
    else:
        symbols = [args.symbol]

    try:
        run_backtest(
            symbols=symbols,
            days=args.days,
            starting_capital=args.capital,
            short_window=args.short,
            long_window=args.long,
            adx_threshold=args.adx_threshold,
        )

    except (
        ValueError,
        RuntimeError,
    ) as exc:
        parser.error(
            str(exc)
        )

    print()
    print("Backtest complete.")


if __name__ == "__main__":
    main()