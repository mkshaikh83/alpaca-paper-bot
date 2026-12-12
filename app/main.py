"""Run the multi-symbol Alpaca paper-trading loop with controlled budgets."""

from __future__ import annotations

import net_timeouts  # noqa: F401  (time limit on every Alpaca call)
import argparse
import math
import time
import signal
from decimal import Decimal, ROUND_DOWN
from datetime import datetime, timezone

import pandas as pd

import config
import risk
from data_feed import DataFeed
from executor import Executor
from strategy import add_adx, add_moving_averages, generate_signal
from short_execution import process_symbol as process_short_symbol
from database import get_setting, get_symbol_strategy
from entry_store import atr_for_stop, close_entry, last_stop_out, open_entry, record_entry, update_high_water
import exit_policy
import market_hours
import strategy_library
from service_lifecycle import ServiceRun
from trade_logger import (finish_cycle, log_account_snapshot, log_indicator_snapshot, log_position_snapshot, log_trade, start_cycle)


def drop_incomplete_today_bar(df):
    if df.empty:
        return df
    today = datetime.now(timezone.utc).date()
    if df.index[-1].date() == today:
        return df.iloc[:-1]
    return df


def highest_close_since(df, entry_row):
    """Highest daily close on or after the day the position was opened (None if there is none yet)."""
    try:
        opened = pd.Timestamp(entry_row["entered_at"])
        since = df[df.index >= opened.normalize()]
        return float(since["close"].max()) if len(since) else None
    except Exception:                                                  # noqa: BLE001 - high-water is best effort
        return None


def reentry_blocked(symbol, df, strategy_key, params):
    """(blocked, explanation): after a stop-out, wait for the entry signal to switch off and back on."""
    if not get_setting("reentry_requires_fresh_signal", True, bool):
        return False, ""
    stop = last_stop_out(symbol)
    if not stop:
        return False, ""
    try:
        stopped_on = pd.Timestamp(stop["closed_at"]).tz_convert("America/New_York").date()
    except (TypeError, ValueError):
        stopped_on = pd.Timestamp(stop["closed_at"]).date()
    if strategy_library.fresh_signal_since(df, strategy_key, params, stopped_on):
        return False, ""
    return True, (f"stopped out on {stopped_on} ({stop['exit_reason']}); waiting for the {strategy_key} BUY signal "
                  f"to switch off and back on before buying again")


class PoolManager:
    """Enforce the global pool and optional symbol-specific caps.

    A SYMBOL_POOLS value of 0 means that the symbol has no symbol-specific
    cap. It can use the remaining global pool, subject to account cash and
    MAX_POSITION_PCT.
    """

    def __init__(self, symbols: list[str], account_equity: float):
        self.symbols = [symbol.upper() for symbol in symbols]
        self.global_limit = (
            min(account_equity, config.TRADING_POOL_SIZE)
            if config.TRADING_POOL_SIZE > 0
            else account_equity
        )
        self.pool_limits = {
            symbol: config.SYMBOL_POOLS.get(symbol, 0.0)
            for symbol in self.symbols
        }

    def add_symbol(self, symbol: str) -> None:
        """
        Registers a symbol discovered mid-run (see refresh_active_symbols
        in run()) without reconstructing the whole PoolManager. Keeps
        global_limit as-is — adding one more symbol to a shared pool
        doesn't require resizing the pool itself, only tracking a limit
        for the new symbol. No-op if already tracked.
        """
        symbol = symbol.upper()
        if symbol in self.symbols:
            return
        self.symbols.append(symbol)
        self.pool_limits[symbol] = config.SYMBOL_POOLS.get(symbol, 0.0)

    def status(self, positions: dict[str, dict[str, float]]) -> dict:
        managed_value = sum(
            positions.get(symbol, {}).get("market_value", 0.0)
            for symbol in self.symbols
        )
        global_remaining = max(self.global_limit - managed_value, 0.0)
        symbol_status = {}

        for symbol in self.symbols:
            used = positions.get(symbol, {}).get("market_value", 0.0)
            configured_limit = self.pool_limits[symbol]
            unlimited = configured_limit == 0
            remaining = (
                global_remaining
                if unlimited
                else max(configured_limit - used, 0.0)
            )
            symbol_status[symbol] = {
                "limit": configured_limit,
                "unlimited": unlimited,
                "used": used,
                "remaining": remaining,
            }

        return {
            "global_limit": self.global_limit,
            "global_used": managed_value,
            "global_remaining": global_remaining,
            "symbols": symbol_status,
        }

    def buy_budget(
        self,
        symbol: str,
        positions: dict[str, dict[str, float]],
        cash: float,
    ) -> float:
        pools = self.status(positions)
        symbol_pool = pools["symbols"][symbol]
        if symbol_pool["unlimited"]:
            symbol_available = pools["global_remaining"]
        else:
            symbol_available = symbol_pool["remaining"]
        return max(min(symbol_available, pools["global_remaining"], cash), 0.0)

    def print_configuration(self) -> None:
        print(f"Bot global pool: ${self.global_limit:,.2f}")
        print(
            "MAX_POSITION_PCT applied to each new order budget: "
            f"{config.MAX_POSITION_PCT:.0%}"
        )
        for symbol in self.symbols:
            limit = self.pool_limits[symbol]
            description = "UNLIMITED within global pool" if limit == 0 else f"${limit:,.2f}"
            fractional = "fractional enabled" if symbol in config.FRACTIONAL_SYMBOLS else "whole shares"
            print(f"  {symbol}: {description}; {fractional}")


