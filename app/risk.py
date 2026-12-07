"""
Basic risk management: position sizing and stop-loss checks.
Deliberately simple — extend with correlation checks across symbols, max
daily loss limits, etc. as you go.
"""
import config


def position_size(equity: float, price: float,
                   max_position_pct: float = config.MAX_POSITION_PCT) -> int:
    """
    Return the number of whole shares to buy given account equity, current
    price, and the max fraction of equity to risk on this position.
    """
    if price <= 0:
        return 0
    dollar_amount = equity * max_position_pct
    shares = int(dollar_amount // price)
    return max(shares, 0)


def position_size_with_available_cash(available_cash: float, price: float,
                                       max_position_pct: float = config.MAX_POSITION_PCT) -> int:
    """
    Return the number of whole shares to buy given available cash (after
    accounting for existing positions), current price, and max position %.
    
    This is used in multi-symbol mode where positions are tracked globally
    and available cash = total equity - value of all open positions.
    """
    if price <= 0:
        return 0
    dollar_amount = available_cash * max_position_pct
    shares = int(dollar_amount // price)
    return max(shares, 0)


def stop_loss_price(entry_price: float, entry_atr: float,
                     multiplier: float = config.ATR_STOP_MULTIPLIER) -> float:
    """
    Return the price at which a long position should be stopped out, based
    on the asset's own volatility (ATR) at the time of entry rather than a
    flat percentage. A volatile symbol gets a wider stop; a calm one gets
    a tighter stop — both scaled the same way.
    """
    return entry_price - (multiplier * entry_atr)


def stop_loss_triggered(entry_price: float, current_price: float,
                         entry_atr: float,
                         multiplier: float = config.ATR_STOP_MULTIPLIER) -> bool:
    """True if current_price has fallen through the ATR-based stop level."""
    if entry_price <= 0 or entry_atr <= 0:
        return False
    return current_price <= stop_loss_price(entry_price, entry_atr, multiplier)

