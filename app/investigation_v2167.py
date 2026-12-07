"""V21.6.7 Investigation wrapper with ATR-aware execution."""
from __future__ import annotations
import threading
import config
import investigation as legacy
from database import connect
_LOCK=threading.Lock()
def ensure_schema():
    with connect() as db:
        db.execute("""CREATE TABLE IF NOT EXISTS investigation_applications(id INTEGER PRIMARY KEY AUTOINCREMENT,applied_at TEXT NOT NULL,symbol TEXT NOT NULL,days INTEGER NOT NULL,capital REAL NOT NULL,short_window INTEGER NOT NULL,long_window INTEGER NOT NULL,adx_threshold REAL NOT NULL,atr_stop_multiplier REAL NOT NULL,long_return_pct REAL,short_return_pct REAL,previous_json TEXT,applied_json TEXT NOT NULL)""")
def run(payload):
    body=dict(payload or {});atr=float(body.get('atr_stop_multiplier',getattr(config,'ATR_STOP_MULTIPLIER',2.5)))
    if not 0.1<=atr<=20:raise ValueError('ATR stop multiplier must be between 0.1 and 20')
    with _LOCK:
        original=getattr(config,'ATR_STOP_MULTIPLIER',2.5);config.ATR_STOP_MULTIPLIER=atr
        try:result=legacy.run(body)
        finally:config.ATR_STOP_MULTIPLIER=original
    result.setdefault('parameters',{})['atr_stop_multiplier']=atr
    return result
ensure_schema()
