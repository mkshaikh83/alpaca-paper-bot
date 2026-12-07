"""Database-backed runtime configuration."""
from database import DB_PATH, enabled_symbols, get_credential, get_setting
ALPACA_API_KEY=get_credential("alpaca_api_key")
ALPACA_SECRET_KEY=get_credential("alpaca_secret_key")
PAPER_TRADING=get_setting("paper_trading",True,bool)
BOT_INTERVAL=get_setting("bot_interval",900,int)
SHORT_WINDOW=get_setting("short_window",20,int)
LONG_WINDOW=get_setting("long_window",50,int)
ADX_PERIOD=get_setting("adx_period",14,int)
ADX_THRESHOLD=get_setting("adx_threshold",25.0,float)
ATR_STOP_MULTIPLIER=get_setting("atr_stop_multiplier",2.5,float)
MAX_POSITION_PCT=get_setting("max_position_pct",1.0,float)
TRADING_POOL_SIZE=get_setting("trading_pool_size",10000.0,float)
SHORT_EXECUTION_ENABLED=get_setting("short_execution_enabled",False,bool)
MAX_OPEN_SHORT_POSITIONS=get_setting("max_open_short_positions",2,int)
SYMBOL_CONFIG={r["symbol"]:r for r in enabled_symbols()}
SYMBOL_POOLS={symbol:float(row["pool_limit"]) for symbol,row in SYMBOL_CONFIG.items()}
FRACTIONAL_SYMBOLS={symbol for symbol,row in SYMBOL_CONFIG.items() if bool(row.get("fractionable")) and bool(row.get("fractional_enabled"))}

def refresh_symbol_config():
    """
    Re-queries enabled_symbols() and rebinds SYMBOL_CONFIG/SYMBOL_POOLS/
    FRACTIONAL_SYMBOLS to the current database state.

    These three were previously only ever computed once, at process
    startup, when this module was first imported. Every consumer accesses
    them via `config.SYMBOL_CONFIG` etc. (module attribute lookup, not
    `from config import SYMBOL_CONFIG`), so simply rebinding the names
    here is enough for every consumer to see the update immediately —
    nothing else needs to change.

    Returns the current set of enabled symbols, for callers that want to
    detect newly-added ones without a second DB query.
    """
    global SYMBOL_CONFIG, SYMBOL_POOLS, FRACTIONAL_SYMBOLS
    SYMBOL_CONFIG={r["symbol"]:r for r in enabled_symbols()}
    SYMBOL_POOLS={symbol:float(row["pool_limit"]) for symbol,row in SYMBOL_CONFIG.items()}
    FRACTIONAL_SYMBOLS={symbol for symbol,row in SYMBOL_CONFIG.items() if bool(row.get("fractionable")) and bool(row.get("fractional_enabled"))}
    return set(SYMBOL_CONFIG)
def configured_symbols(): return list(SYMBOL_POOLS)
def require_api_credentials():
    if not ALPACA_API_KEY or not ALPACA_SECRET_KEY: raise RuntimeError("Alpaca credentials are not configured. Run: bot_admin.py credentials set")
def validate_pool_configuration(symbols):
    if TRADING_POOL_SIZE<0: raise ValueError("trading_pool_size cannot be negative")
    if not 0<MAX_POSITION_PCT<=1: raise ValueError("max_position_pct must be > 0 and <= 1")
    capped=sum(v for k,v in SYMBOL_POOLS.items() if k in symbols and v>0)
    if TRADING_POOL_SIZE>0 and capped>TRADING_POOL_SIZE: raise ValueError("Capped symbol pools exceed the global pool")
