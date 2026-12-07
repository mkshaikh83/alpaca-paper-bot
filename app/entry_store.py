"""
Persistent record of the ATR (and indicators) in force when each long position
was opened.

Why this exists: the stop-loss level is `entry price - ATR x multiplier`, where
the ATR is the one measured WHEN THE POSITION WAS OPENED. main.py used to keep
that ATR in a Python dict, so any restart of the bot (a deploy, a crash, a
reboot) wiped it, and the stop silently fell back to the CURRENT ATR - moving
the stop of every open position without anyone noticing. Storing it in the
database makes the stop level the same before and after a restart.

Each row is one position lifetime: closed_at IS NULL while the position is
open. The same rows later feed the Trade Journal (entry ATR, SMAs, ADX, stop).
"""
from database import connect, initialize, now


def record_entry(symbol, qty, price, atr, multiplier=None, sma_short=None, sma_long=None,
                 adx=None, signal="BUY", source="bot", alpaca_order_id=None, strategy=None):
    """Store a new open entry. Any older still-open row for the symbol is closed first."""
    initialize()
    symbol = symbol.upper()
    with connect() as db:
        db.execute("UPDATE position_entries SET closed_at=?, exit_reason=? WHERE symbol=? AND closed_at IS NULL",
                   (now(), "superseded by a newer entry", symbol))
        cur = db.execute(
            "INSERT INTO position_entries(symbol,entered_at,qty,price,atr,atr_stop_multiplier,sma_short,"
            "sma_long,adx,signal,source,alpaca_order_id,strategy) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (symbol, now(), qty, price, float(atr), multiplier, sma_short, sma_long, adx, signal, source,
             str(alpaca_order_id) if alpaca_order_id else None, strategy))
        return cur.lastrowid


def open_entry(symbol):
    """The current open entry for a symbol, or None."""
    initialize()
    with connect() as db:
        row = db.execute("SELECT * FROM position_entries WHERE symbol=? AND closed_at IS NULL "
                         "ORDER BY id DESC LIMIT 1", (symbol.upper(),)).fetchone()
        return dict(row) if row else None


def update_high_water(symbol, price):
    """Raise (never lower) the highest price seen since the open entry. Returns the stored high-water mark."""
    entry = open_entry(symbol)
    if not entry or not price:
        return None
    current = entry.get("high_water") or entry.get("price") or 0.0
    new = max(float(current), float(price))
    if entry.get("high_water") is None or new > float(entry["high_water"]):
        with connect() as db:
            db.execute("UPDATE position_entries SET high_water=? WHERE id=?", (new, entry["id"]))
    return new


def last_stop_out(symbol):
    """The symbol's most recent closed entry if it was closed by a protective stop, else None."""
    initialize()
    with connect() as db:
        row = db.execute("SELECT * FROM position_entries WHERE symbol=? AND closed_at IS NOT NULL "
                         "ORDER BY closed_at DESC, id DESC LIMIT 1", (symbol.upper(),)).fetchone()
    if row and str(row["exit_reason"] or "").startswith("stop-loss"):
        return dict(row)
    return None


def close_entry(symbol, reason):
    """Mark the symbol's open entry closed. Returns how many rows were closed."""
    initialize()
    with connect() as db:
        return db.execute("UPDATE position_entries SET closed_at=?, exit_reason=? WHERE symbol=? AND closed_at IS NULL",
                          (now(), reason, symbol.upper())).rowcount


def atr_for_stop(symbol, position_entry_price, current_atr, multiplier=None, log=print):
    """
    ATR to use for this symbol's stop. Normally the one stored at entry. If there is
    none (the position was opened before this record existed, or opened by hand),
    adopt the CURRENT ATR once and store it, so from then on the stop is fixed and
    no longer drifts with every restart. Returns (atr, entry_row).
    """
    entry = open_entry(symbol)
    if entry and entry.get("atr") and float(entry["atr"]) > 0:
        return float(entry["atr"]), entry
    record_entry(symbol, None, position_entry_price, current_atr, multiplier, source="adopted", signal=None)
    log(f"{symbol}: no entry ATR on record for the open position; adopting the current ATR "
        f"({float(current_atr):.4f}) as its fixed stop basis from now on.")
    return float(current_atr), open_entry(symbol)
