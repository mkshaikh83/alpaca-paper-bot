"""
Market-hours gate for stock orders.

Why this exists: the bot decides from daily bars, so a decision made overnight or at the
weekend is based on the previous close. A market order sent then just sits in the queue and
fills at the next opening print, which is the noisiest, widest-spread price of the day.
(That is how an SMCI strategy exit decided at 00:03 filled at the next open.)

Rules for US stocks:
  * Closed market      -> no orders at all. Stops, entries and strategy exits all wait.
  * First N minutes    -> entries and strategy exits wait for the opening prices to settle
                          (setting open_settle_minutes, default 15). Protective stop-loss exits
                          do NOT wait: if a stock gaps through its stop, get out immediately.
  * Crypto ("BTC/USD") -> trades around the clock, so it is never gated.

If the broker clock can't be read, entries and strategy exits fail CLOSED (wait), while stop-loss
exits fail OPEN (a protective sell is worth the risk of queueing).

Settings (database `settings` table; defaults apply if unset):
  market_hours_only    true   set false to restore the old always-submit behaviour
  open_settle_minutes  15
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

NY = ZoneInfo("America/New_York")
KINDS = {"entry", "strategy_exit", "stop"}


@dataclass(frozen=True)
class Gate:
    state: str            # 'open' | 'settling' | 'closed' | 'unknown' | 'disabled'
    entries_ok: bool      # new positions and strategy exits
    stops_ok: bool        # protective stop-loss exits
    reason: str

    def allows(self, symbol: str, kind: str) -> bool:
        if kind not in KINDS:
            raise ValueError(f"unknown order kind: {kind}")
        if "/" in symbol:                      # crypto: 24/7
            return True
        return self.stops_ok if kind == "stop" else self.entries_ok


def evaluate(is_open: bool, next_close, now: datetime | None = None, settle_minutes: float = 15, enforce: bool = True) -> Gate:
    """Pure decision from the broker clock. `next_close` is a datetime (tz-aware) from Alpaca's clock."""
    if not enforce:
        return Gate("disabled", True, True, "market_hours_only is off")
    if not is_open:
        return Gate("closed", False, False, "US market is closed; orders wait for the next session")
    now = now or datetime.now(timezone.utc)
    # While the market is open, next_close is today's close, so its New York date is today's session
    # and 09:30 on that date is the open (early-close days still open at 09:30).
    session_open = next_close.astimezone(NY).replace(hour=9, minute=30, second=0, microsecond=0)
    minutes = (now.astimezone(NY) - session_open).total_seconds() / 60
    if minutes < settle_minutes:
        return Gate("settling", False, True,
                    f"opening prices settling ({max(minutes, 0):.0f} of {settle_minutes:g} min); stops are still active")
    return Gate("open", True, True, "market open")


def fetch_gate(executor, settings: dict | None = None, now: datetime | None = None) -> Gate:
    from database import get_setting
    enforce = get_setting("market_hours_only", True, bool)
    settle = get_setting("open_settle_minutes", 15, float)
    if not enforce:
        return Gate("disabled", True, True, "market_hours_only is off")
    try:
        clock = executor.get_clock()
        return evaluate(bool(clock.is_open), clock.next_close, now=now, settle_minutes=settle, enforce=True)
    except Exception as exc:                                   # noqa: BLE001
        return Gate("unknown", False, True, f"could not read the market clock ({type(exc).__name__}: {exc})")
