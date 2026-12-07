"""SQLite persistence layer for configuration and operational history."""
from __future__ import annotations
import os, sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parent
DB_PATH = Path(os.getenv("ALPACA_DB_PATH", PROJECT_DIR / "data" / "alpaca.db"))

SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL, value_type TEXT NOT NULL, description TEXT, updated_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS credentials (key TEXT PRIMARY KEY, value TEXT NOT NULL, updated_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS symbols (symbol TEXT PRIMARY KEY, enabled INTEGER NOT NULL DEFAULT 1 CHECK(enabled IN (0,1)), pool_limit REAL NOT NULL DEFAULT 0 CHECK(pool_limit>=0), fractionable INTEGER NOT NULL DEFAULT 0 CHECK(fractionable IN (0,1)), fractional_enabled INTEGER NOT NULL DEFAULT 0 CHECK(fractional_enabled IN (0,1)), shortable INTEGER NOT NULL DEFAULT 0 CHECK(shortable IN (0,1)), borrow_status TEXT NOT NULL DEFAULT 'unknown', short_enabled INTEGER NOT NULL DEFAULT 0 CHECK(short_enabled IN (0,1)), short_pool_limit REAL NOT NULL DEFAULT 0 CHECK(short_pool_limit>=0), short_loss_pct REAL NOT NULL DEFAULT 0 CHECK(short_loss_pct>=0 AND short_loss_pct<=100), minimum_short_price REAL NOT NULL DEFAULT 5 CHECK(minimum_short_price>=5), short_eligibility_checked_at TEXT, updated_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS deleted_symbols (id INTEGER PRIMARY KEY AUTOINCREMENT, symbol TEXT NOT NULL, deleted_at TEXT NOT NULL, deleted_by TEXT, pool_limit REAL NOT NULL DEFAULT 0, first_seen TEXT, last_seen TEXT, first_price REAL, last_price REAL, price_change REAL, price_change_pct REAL, highest_price REAL, lowest_price REAL, orders_count INTEGER NOT NULL DEFAULT 0, trades_count INTEGER NOT NULL DEFAULT 0, realised_pnl REAL NOT NULL DEFAULT 0, last_qty REAL NOT NULL DEFAULT 0, last_entry_price REAL, last_market_value REAL NOT NULL DEFAULT 0, reason TEXT);
CREATE INDEX IF NOT EXISTS ix_deleted_symbols_symbol ON deleted_symbols(symbol);
CREATE TABLE IF NOT EXISTS short_shadow_signals (id INTEGER PRIMARY KEY AUTOINCREMENT,timestamp TEXT NOT NULL,symbol TEXT NOT NULL,signal TEXT NOT NULL,price REAL NOT NULL,short_pool_limit REAL NOT NULL,short_loss_pct REAL NOT NULL,loss_allowance REAL NOT NULL,proposed_qty REAL NOT NULL,indicative_cover_price REAL,accepted INTEGER NOT NULL,reason TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS trades (id INTEGER PRIMARY KEY AUTOINCREMENT, timestamp TEXT NOT NULL, symbol TEXT NOT NULL, action TEXT NOT NULL, qty REAL NOT NULL, price REAL NOT NULL, reason TEXT, alpaca_order_id TEXT, source TEXT NOT NULL DEFAULT 'bot');
CREATE TABLE IF NOT EXISTS orders (id INTEGER PRIMARY KEY AUTOINCREMENT, alpaca_order_id TEXT UNIQUE, timestamp TEXT NOT NULL, symbol TEXT NOT NULL, side TEXT NOT NULL, qty REAL NOT NULL, status TEXT NOT NULL, filled_qty REAL NOT NULL DEFAULT 0, filled_avg_price REAL, reason TEXT, position_effect TEXT, updated_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS equity_snapshots (id INTEGER PRIMARY KEY AUTOINCREMENT, timestamp TEXT NOT NULL, equity REAL NOT NULL, cash REAL, buying_power REAL, global_pool_limit REAL, managed_value REAL, available_pool REAL);
CREATE TABLE IF NOT EXISTS position_snapshots (id INTEGER PRIMARY KEY AUTOINCREMENT, timestamp TEXT NOT NULL, symbol TEXT NOT NULL, qty REAL NOT NULL, signed_qty REAL, position_side TEXT, entry_price REAL, current_price REAL, market_value REAL, unrealized_pl REAL);
CREATE TABLE IF NOT EXISTS indicator_snapshots (id INTEGER PRIMARY KEY AUTOINCREMENT, timestamp TEXT NOT NULL, symbol TEXT NOT NULL, close_price REAL, sma_short REAL, sma_long REAL, adx REAL, atr REAL, gap_pct REAL, signal TEXT);
CREATE TABLE IF NOT EXISTS realised_trades (id INTEGER PRIMARY KEY AUTOINCREMENT, sell_order_id TEXT NOT NULL, symbol TEXT NOT NULL, opened_at TEXT, closed_at TEXT NOT NULL, qty REAL NOT NULL, buy_price REAL NOT NULL, sell_price REAL NOT NULL, realised_pnl REAL NOT NULL, return_pct REAL NOT NULL);
CREATE INDEX IF NOT EXISTS ix_realised_symbol_time ON realised_trades(symbol,closed_at);
CREATE TABLE IF NOT EXISTS bot_cycles (id INTEGER PRIMARY KEY AUTOINCREMENT, started_at TEXT NOT NULL, completed_at TEXT, duration_seconds REAL, symbols_processed INTEGER NOT NULL DEFAULT 0, symbols_failed INTEGER NOT NULL DEFAULT 0, orders_submitted INTEGER NOT NULL DEFAULT 0, reconciled_orders INTEGER NOT NULL DEFAULT 0, status TEXT NOT NULL, error TEXT);
CREATE INDEX IF NOT EXISTS ix_bot_cycles_started ON bot_cycles(started_at);
CREATE TABLE IF NOT EXISTS service_events (id INTEGER PRIMARY KEY AUTOINCREMENT, timestamp TEXT NOT NULL, level TEXT NOT NULL, event_type TEXT NOT NULL, message TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS ix_trades_symbol_time ON trades(symbol,timestamp);
CREATE TABLE IF NOT EXISTS position_entries (id INTEGER PRIMARY KEY AUTOINCREMENT, symbol TEXT NOT NULL, entered_at TEXT NOT NULL, qty REAL, price REAL, atr REAL NOT NULL, atr_stop_multiplier REAL, sma_short REAL, sma_long REAL, adx REAL, signal TEXT, source TEXT NOT NULL DEFAULT 'bot', alpaca_order_id TEXT, closed_at TEXT, exit_reason TEXT, high_water REAL, strategy TEXT);
CREATE INDEX IF NOT EXISTS ix_position_entries_symbol ON position_entries(symbol,closed_at);
CREATE INDEX IF NOT EXISTS ix_orders_status ON orders(status,updated_at);
CREATE INDEX IF NOT EXISTS ix_positions_symbol_time ON position_snapshots(symbol,timestamp);
CREATE INDEX IF NOT EXISTS ix_indicators_symbol_time ON indicator_snapshots(symbol,timestamp);
"""
DEFAULTS = {
 "paper_trading": ("true","bool","Use Alpaca paper environment"), "bot_interval":("900","int","Seconds between cycles"),
 "short_window":("20","int","Short SMA"), "long_window":("50","int","Long SMA"), "adx_period":("14","int","ADX period"),
 "adx_threshold":("25","float","ADX threshold"), "atr_stop_multiplier":("2.5","float","ATR stop multiplier"),
 "max_position_pct":("1.0","float","Fraction of available symbol budget"), "trading_pool_size":("10000","float","Global managed pool; 0 uses account equity"),
 "short_execution_enabled":("false","bool","Master switch for paper short execution"), "max_open_short_positions":("2","int","Maximum simultaneous paper short positions"), "stale_order_threshold_minutes":("30","int","Minutes before an open paper order is considered stale"),
 "protect_signal_exit_at_loss":("true","bool","Strategy (SMA/ADX) exits only sell when the position is at a profit; at a loss the stop-loss protects it"),
 "min_exit_profit_pct":("0","float","Minimum % gain over entry before a strategy exit may sell (0 = break-even)"),
 "max_loss_pct":("10","float","Hard stop: sell if the price falls this % below entry, even if the ATR stop is wider (0 disables)"),
 "trailing_atr_mult":("0","float","Trailing stop distance in entry-ATRs below the highest price since entry (0 disables)"),
 "reentry_requires_fresh_signal":("true","bool","After a stop-loss, only buy the symbol again once its BUY signal has switched off and back on"),
 "strategy":("sma_adx","str","Entry strategy for every symbol without its own choice (see strategy_library.py)"),
 "donchian_entry_days":("20","int","Donchian: buy on a close above the highest high of this many previous days"),
 "donchian_exit_days":("10","int","Donchian: sell on a close below the lowest low of this many previous days"),
 "rsi_period":("2","int","RSI pullback: RSI period"),
 "rsi_entry_below":("10","float","RSI pullback: buy when RSI is below this"),
 "rsi_trend_sma":("200","int","RSI pullback: only buy above this long-term SMA"),
 "rsi_exit_sma":("5","int","RSI pullback: sell on a close above this short SMA"),
 "macd_fast":("12","int","MACD fast EMA"),
 "macd_slow":("26","int","MACD slow EMA"),
 "macd_signal":("9","int","MACD signal EMA")
}
def now(): return datetime.now(timezone.utc).isoformat(timespec="seconds")

class _ClosingConnection(sqlite3.Connection):
    # sqlite3.Connection's own __exit__ (used by "with connect() as db:")
    # only commits or rolls back the transaction — it does NOT close the
    # connection or release its file descriptor. Every call site in this
    # codebase uses the "with connect() as db:" pattern expecting it to
    # clean up, so instead of touching dozens of call sites individually,
    # fix it once here: this subclass closes the connection after the
    # normal commit/rollback behavior, so every existing "with" block
    # gets correct cleanup for free.
    def __exit__(self, exc_type, exc_val, exc_tb):
        try:
            return super().__exit__(exc_type, exc_val, exc_tb)
        finally:
            self.close()

def connect(path: Path|None=None):
    target=Path(path or DB_PATH); target.parent.mkdir(parents=True,exist_ok=True)
    db=sqlite3.connect(target,timeout=10,factory=_ClosingConnection); db.row_factory=sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON"); db.execute("PRAGMA busy_timeout=10000"); db.execute("PRAGMA journal_mode=WAL")
    return db

_schema_ready_for_path=set()  # in-memory guard: which DB paths have had initialize() run this process
def initialize(path: Path|None=None, force: bool=False):
    # get_setting/set_setting/get_credential all call initialize() on
    # EVERY invocation — meaning every credential lookup was re-running a
    # full executescript plus several PRAGMA table_info + ALTER TABLE
    # existence checks, and opening its own extra connection to do so.
    # Under real traffic (every request re-checking auth = 2 of these
    # calls each) that adds up fast. The schema only actually needs to be
    # applied once per process; skip the expensive work on repeat calls.
    key=str(Path(path or DB_PATH))
    if key in _schema_ready_for_path and not force:
        return
    with connect(path) as db:
        db.executescript(SCHEMA)
        symbol_columns={row["name"] for row in db.execute("PRAGMA table_info(symbols)")}
        if "fractionable" not in symbol_columns: db.execute("ALTER TABLE symbols ADD COLUMN fractionable INTEGER NOT NULL DEFAULT 0 CHECK(fractionable IN (0,1))")
        if "fractional_enabled" not in symbol_columns: db.execute("ALTER TABLE symbols ADD COLUMN fractional_enabled INTEGER NOT NULL DEFAULT 0 CHECK(fractional_enabled IN (0,1))")
        if "shortable" not in symbol_columns: db.execute("ALTER TABLE symbols ADD COLUMN shortable INTEGER NOT NULL DEFAULT 0 CHECK(shortable IN (0,1))")
        if "borrow_status" not in symbol_columns: db.execute("ALTER TABLE symbols ADD COLUMN borrow_status TEXT NOT NULL DEFAULT 'unknown'")
        if "short_enabled" not in symbol_columns: db.execute("ALTER TABLE symbols ADD COLUMN short_enabled INTEGER NOT NULL DEFAULT 0 CHECK(short_enabled IN (0,1))")
        if "short_pool_limit" not in symbol_columns: db.execute("ALTER TABLE symbols ADD COLUMN short_pool_limit REAL NOT NULL DEFAULT 0 CHECK(short_pool_limit>=0)")
        if "short_loss_pct" not in symbol_columns: db.execute("ALTER TABLE symbols ADD COLUMN short_loss_pct REAL NOT NULL DEFAULT 0 CHECK(short_loss_pct>=0 AND short_loss_pct<=100)")
        if "minimum_short_price" not in symbol_columns: db.execute("ALTER TABLE symbols ADD COLUMN minimum_short_price REAL NOT NULL DEFAULT 5 CHECK(minimum_short_price>=5)")
        if "short_eligibility_checked_at" not in symbol_columns: db.execute("ALTER TABLE symbols ADD COLUMN short_eligibility_checked_at TEXT")
        position_columns={row["name"] for row in db.execute("PRAGMA table_info(position_snapshots)")}
        if "signed_qty" not in position_columns: db.execute("ALTER TABLE position_snapshots ADD COLUMN signed_qty REAL")
        if "position_side" not in position_columns: db.execute("ALTER TABLE position_snapshots ADD COLUMN position_side TEXT")
        entry_columns={row["name"] for row in db.execute("PRAGMA table_info(position_entries)")}
        if "high_water" not in entry_columns: db.execute("ALTER TABLE position_entries ADD COLUMN high_water REAL")
        if "strategy" not in entry_columns: db.execute("ALTER TABLE position_entries ADD COLUMN strategy TEXT")
        order_columns={row["name"] for row in db.execute("PRAGMA table_info(orders)")}
        if "position_effect" not in order_columns: db.execute("ALTER TABLE orders ADD COLUMN position_effect TEXT")
        for key,(value,kind,desc) in DEFAULTS.items(): db.execute("INSERT OR IGNORE INTO settings VALUES(?,?,?,?,?)",(key,value,kind,desc,now()))
    target=Path(path or DB_PATH); os.chmod(target,0o600)
    _schema_ready_for_path.add(str(target))
def get_setting(key,default=None,cast=str):
    initialize()
    with connect() as db: row=db.execute("SELECT value FROM settings WHERE key=?",(key,)).fetchone()
    if not row: return default
    value=row[0]
    if cast is bool: return value.lower() in {"1","true","yes","on"}
    return cast(value)
def set_setting(key,value,kind="str",description=""):
    initialize()
    with connect() as db: db.execute("INSERT INTO settings VALUES(?,?,?,?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value,value_type=excluded.value_type,description=excluded.description,updated_at=excluded.updated_at",(key,str(value),kind,description,now()))
def get_credential(key):
    initialize()
    with connect() as db: row=db.execute("SELECT value FROM credentials WHERE key=?",(key,)).fetchone()
    return row[0] if row else ""
def set_credential(key,value):
    with connect() as db: db.execute("INSERT INTO credentials VALUES(?,?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at",(key,value,now()))
def enabled_symbols():
    initialize()
    with connect() as db: return [dict(r) for r in db.execute("SELECT symbol,pool_limit,fractionable,fractional_enabled,shortable,borrow_status,short_enabled,short_pool_limit,short_loss_pct,minimum_short_price FROM symbols WHERE enabled=1 ORDER BY symbol")]
def event(level,event_type,message):
    with connect() as db: db.execute("INSERT INTO service_events(timestamp,level,event_type,message) VALUES(?,?,?,?)",(now(),level,event_type,message))
initialize()
# V21.6.4 per-symbol strategy overrides
def ensure_symbol_strategy_schema():
    with connect() as db:
        db.execute("""CREATE TABLE IF NOT EXISTS symbol_strategy_overrides (
            symbol TEXT PRIMARY KEY,
            override_enabled INTEGER NOT NULL DEFAULT 0 CHECK(override_enabled IN (0,1)),
            short_window INTEGER,
            long_window INTEGER,
            adx_threshold REAL,
            atr_stop_multiplier REAL,
            updated_at TEXT NOT NULL,
            FOREIGN KEY(symbol) REFERENCES symbols(symbol) ON DELETE CASCADE
        )""")
        columns={row["name"] for row in db.execute("PRAGMA table_info(symbol_strategy_overrides)")}
        if "strategy" not in columns: db.execute("ALTER TABLE symbol_strategy_overrides ADD COLUMN strategy TEXT")

def get_symbol_strategy(symbol):
    ensure_symbol_strategy_schema()
    defaults={
        'short_window':get_setting('short_window',20,int),
        'long_window':get_setting('long_window',50,int),
        'adx_threshold':get_setting('adx_threshold',25,float),
        'atr_stop_multiplier':get_setting('atr_stop_multiplier',2.5,float),
    }
    with connect() as db:
        row=db.execute('SELECT * FROM symbol_strategy_overrides WHERE symbol=?',(str(symbol).upper(),)).fetchone()
    record=dict(row) if row else {}
    enabled=bool(record.get('override_enabled',0))
    effective=defaults.copy()
    if enabled:
        for key in effective:
            if record.get(key) is not None: effective[key]=record[key]
    from strategy_library import resolve
    global_strategy=resolve(get_setting('strategy','sma_adx',str))
    choice=record.get('strategy') or None
    effective['strategy']=resolve(choice) if choice else global_strategy
    return {'symbol':str(symbol).upper(),'override_enabled':enabled,'defaults':defaults,'overrides':{k:record.get(k) for k in defaults},'effective':effective,'updated_at':record.get('updated_at'),
            'strategy_choice':choice,'strategy_source':'symbol' if choice else 'global','global_strategy':global_strategy}

def set_symbol_strategy(symbol, override_enabled, short_window=None, long_window=None, adx_threshold=None, atr_stop_multiplier=None):
    ensure_symbol_strategy_schema(); symbol=str(symbol).upper().strip()
    with connect() as db:
        if not db.execute('SELECT 1 FROM symbols WHERE symbol=?',(symbol,)).fetchone(): raise ValueError('Unknown symbol')
    values={
        'short_window':None if short_window in (None,'') else int(short_window),
        'long_window':None if long_window in (None,'') else int(long_window),
        'adx_threshold':None if adx_threshold in (None,'') else float(adx_threshold),
        'atr_stop_multiplier':None if atr_stop_multiplier in (None,'') else float(atr_stop_multiplier),
    }
    if override_enabled:
        if values['short_window'] is None or values['long_window'] is None: raise ValueError('Both SMA windows are required when overrides are enabled')
        if not 2 <= values['short_window'] < values['long_window'] <= 1000: raise ValueError('Short SMA must be at least 2 and lower than Long SMA (maximum 1000)')
        if values['adx_threshold'] is None or not 0 <= values['adx_threshold'] <= 100: raise ValueError('ADX threshold must be between 0 and 100')
        if values['atr_stop_multiplier'] is None or not 0.1 <= values['atr_stop_multiplier'] <= 20: raise ValueError('ATR stop multiplier must be between 0.1 and 20')
    with connect() as db:
        db.execute("""INSERT INTO symbol_strategy_overrides(symbol,override_enabled,short_window,long_window,adx_threshold,atr_stop_multiplier,updated_at)
        VALUES(?,?,?,?,?,?,?) ON CONFLICT(symbol) DO UPDATE SET override_enabled=excluded.override_enabled,short_window=excluded.short_window,long_window=excluded.long_window,adx_threshold=excluded.adx_threshold,atr_stop_multiplier=excluded.atr_stop_multiplier,updated_at=excluded.updated_at""",
        (symbol,1 if override_enabled else 0,values['short_window'],values['long_window'],values['adx_threshold'],values['atr_stop_multiplier'],now()))
    return get_symbol_strategy(symbol)

def set_global_strategy(key):
    from strategy_library import is_known
    if not is_known(key): raise ValueError(f'Unknown strategy: {key}')
    set_setting('strategy', key, 'str', DEFAULTS['strategy'][2])
    return key

def set_symbol_strategy_choice(symbol, key):
    """key=None (or '') removes the symbol's own choice so it follows the global strategy again."""
    from strategy_library import is_known
    ensure_symbol_strategy_schema(); symbol=str(symbol).upper().strip(); key=key or None
    if key is not None and not is_known(key): raise ValueError(f'Unknown strategy: {key}')
    with connect() as db:
        if not db.execute('SELECT 1 FROM symbols WHERE symbol=?',(symbol,)).fetchone(): raise ValueError('Unknown symbol')
        db.execute("""INSERT INTO symbol_strategy_overrides(symbol,override_enabled,strategy,updated_at) VALUES(?,0,?,?)
        ON CONFLICT(symbol) DO UPDATE SET strategy=excluded.strategy,updated_at=excluded.updated_at""",(symbol,key,now()))
    return get_symbol_strategy(symbol)

ensure_symbol_strategy_schema()

# V21.6.7 investigation applications
def ensure_investigation_application_schema():
    with connect() as db:
        db.execute("""CREATE TABLE IF NOT EXISTS investigation_applications(id INTEGER PRIMARY KEY AUTOINCREMENT,applied_at TEXT NOT NULL,symbol TEXT NOT NULL,days INTEGER NOT NULL,capital REAL NOT NULL,short_window INTEGER NOT NULL,long_window INTEGER NOT NULL,adx_threshold REAL NOT NULL,atr_stop_multiplier REAL NOT NULL,long_return_pct REAL,short_return_pct REAL,previous_json TEXT,applied_json TEXT NOT NULL)""")
ensure_investigation_application_schema()
