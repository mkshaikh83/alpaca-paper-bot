"""Manually close an Alpaca paper position and safely restore the bot service."""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import time

import config
from executor import Executor
from trade_logger import log_position_snapshot, log_trade
from database import connect, now

DEFAULT_SERVICE = "alpaca-paper-bot"


def run_command(command: list[str], check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(command, text=True, capture_output=True, check=check)


def systemctl_available() -> bool:
    return shutil.which("systemctl") is not None


def service_is_active(service: str) -> bool:
    result = run_command(["systemctl", "is-active", "--quiet", service], check=False)
    return result.returncode == 0


def stop_service(service: str) -> None:
    print(f"Stopping service: {service}")
    result = run_command(["systemctl", "stop", service], check=False)
    if result.returncode != 0:
        message = result.stderr.strip() or result.stdout.strip() or "unknown systemctl error"
        raise RuntimeError(f"Could not stop {service}: {message}")


def start_service(service: str) -> None:
    print(f"Starting service: {service}")
    result = run_command(["systemctl", "start", service], check=False)
    if result.returncode != 0:
        message = result.stderr.strip() or result.stdout.strip() or "unknown systemctl error"
        raise RuntimeError(f"Could not start {service}: {message}")


def cancel_symbol_orders(executor: Executor, symbol: str) -> int:
    """Cancel open orders for one symbol and return the number requested."""
    request = __import__("alpaca.trading.requests", fromlist=["GetOrdersRequest"]).GetOrdersRequest
    status = __import__("alpaca.trading.enums", fromlist=["QueryOrderStatus"]).QueryOrderStatus
    open_orders = executor.client.get_orders(
        filter=request(status=status.OPEN, symbols=[symbol])
    )
    cancelled = 0
    for order in open_orders:
        executor.client.cancel_order_by_id(order.id)
        cancelled += 1
    return cancelled


def list_positions(executor: Executor) -> int:
    positions = executor.get_positions()
    if not positions:
        print("No open positions.")
        return 0

    print(f"{'SYMBOL':<10} {'QTY':>12} {'PRICE':>14} {'MARKET VALUE':>16}")
    print("-" * 56)
    for symbol in sorted(positions):
        position = positions[symbol]
        print(
            f"{symbol:<10} {position['qty']:>12g} "
            f"${position['current_price']:>13,.2f} "
            f"${position['market_value']:>15,.2f}"
        )
    return 0


def wait_for_position_change(
    executor: Executor,
    symbol: str,
    original_qty: float,
    expected_remaining: float,
    timeout: int,
) -> float:
    deadline = time.monotonic() + timeout
    latest_qty = original_qty
    while time.monotonic() < deadline:
        time.sleep(2)
        latest_qty = executor.get_position_qty(symbol)
        if latest_qty <= expected_remaining + 1e-9:
            return latest_qty
    return latest_qty


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Close all or part of a paper position and coordinate the systemd bot service."
    )
    parser.add_argument("symbol", nargs="?", help="Symbol to close, for example SPCX.")
    parser.add_argument("--qty", type=float, help="Share quantity to sell. Fractional values are supported. Omit to close the full position.")
    parser.add_argument("--list", action="store_true", help="List positions without changing anything.")
    parser.add_argument("--yes", action="store_true", help="Skip the confirmation prompt.")
    parser.add_argument("--dry-run", action="store_true", help="Show the action without stopping or trading.")
    parser.add_argument("--service", default=DEFAULT_SERVICE, help=f"systemd service name (default: {DEFAULT_SERVICE}).")
    parser.add_argument("--no-service-control", action="store_true", help="Do not stop or restart systemd.")
    parser.add_argument("--leave-stopped", action="store_true", help="Do not restart a service that was running.")
    parser.add_argument("--wait", type=int, default=30, help="Seconds to wait for the position quantity to update (default: 30).")
    return parser