def order_quantity(symbol: str, budget: float, price: float, use_risk_sizing: bool, fixed_qty: int) -> float:
    """Return whole or fractional share quantity without exceeding the budget.

    Fractional quantities are truncated, never rounded up, to six decimal places.
    This stays below Alpaca's supported precision while reducing floating-point noise.
    """
    if budget <= 0 or price <= 0:
        return 0.0
    allocation = budget * config.MAX_POSITION_PCT if use_risk_sizing else min(budget, fixed_qty * price)
    raw = Decimal(str(allocation)) / Decimal(str(price))
    if symbol.upper() in config.FRACTIONAL_SYMBOLS:
        qty = raw.quantize(Decimal("0.000001"), rounding=ROUND_DOWN)
        return float(qty) if qty * Decimal(str(price)) >= Decimal("1") else 0.0
    return float(max(int(raw), 0))



def alpaca_unreachable(exc: BaseException) -> bool:
    """True for errors that mean "can't reach Alpaca right now" (network, timeout, 5xx),
    False for errors a retry won't fix (bad keys, bad request)."""
    import requests
    if isinstance(exc, (requests.exceptions.RequestException, ConnectionError, TimeoutError)):
        return True
    status = getattr(exc, "status_code", None)
    try:
        return int(status) >= 500
    except (TypeError, ValueError):
        return False


def wait_for_alpaca(step, what: str, sleep=time.sleep, first_delay: int = 15, max_delay: int = 300):
    """Run step(); while Alpaca is unreachable, wait and try again (15 s doubling to 5 min).
    Lets the service start during an Alpaca outage or maintenance instead of crash-looping."""
    delay = first_delay
    while True:
        try:
            return step()
        except Exception as exc:  # noqa: BLE001 - re-raised unless it's an outage
            if not alpaca_unreachable(exc):
                raise
            print(f"[{datetime.now()}] {what}: can't reach Alpaca ({type(exc).__name__}: {str(exc)[:160]}). "
                  f"Trying again in {delay}s.", flush=True)
            sleep(delay)
            delay = min(delay * 2, max_delay)


