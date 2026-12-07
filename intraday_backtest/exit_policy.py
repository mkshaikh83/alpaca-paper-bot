"""
[Copy of the bot's app/exit_policy.py - keep the two identical.]

Exit rules for LONG positions. Pure functions (no broker, no database) so the live bot and the backtest study
use exactly the same logic.

Two kinds of exit exist:

  PROTECTIVE STOP  - sells when the price falls to the highest of up to three floors:
        atr-stop   entry - stop_mult x ATR(at entry)                            (always on)
        max-loss   entry x (1 - max_loss_pct/100)                               (on when max_loss_pct > 0)
        trailing   highest price since entry - trailing_atr_mult x ATR(at entry) (on when trailing_atr_mult > 0)
     The stop only ever ratchets UP (the trailing floor follows the high-water mark, never falls back).
     Stops are the only exits allowed to realise a loss.

  STRATEGY EXIT    - the SMA/ADX signal turned SELL. With protect_signal_exit_at_loss on, it only sells when the
                     position is up at least min_exit_profit_pct. If it is below that, the bot HOLDS and lets the
                     protective stop (or a later recovery) decide - a lagging signal alone never locks in a loss.

Why a max-loss floor exists: on a very volatile stock 2.5 x ATR can sit more than 10% below the entry. Blocking
signal exits at a loss without a cap would then let a loser run all the way to that wide stop.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ExitSettings:
    stop_mult: float = 2.5
    protect_signal_exit_at_loss: bool = True
    min_exit_profit_pct: float = 0.0
    max_loss_pct: float = 10.0
    trailing_atr_mult: float = 0.0


@dataclass(frozen=True)
class StopLevels:
    atr_stop: float
    max_loss: float | None
    trailing: float | None
    effective: float
    binding: str            # 'atr', 'max-loss' or 'trailing': which floor is the highest right now


def stop_levels(entry_price: float, entry_atr: float, high_water: float, s: ExitSettings) -> StopLevels:
    entry_price, entry_atr = float(entry_price), float(entry_atr)
    atr_stop = entry_price - s.stop_mult * entry_atr
    max_loss = entry_price * (1 - s.max_loss_pct / 100.0) if s.max_loss_pct > 0 else None
    trailing = None
    if s.trailing_atr_mult > 0:
        trailing = max(float(high_water), entry_price) - s.trailing_atr_mult * entry_atr
    candidates = {"atr": atr_stop}
    if max_loss is not None:
        candidates["max-loss"] = max_loss
    if trailing is not None:
        candidates["trailing"] = trailing
    binding = max(candidates, key=candidates.get)           # ties go to the earlier (more basic) rule
    return StopLevels(atr_stop, max_loss, trailing, candidates[binding], binding)


def stop_hit(price: float, levels: StopLevels) -> bool:
    return float(price) <= levels.effective


def signal_exit_allowed(price: float, entry_price: float | None, s: ExitSettings) -> tuple[bool, str]:
    """May a strategy (SMA/ADX) SELL go ahead at this price? Returns (allowed, explanation for the log)."""
    if not s.protect_signal_exit_at_loss:
        return True, "loss protection is off"
    if not entry_price or float(entry_price) <= 0:
        return True, "no entry price on record, so profit can't be checked"
    gain_pct = (float(price) / float(entry_price) - 1.0) * 100.0
    if gain_pct >= s.min_exit_profit_pct:
        return True, f"position is {gain_pct:+.2f}% from entry"
    need = f"at least {s.min_exit_profit_pct:+.2f}%" if s.min_exit_profit_pct else "break-even"
    return False, f"position is {gain_pct:+.2f}% from entry; strategy exits wait for {need}"


def load_settings(get_setting, stop_mult: float) -> ExitSettings:
    """Read the four exit settings through `database.get_setting` (passed in so this module stays pure)."""
    return ExitSettings(
        stop_mult=float(stop_mult),
        protect_signal_exit_at_loss=get_setting("protect_signal_exit_at_loss", True, bool),
        min_exit_profit_pct=get_setting("min_exit_profit_pct", 0.0, float),
        max_loss_pct=get_setting("max_loss_pct", 10.0, float),
        trailing_atr_mult=get_setting("trailing_atr_mult", 0.0, float),
    )