def main() -> int:
    args = build_parser().parse_args()

    if args.qty is not None and args.qty <= 0:
        raise ValueError("--qty must be greater than zero.")
    if args.wait < 0:
        raise ValueError("--wait cannot be negative.")
    if not args.list and not args.symbol:
        raise ValueError("Provide a symbol or use --list.")

    executor = Executor()
    if args.list:
        return list_positions(executor)

    symbol = args.symbol.strip().upper()
    position = executor.get_positions().get(symbol)
    if not position or position["qty"] <= 0:
        print(f"No open long position found for {symbol}.")
        return 0

    current_qty = position["qty"]
    if args.qty is None:
        sell_qty = current_qty
        full_close = True
    else:
        if args.qty > current_qty:
            raise ValueError(
                f"Requested {args.qty:g} shares, but the open {symbol} position is {current_qty:g}."
            )
        sell_qty = float(args.qty)
        full_close = abs(sell_qty - current_qty) < 1e-9

    print(f"Symbol:              {symbol}")
    print(f"Current quantity:    {current_qty:g}")
    print(f"Current price:       ${position['current_price']:,.2f}")
    print(f"Current market value:${position['market_value']:,.2f}")
    print(f"Quantity to sell:    {sell_qty:g}")
    print(f"Action:              {'FULL CLOSE' if full_close else 'PARTIAL CLOSE'}")

    if args.dry_run:
        print("Dry run only. No service or order changes were made.")
        return 0

    if not args.yes:
        answer = input(f"Type SELL {symbol} to continue: ").strip().upper()
        if answer != f"SELL {symbol}":
            print("Cancelled. No order was submitted.")
            return 0

    manage_service = not args.no_service_control
    if manage_service and not systemctl_available():
        raise RuntimeError("systemctl is unavailable. Use --no-service-control for manual execution.")
    if manage_service and os.geteuid() != 0:
        raise PermissionError(
            "Service control requires root. Run the command with sudo, or use --no-service-control."
        )

    was_active = service_is_active(args.service) if manage_service else False
    service_stopped = False

    try:
        if manage_service and was_active:
            stop_service(args.service)
            service_stopped = True
        elif manage_service:
            print(f"Service {args.service} was already stopped; it will remain stopped.")

        cancelled = cancel_symbol_orders(executor, symbol)
        if cancelled:
            print(f"Cancelled {cancelled} open order(s) for {symbol}.")
            time.sleep(1)

        note = "manual-close" if full_close else "manual-partial-close"
        order = executor.submit_market_order(symbol, sell_qty, "SELL")
        order_id = str(getattr(order, "id", "")) or None
        order_status = str(getattr(order, "status", "submitted"))
        with connect() as db:
            db.execute(
                "INSERT OR REPLACE INTO orders(alpaca_order_id,timestamp,symbol,side,qty,status,filled_qty,filled_avg_price,reason,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                (order_id, now(), symbol, "SELL", sell_qty, order_status, 0, None, note, now()),
            )
        log_trade(symbol, "SELL", sell_qty, position["current_price"], note=note, alpaca_order_id=order_id, source="manual")
        print(f"Submitted {note} market order for {sell_qty:g} {symbol}.")

        if args.wait:
            expected = max(current_qty - sell_qty, 0.0)
            remaining = wait_for_position_change(
                executor, symbol, current_qty, expected, args.wait
            )
            if remaining <= expected + 1e-9:
                refreshed = executor.get_positions().get(symbol, {})
                refreshed_qty = float(refreshed.get("qty", 0.0))
                refreshed_entry = refreshed.get("entry_price") if refreshed_qty else None
                refreshed_price = float(
                    refreshed.get("current_price", position["current_price"])
                )
                refreshed_value = float(refreshed.get("market_value", 0.0))
                refreshed_pl = refreshed.get("unrealized_pl")
                log_position_snapshot(
                    symbol,
                    refreshed_qty,
                    refreshed_entry,
                    refreshed_price,
                    refreshed_value,
                    refreshed_pl,
                )
                with connect() as db:
                    db.execute(
                        "UPDATE orders SET status='filled',filled_qty=?,filled_avg_price=?,updated_at=? WHERE alpaca_order_id=?",
                        (sell_qty, position["current_price"], now(), order_id),
                    )
                print(f"Position updated. Remaining quantity: {refreshed_qty:g}")
            else:
                print(
                    f"Order submitted, but the position still shows {remaining:g} shares after "
                    f"{args.wait} seconds. Check Alpaca order status."
                )
        return 0

    finally:
        if manage_service and was_active:
            if args.leave_stopped:
                print(f"Service {args.service} was left stopped as requested.")
            elif service_stopped:
                try:
                    start_service(args.service)
                    if service_is_active(args.service):
                        print(f"Service {args.service} restarted successfully.")
                    else:
                        print(f"WARNING: {args.service} did not report active after restart.")
                except Exception as exc:
                    print(f"ERROR: failed to restart {args.service}: {exc}", file=sys.stderr)
                    print(f"Run manually: sudo systemctl start {args.service}", file=sys.stderr)


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        print("\nInterrupted. Service restoration will be attempted when applicable.")
        raise SystemExit(130)
    except Exception as exc:
        print(f"ERROR: {type(exc).__name__}: {exc}", file=sys.stderr)
        raise SystemExit(1)