def run(symbols: list[str], interval: int, use_risk_sizing: bool, fixed_qty: int) -> None:
    symbols = list(dict.fromkeys(symbol.strip().upper() for symbol in symbols if symbol.strip()))
    config.validate_pool_configuration(symbols)

    feed = DataFeed()
    executor = Executor()
    pool_manager = PoolManager(symbols, wait_for_alpaca(executor.get_equity, "Startup"))
    pool_manager.print_configuration()

    # V21.5: complete recovery before waiting for the normal strategy interval.
    startup_pass = 0
    while startup_pass < 3:
        startup_pass += 1
        startup = wait_for_alpaca(executor.integrity_cycle, "Startup integrity check")
        status = startup["integrity"]["status"]
        allowed = bool(startup.get("entries_allowed"))
        print(f"[{datetime.now()}] Startup integrity pass {startup_pass}: status={status}; repairs={startup['repairs']}; entries_allowed={allowed}.")
        if status != "critical" and allowed:
            break
        if startup_pass < 3:
            print(f"[{datetime.now()}] Startup issues detected; running immediate recovery pass {startup_pass + 1} without waiting {interval}s.")
    else:
        raise RuntimeError("Startup reliability recovery did not clear critical issues after 3 immediate passes")

    print(
        f"[{datetime.now()}] Starting paper loop for {', '.join(symbols)} "
        f"every {interval}s. Ctrl+C to stop."
    )

    while True:
        cycle_started = time.monotonic()
        cycle_id = start_cycle()
        processed = failed = orders_submitted = reconciled = 0
        cycle_error = None
        try:
            # Pick up symbols added via the dashboard since this process
            # started. config.SYMBOL_CONFIG/SYMBOL_POOLS/FRACTIONAL_SYMBOLS
            # were previously only ever read once, at startup — a symbol
            # added later just sat in the database, fully configured but
            # never actually evaluated, until the process was restarted.
            # This only ADDS newly-enabled symbols; it deliberately never
            # removes one that's since been disabled, so a symbol with an
            # open position keeps being monitored (stop-loss included)
            # until that position is actually closed, rather than being
            # silently dropped out from under an open trade.
            currently_enabled = config.refresh_symbol_config()
            newly_enabled = sorted(currently_enabled - set(symbols))
            for new_symbol in newly_enabled:
                try:
                    # Same check run at startup for the original symbol
                    # list — re-run per new symbol so a misconfigured pool
                    # limit is caught here instead of silently violating
                    # the global pool cap. A bad symbol is skipped (and
                    # retried next cycle) rather than crashing the whole
                    # cycle and dropping monitoring for every other symbol.
                    config.validate_pool_configuration(symbols + [new_symbol])
                except ValueError as exc:
                    print(f"[{datetime.now()}] Skipping newly-enabled symbol "
                          f"{new_symbol}: {exc}. Will retry next cycle.")
                    continue
                symbols.append(new_symbol)
                pool_manager.add_symbol(new_symbol)
                print(f"[{datetime.now()}] Picked up newly-enabled symbol: {new_symbol}")

            reconciled = executor.reconcile_orders()
            print(f"[{datetime.now()}] Reconciled {reconciled} Alpaca order(s).")
            integrity = executor.integrity_cycle()
            if integrity["integrity"]["status"] == "critical" or not integrity.get("entries_allowed"):
                print(f"[{datetime.now()}] Cycle integrity found unresolved issues; running one immediate recovery cycle.")
                integrity = executor.integrity_cycle()
            if integrity["integrity"]["status"] == "critical" or not integrity.get("entries_allowed"):
                raise RuntimeError("Position integrity remains critical after immediate recovery cycle")
            print(f"[{datetime.now()}] Position integrity {integrity['integrity']['status']}; repairs={integrity['repairs']}.")
            gate = market_hours.fetch_gate(executor)
            if gate.state not in {"open", "disabled"}:
                print(f"[{datetime.now()}] Market gate: {gate.state}: {gate.reason}.")
            account = executor.get_account()
            cycle_positions = executor.get_positions()
            cycle_pools = pool_manager.status(cycle_positions)
            log_account_snapshot(float(account.equity), float(account.cash), float(account.buying_power), cycle_pools["global_limit"], cycle_pools["global_used"], cycle_pools["global_remaining"])
            for symbol in symbols:
                strategy_settings = get_symbol_strategy(symbol)
                effective = strategy_settings["effective"]
                params = strategy_library.params_from(effective, get_setting)
                active_key = effective["strategy"]
                # A position is exited by the strategy that opened it, even after a switch.
                owner_entry = open_entry(symbol)
                owner_key = (owner_entry or {}).get("strategy")
                owner_key = owner_key if strategy_library.is_known(owner_key) else None
                keys = {active_key} | ({owner_key} if owner_key else set())
                df = drop_incomplete_today_bar(feed.get_historical_bars(symbol, days=strategy_library.history_days(keys, params)))
                if df.empty:
                    print(f"[{datetime.now()}] {symbol}: no confirmed bars; skipping.")
                    continue
                df = strategy_library.add_base_indicators(df, params)
                latest_bar = feed.get_latest_bar(symbol)
                live_price = float(latest_bar.close)
                last = df.iloc[-1]

                positions = executor.get_positions()
                current_qty = positions.get(symbol, {}).get("qty", 0.0)
                pools = pool_manager.status(positions)
                symbol_pool = pools["symbols"][symbol]

                position = positions.get(symbol, {})
                position_side = position.get("side", "flat") if current_qty else "flat"
                entry_price = position.get("entry_price") if current_qty else None
                market_value = float(position.get("market_value", 0.0))
                unrealized_pl = position.get("unrealized_pl")
                if unrealized_pl is None and current_qty and entry_price:
                    unrealized_pl = (live_price - float(entry_price)) * float(position.get("signed_qty", -current_qty if position_side=="short" else current_qty))
                holding_long_now = current_qty > 0 and position_side == "long"
                decide_key = owner_key if (holding_long_now and owner_key) else active_key
                decision = strategy_library.decide(df, decide_key, params, holding=holding_long_now)
                signal = decision.signal
                if not decision.ready:
                    print(f"[{datetime.now()}] {symbol}: {decide_key} {decision.reason}; no new signal, stops stay active.")
                if holding_long_now and owner_key and owner_key != active_key:
                    print(f"[{datetime.now()}] {symbol}: position opened by {owner_key}; its exits follow {owner_key} "
                          f"until it closes (new entries use {active_key}).")
                log_position_snapshot(symbol, current_qty, entry_price, live_price, market_value, unrealized_pl, signed_qty=position.get("signed_qty", -current_qty if position_side=="short" else current_qty), position_side=position_side)
                log_indicator_snapshot(symbol, float(last["sma_short"]), float(last["sma_long"]), float(last["adx"]), close_price=float(last["close"]), atr=float(last["atr"]), signal=signal)
                processed += 1

                print(
                    f"[{datetime.now()}] {symbol} price=${live_price:.2f} strategy={decide_key} signal={signal} "
                    f"position={current_qty:g} symbol_pool=${symbol_pool['used']:,.2f}/"
                    f"{'UNLIMITED' if symbol_pool['unlimited'] else '$' + format(symbol_pool['limit'], ',.2f')} "
                    f"global=${pools['global_used']:,.2f}/"
                    f"${pools['global_limit']:,.2f}"
                    + (f" ({decision.reason})" if decision.ready and decision.reason else "")
                )

                short_action = (process_short_symbol(executor, symbol, position, last, live_price, signal, config.SYMBOL_CONFIG.get(symbol, {}), config.SHORT_EXECUTION_ENABLED, config.MAX_OPEN_SHORT_POSITIONS)
                                if gate.allows(symbol, "entry") else None)
                if short_action:
                    action, action_qty, reason = short_action
                    if action in {"SHORT", "COVER"}:
                        orders_submitted += 1
                        evidence_reason = ("open-short; " if action == "SHORT" else "cover-short; ") + reason
                        log_trade(symbol, "SELL" if action == "SHORT" else "BUY", action_qty, live_price, note=evidence_reason)
                        print(f"[{datetime.now()}] {action} {action_qty:g} {symbol} @ approximately ${live_price:.2f}; {reason}")
                    elif action == "SKIP":
                        print(f"[{datetime.now()}] {symbol}: SHORT skipped; {reason}.")
                    if action in {"SHORT", "COVER", "SHORT_HELD"}:
                        continue

                holding_long = current_qty > 0 and position_side == "long"
                if not holding_long and open_entry(symbol) and not executor.has_open_order(symbol):
                    # An entry record is still open but the position is gone (closed by hand,
                    # or by the broker) and no order is pending: retire it so its old ATR can
                    # never be reused for a later position in this symbol.
                    close_entry(symbol, "position no longer held (closed outside the bot or by the broker)")

                if holding_long:
                    entry_price = positions[symbol]["entry_price"]
                    # ATR measured when the position was opened, stored in the database so the
                    # stop level survives restarts (see entry_store.py).
                    stop_atr, _entry = atr_for_stop(symbol, entry_price, float(last["atr"]),
                                                    float(effective["atr_stop_multiplier"]),
                                                    log=lambda m: print(f"[{datetime.now()}] {m}"))
                    exit_cfg = exit_policy.load_settings(get_setting, float(effective["atr_stop_multiplier"]))
                    # Highest price seen since entry: stored (so it survives restarts), topped up from the daily
                    # closes since entry and the live price. Only ever rises.
                    high_water = max(float(_entry.get("high_water") or 0.0), float(entry_price),
                                     highest_close_since(df, _entry) or 0.0, live_price)
                    update_high_water(symbol, high_water)
                    levels = exit_policy.stop_levels(float(entry_price), float(stop_atr), high_water, exit_cfg)
                    stop_price = levels.effective
                    if exit_policy.stop_hit(live_price, levels):
                        stop_note = "stop-loss" if levels.binding == "atr" else f"stop-loss:{levels.binding}"
                        if not gate.allows(symbol, "stop"):
                            print(f"[{datetime.now()}] {symbol}: {stop_note} level reached (${stop_price:.2f}); "
                                  f"holding the order until the market opens ({gate.reason}).")
                            continue
                        if not executor.has_open_order(symbol):
                            # reason="stop-loss" is what submit_market_order expects for any protective exit:
                            # it is recorded on the order, and exempts it from the
                            # critical-reconciliation entry block. The finer label goes in the trade note.
                            order = executor.submit_market_order(symbol, current_qty, "SELL", reason="stop-loss")
                            if order is not None:
                                orders_submitted += 1
                                log_trade(symbol, "SELL", current_qty, live_price, note=stop_note,
                                          alpaca_order_id=str(order.id))
                                close_entry(symbol, stop_note)
                                detail = {"atr": f"entry ${float(entry_price):.2f} - {exit_cfg.stop_mult:g} x ATR {float(stop_atr):.2f}",
                                          "max-loss": f"max loss {exit_cfg.max_loss_pct:g}% below entry ${float(entry_price):.2f}",
                                          "trailing": f"{exit_cfg.trailing_atr_mult:g} x ATR {float(stop_atr):.2f} below the high ${high_water:.2f}"}[levels.binding]
                                print(f"[{datetime.now()}] {levels.binding.upper()} STOP SELL {current_qty:g} {symbol} "
                                      f"(stop ${stop_price:.2f}: {detail})")
                        continue

                if signal in {"BUY", "SELL"} and not gate.allows(symbol, "entry" if signal == "BUY" else "strategy_exit") \
                        and (signal == "BUY" and current_qty == 0 or signal == "SELL" and current_qty > 0):
                    print(f"[{datetime.now()}] {symbol}: {signal} signal deferred; {gate.reason}.")
                    continue

                if signal == "BUY" and current_qty == 0:
                    blocked, why = reentry_blocked(symbol, df, active_key, params)
                    if blocked:
                        print(f"[{datetime.now()}] {symbol}: BUY held; {why}.")
                        continue
                    if executor.has_open_order(symbol):
                        print(f"[{datetime.now()}] {symbol}: BUY skipped; order already pending.")
                        continue

                    positions = executor.get_positions()
                    cash = executor.get_cash()
                    budget = pool_manager.buy_budget(symbol, positions, cash)
                    qty = order_quantity(
                        symbol,
                        budget,
                        live_price,
                        use_risk_sizing,
                        fixed_qty,
                    )
                    if qty <= 0:
                        print(
                            f"[{datetime.now()}] {symbol}: BUY signal but no whole share fits. "
                            f"Available symbol budget=${budget:,.2f}, price=${live_price:,.2f}."
                        )
                        continue

                    order = executor.submit_market_order(symbol, qty, "BUY")
                    if order is None:
                        print(f"[{datetime.now()}] {symbol}: BUY not submitted; an identical order decision is already in flight.")
                        continue
                    orders_submitted += 1
                    log_trade(
                        symbol,
                        "BUY",
                        qty,
                        live_price,
                        note=f"pool=${budget:.2f}; max_pct={config.MAX_POSITION_PCT:.2f}; strategy={active_key}",
                        alpaca_order_id=str(order.id),
                    )
                    record_entry(symbol, qty, live_price, float(last["atr"]),
                                 float(effective["atr_stop_multiplier"]),
                                 sma_short=float(last["sma_short"]), sma_long=float(last["sma_long"]),
                                 adx=float(last["adx"]), signal=signal, alpaca_order_id=order.id,
                                 strategy=active_key)
                    print(f"[{datetime.now()}] BUY {qty} {symbol} @ approximately ${live_price:.2f}")

                elif signal == "SELL" and current_qty > 0:
                    sell_ok, sell_why = exit_policy.signal_exit_allowed(
                        live_price, (position or {}).get("entry_price"),
                        exit_policy.load_settings(get_setting, float(effective["atr_stop_multiplier"])))
                    if not sell_ok:
                        print(f"[{datetime.now()}] {symbol}: SELL signal held; {sell_why}. "
                              f"The protective stop stays active.")
                    elif not executor.has_open_order(symbol):
                        order = executor.submit_market_order(symbol, current_qty, "SELL", reason="strategy")
                        if order is not None:
                            orders_submitted += 1
                            note = strategy_library.exit_note(decide_key)
                            log_trade(symbol, "SELL", current_qty, live_price, note=note,
                                      alpaca_order_id=str(order.id))
                            close_entry(symbol, note)
                            print(f"[{datetime.now()}] SELL {current_qty:g} {symbol} @ approximately ${live_price:.2f}")

        except KeyboardInterrupt:
            print("\nStopped by user.")
            return
        except Exception as exc:
            cycle_error = f"{type(exc).__name__}: {exc}"
            failed += 1
            print(f"[{datetime.now()}] ERROR: {cycle_error}")
        finally:
            finish_cycle(cycle_id, time.monotonic() - cycle_started, processed, failed, orders_submitted, reconciled, status="completed" if cycle_error is None else "failed", error=cycle_error)

        try:
            time.sleep(interval)
        except KeyboardInterrupt:
            print("\nStopped by user while waiting for the next cycle.")
            return


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--symbols", nargs="+", help="Override symbols configured by SYMBOL_POOLS in .env")
    parser.add_argument("--qty", type=int, default=1)
    parser.add_argument("--interval", type=int, default=config.BOT_INTERVAL, help="Seconds between cycles; defaults to BOT_INTERVAL from .env")
    parser.add_argument("--risk-sizing", action="store_true")
    args = parser.parse_args()

    if args.qty <= 0:
        parser.error("--qty must be greater than zero.")
    if args.interval <= 0:
        parser.error("--interval must be greater than zero.")

    symbols = args.symbols or config.configured_symbols()
    if not symbols:
        parser.error("No symbols supplied. Set SYMBOL_POOLS in .env or use --symbols.")
    lifecycle=ServiceRun().start().install_signal_handlers()
    try:
        run(symbols, args.interval, args.risk_sizing, args.qty)
        if lifecycle.signal_name:
            message=f"Shutdown requested by {lifecycle.signal_name}"
            print(message)
            lifecycle.close("signal",message)
        else:
            lifecycle.close("clean","Shutdown complete")
    except KeyboardInterrupt:
        message=f"Shutdown requested by {lifecycle.signal_name}" if lifecycle.signal_name else "Shutdown requested by keyboard interrupt"
        print("\n"+message)
        lifecycle.close("signal",message)
    except ValueError as exc:
        message=f"Configuration failure: {exc}"
        lifecycle.close("configuration_error",message,f"{type(exc).__name__}: {exc}")
        raise
    except Exception as exc:
        message=f"Unexpected failure: {type(exc).__name__}: {exc}"
        lifecycle.close("unexpected_error",message,message)
        raise


if __name__ == "__main__":
    main()
