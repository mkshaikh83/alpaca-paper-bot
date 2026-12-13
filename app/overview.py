"""
Data for the Kestrel Overview page (GET /api/overview).

Everything here is read-only: the database, plus one cached call to Alpaca's
market clock. If Alpaca can't be reached (an outage, maintenance, no network)
the page still loads and says the market state is unknown.
"""
import time

import requests
from datetime import datetime, timezone

import config
import alpaca_status
import exit_policy
from database import connect, get_setting, get_symbol_strategy
from strategy_library import catalogue

_CLOCK_CACHE = {"at": 0.0, "value": None}
_CLOCK_TTL = 60  # seconds


def _market_clock():
    now = time.time()
    if _CLOCK_CACHE["value"] is not None and now - _CLOCK_CACHE["at"] < _CLOCK_TTL:
        return _CLOCK_CACHE["value"]
    # Plain HTTP with a short timeout. alpaca-py has no timeout, so during an Alpaca outage its
    # get_clock() hung for minutes, holding a dashboard worker and leaving the page on "Loading".
    base = "https://paper-api.alpaca.markets" if config.PAPER_TRADING else "https://api.alpaca.markets"
    try:
        r = requests.get(base + "/v2/clock", timeout=(3, 5),
                         headers={"APCA-API-KEY-ID": config.ALPACA_API_KEY or "",
                                  "APCA-API-SECRET-KEY": config.ALPACA_SECRET_KEY or ""})
        r.raise_for_status()
        clock = r.json()
        value = {"known": True, "is_open": bool(clock.get("is_open")),
                 "next_open": clock.get("next_open"), "next_close": clock.get("next_close")}
    except Exception as exc:  # outage, maintenance, no keys: report it, don't break the page
        value = {"known": False, "error": str(exc)[:200]}
    _CLOCK_CACHE.update(at=now, value=value)
    return value


def _bot_status(db):
    interval = int(get_setting("bot_interval", 900, int) or 900)
    row = db.execute("SELECT started_at, completed_at, status FROM bot_cycles ORDER BY id DESC LIMIT 1").fetchone()
    today = datetime.now(timezone.utc).date().isoformat()
    counts = db.execute("SELECT COUNT(*), SUM(CASE WHEN status NOT IN ('ok','completed','success') THEN 1 ELSE 0 END) "
                        "FROM bot_cycles WHERE substr(started_at,1,10)=?", (today,)).fetchone()
    status = {"interval_seconds": interval, "last_started": None, "last_completed": None,
              "last_status": None, "running": False, "cycles_today": int(counts[0] or 0),
              "failed_today": int(counts[1] or 0)}
    if row:
        status.update(last_started=row["started_at"], last_completed=row["completed_at"], last_status=row["status"])
        try:
            last = datetime.fromisoformat(str(row["completed_at"] or row["started_at"]))
            if last.tzinfo is None:
                last = last.replace(tzinfo=timezone.utc)
            age = (datetime.now(timezone.utc) - last).total_seconds()
            status["running"] = age < interval * 2 + 120
            status["seconds_since_last"] = int(age)
        except (TypeError, ValueError):
            pass
    return status


def _stop_for(db, symbol, qty, price):
    """The protective stop for an open long, worked out the same way the bot does."""
    if qty <= 0:
        return None
    entry = db.execute("SELECT * FROM position_entries WHERE symbol=? AND closed_at IS NULL "
                       "ORDER BY id DESC LIMIT 1", (symbol,)).fetchone()
    if not entry or not entry["price"] or not entry["atr"]:
        return {"strategy": entry["strategy"] if entry else None}
    effective = get_symbol_strategy(symbol)
    s = exit_policy.load_settings(get_setting, float(effective.get("atr_stop_multiplier") or 2.5))
    high = max(float(entry["high_water"] or 0), float(entry["price"]))
    levels = exit_policy.stop_levels(float(entry["price"]), float(entry["atr"]), high, s)
    return {"strategy": entry["strategy"] or "sma_adx", "level": round(levels.effective, 2),
            "binding": levels.binding, "entry": float(entry["price"]),
            "distance_pct": round((price - levels.effective) / price * 100, 2) if price else None}


