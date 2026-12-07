"""Complete database event, account, position, indicator, trade and cycle writers."""
from database import connect, now


def log_trade(symbol, action, qty, price, note="", alpaca_order_id=None, source="bot"):
    with connect() as db:
        db.execute(
            "INSERT INTO trades(timestamp,symbol,action,qty,price,reason,alpaca_order_id,source) VALUES(?,?,?,?,?,?,?,?)",
            (now(), symbol.upper(), action, qty, price, note, alpaca_order_id, source),
        )


def log_account_snapshot(equity, cash, buying_power, global_limit, managed, available):
    with connect() as db:
        db.execute(
            "INSERT INTO equity_snapshots(timestamp,equity,cash,buying_power,global_pool_limit,managed_value,available_pool) VALUES(?,?,?,?,?,?,?)",
            (now(), equity, cash, buying_power, global_limit, managed, available),
        )


def log_position_snapshot(symbol, qty, entry_price, current_price, market_value, unrealized_pl, signed_qty=None, position_side=None):
    magnitude=abs(float(qty or 0))
    side=str(position_side or ("short" if signed_qty is not None and float(signed_qty)<0 else ("long" if magnitude else "flat"))).lower()
    signed=float(signed_qty) if signed_qty is not None else (-magnitude if side=="short" else magnitude)
    with connect() as db:
        db.execute(
            "INSERT INTO position_snapshots(timestamp,symbol,qty,signed_qty,position_side,entry_price,current_price,market_value,unrealized_pl) VALUES(?,?,?,?,?,?,?,?,?)",
            (now(), symbol.upper(), magnitude, signed, side, entry_price, current_price, market_value, unrealized_pl),
        )


def log_indicator_snapshot(symbol, sma_short, sma_long, adx, close_price=None, atr=None, signal=None):
    gap = (sma_short - sma_long) / sma_long * 100 if sma_long else 0
    with connect() as db:
        db.execute(
            "INSERT INTO indicator_snapshots(timestamp,symbol,close_price,sma_short,sma_long,adx,atr,gap_pct,signal) VALUES(?,?,?,?,?,?,?,?,?)",
            (now(), symbol.upper(), close_price, sma_short, sma_long, adx, atr, gap, signal),
        )


def start_cycle():
    with connect() as db:
        cursor = db.execute(
            "INSERT INTO bot_cycles(started_at,status,symbols_processed,symbols_failed,orders_submitted) VALUES(?,?,?,?,?)",
            (now(), "running", 0, 0, 0),
        )
        return cursor.lastrowid


def finish_cycle(cycle_id, duration_seconds, symbols_processed, symbols_failed, orders_submitted, reconciled_orders, status="completed", error=None):
    with connect() as db:
        db.execute(
            "UPDATE bot_cycles SET completed_at=?,duration_seconds=?,symbols_processed=?,symbols_failed=?,orders_submitted=?,reconciled_orders=?,status=?,error=? WHERE id=?",
            (now(), duration_seconds, symbols_processed, symbols_failed, orders_submitted, reconciled_orders, status, error, cycle_id),
        )