PERIOD_DAYS = {"1W": 7, "1M": 31, "3M": 93, "All": None}
MAX_POINTS = 600


def equity_series(period: str, now=None):
    """Account equity for one chart period, thinned to at most MAX_POINTS points (the last
    snapshot in each time bucket), so "All" is as quick to draw as "1W". The first snapshot of
    the period and the newest are always included, so the chart starts and ends at the right balance."""
    if period not in PERIOD_DAYS:
        raise ValueError(f"unknown period {period!r}; use one of {', '.join(PERIOD_DAYS)}")
    now = now or datetime.now(timezone.utc)
    days = PERIOD_DAYS[period]
    with connect() as db:
        if days is None:
            first = db.execute("SELECT CAST(strftime('%s', MIN(timestamp)) AS INTEGER) FROM equity_snapshots").fetchone()[0]
            since = first or int(now.timestamp())
        else:
            since = int(now.timestamp()) - days * 86400
        bucket = max(1, (int(now.timestamp()) - since) // MAX_POINTS)
        rows = db.execute(
            "SELECT timestamp, equity FROM equity_snapshots WHERE id IN ("
            "  SELECT MAX(id) FROM equity_snapshots WHERE CAST(strftime('%s', timestamp) AS INTEGER) >= ? "
            "  GROUP BY CAST(strftime('%s', timestamp) AS INTEGER) / ?"
            ") OR id = (SELECT MAX(id) FROM equity_snapshots)"
            " OR id = (SELECT MIN(id) FROM equity_snapshots WHERE CAST(strftime('%s', timestamp) AS INTEGER) >= ?)"
            " ORDER BY id", (since, bucket, since)).fetchall()
    return {"period": period, "points": [{"timestamp": r["timestamp"], "equity": float(r["equity"])} for r in rows]}


def payload():
    names = {s["key"]: s["name"].replace(" (current)", "") for s in catalogue()}
    with connect() as db:
        bot = _bot_status(db)
        global_strategy = get_setting("strategy", "sma_adx", str) or "sma_adx"
        positions = {}
        for r in db.execute("SELECT p.* FROM position_snapshots p JOIN (SELECT symbol, MAX(id) id FROM position_snapshots "
                            "GROUP BY symbol) last ON p.id=last.id").fetchall():
            qty = float(r["signed_qty"] if r["signed_qty"] is not None else r["qty"] or 0)
            price = float(r["current_price"] or 0)
            # One point per day (the day's last snapshot), last 30 days. The bot writes two snapshots
            # per cycle from slightly different price sources; per-cycle points drew a zigzag of noise.
            spark = [float(x[0]) for x in db.execute(
                "SELECT current_price FROM position_snapshots WHERE id IN (SELECT MAX(id) FROM position_snapshots "
                "WHERE symbol=? AND current_price>0 GROUP BY substr(timestamp,1,10)) ORDER BY id DESC LIMIT 30",
                (r["symbol"],)).fetchall()][::-1]
            positions[r["symbol"]] = {"stop": _stop_for(db, r["symbol"], qty, price), "spark": spark}
    for p in positions.values():
        stop = p["stop"]
        if stop and stop.get("strategy"):
            stop["strategy_name"] = names.get(stop["strategy"], stop["strategy"])
    mode = "paper" if config.PAPER_TRADING else "live"
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "mode": mode,
        "alpaca": alpaca_status.status(mode),
        "market": _market_clock(),
        "bot": bot,
        "strategy": {"key": global_strategy, "name": names.get(global_strategy, global_strategy)},
        "strategy_names": names,
        "positions": positions,
    }
