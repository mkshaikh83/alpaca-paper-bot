"""V20.7 trade evidence, summaries and exports."""
from __future__ import annotations
import csv, io, json
from database import connect, now

def ensure_schema():
 with connect() as db:
  db.executescript('''
  CREATE TABLE IF NOT EXISTS trade_journal(id INTEGER PRIMARY KEY AUTOINCREMENT,correlation_id TEXT NOT NULL UNIQUE,symbol TEXT NOT NULL,side TEXT NOT NULL CHECK(side IN ('long','short')),status TEXT NOT NULL DEFAULT 'open',entry_time TEXT NOT NULL,entry_action TEXT NOT NULL,entry_qty REAL NOT NULL,entry_price REAL NOT NULL,entry_reason TEXT,entry_signal TEXT,entry_sma_short REAL,entry_sma_long REAL,entry_adx REAL,entry_atr REAL,borrow_status TEXT,alpaca_entry_order_id TEXT,exit_time TEXT,exit_action TEXT,exit_qty REAL,exit_price REAL,exit_reason TEXT,alpaca_exit_order_id TEXT,realised_pnl REAL,return_pct REAL,max_favourable_excursion REAL DEFAULT 0,max_adverse_excursion REAL DEFAULT 0,created_at TEXT NOT NULL,updated_at TEXT NOT NULL);
  CREATE INDEX IF NOT EXISTS ix_trade_journal_symbol ON trade_journal(symbol,entry_time);
  CREATE INDEX IF NOT EXISTS ix_trade_journal_status ON trade_journal(status,entry_time);
  CREATE TABLE IF NOT EXISTS order_evidence(id INTEGER PRIMARY KEY AUTOINCREMENT,correlation_id TEXT NOT NULL,event_time TEXT NOT NULL,symbol TEXT NOT NULL,stage TEXT NOT NULL,status TEXT NOT NULL,intended_qty REAL,submitted_qty REAL,filled_qty REAL,expected_price REAL,fill_price REAL,slippage REAL,alpaca_order_id TEXT,client_order_id TEXT,reason TEXT,details_json TEXT,UNIQUE(correlation_id,stage,status));
  CREATE INDEX IF NOT EXISTS ix_order_evidence_corr ON order_evidence(correlation_id,event_time);
  ''')

def _rows(sql,p=()):
 with connect() as db:return [dict(r) for r in db.execute(sql,p)]


# --- Reason enrichment -------------------------------------------------------
# The journal is built from realised_trades (a P&L ledger), which stores prices and
# times but not WHY a trade was opened or closed. Those rows used to carry fixed
# placeholder text. The reasons do exist elsewhere - the bot logs each decision in
# `trades` (note: 'stop-loss' / 'strategy') and, since entry_store.py, the ATR and
# indicators at entry in `position_entries` - so link them back here.
import re
from datetime import datetime, timezone

PLACEHOLDER_ENTRY = 'Historical realised long trade'
PLACEHOLDER_EXIT = 'Historical realised close'
UNRECORDED_ENTRY = 'Entry reason not recorded (no matching bot log entry)'
UNRECORDED_EXIT = 'Exit reason not recorded (no matching bot log entry)'
MATCH_WINDOW_SECONDS = 120


def _parse_time(value):
    if not value:
        return None
    text = str(value).strip().replace('Z', '+00:00')
    text = re.sub(r'(\.\d{6})\d+', r'\1', text)   # Alpaca can send nanoseconds
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _nearest(rows, time_key, when, order_id=None, id_key=None):
    """Closest row to `when` within the match window. A row that carries a DIFFERENT
    order id than the one we want belongs to another order and is never matched."""
    best, best_gap = None, None
    for row in rows:
        if order_id and id_key and row.get(id_key) and str(row[id_key]) != str(order_id):
            continue
        stamp = _parse_time(row.get(time_key))
        if stamp is None or when is None:
            continue
        gap = abs((stamp - when).total_seconds())
        if gap <= MATCH_WINDOW_SECONDS and (best is None or gap < best_gap):
            best, best_gap = row, gap
    return best


def _describe_exit(trade, entry, entry_price):
    note = (trade.get('reason') or '').strip()
    if trade.get('source') == 'manual':
        return 'Manual close from the dashboard' + (f' ({note})' if note else '')
    if note == 'stop-loss' or note.startswith('stop-loss:'):
        kind = note.partition(':')[2]
        atr, mult = (entry or {}).get('atr'), (entry or {}).get('atr_stop_multiplier')
        if kind == 'max-loss':
            return 'Max-loss stop: the price fell to the maximum-loss limit below the entry price'
        if kind == 'trailing':
            return 'Trailing stop: the price fell back from its high since entry to the trailing stop'
        text = 'Stop-loss: the price fell to the ATR stop'
        if atr and mult and entry_price:
            text += (f' (entry ${float(entry_price):.2f} - {float(mult):g} x ATR {float(atr):.2f}'
                     f' = ${float(entry_price) - float(mult) * float(atr):.2f})')
        return text
    if note.startswith('strategy:'):
        from strategy_library import STRATEGIES
        key = note.partition(':')[2]
        info = STRATEGIES.get(key)
        return f'Strategy exit ({info.name}): {info.exit_rule[0].lower()}{info.exit_rule[1:]}' if info else f'Strategy exit ({key})'
    if note == 'strategy':
        return 'Strategy exit: short SMA fell below long SMA with ADX confirming the trend'
    return f'{note} (bot)' if note else UNRECORDED_EXIT


def _describe_entry(trade, entry):
    if trade is None:
        return UNRECORDED_ENTRY
    note = (trade.get('reason') or '').strip()
    if trade.get('source') == 'manual':
        return 'Manual buy' + (f' ({note})' if note else '')
    text = 'Strategy BUY signal' + (f' ({note})' if note else '')
    if entry and entry.get('atr'):
        text += f" | entry ATR {float(entry['atr']):.2f}"
    return text


def _enrich_legacy_rows():
    """Replace placeholder reasons on legacy journal rows with the real ones. Idempotent:
    a row is only touched while it still carries placeholder text, and rows that cannot
    be matched are marked 'not recorded' so they are not retried on every page load."""
    with connect() as db:
        pending = [dict(r) for r in db.execute(
            "SELECT id,symbol,entry_time,exit_time,entry_price,alpaca_exit_order_id FROM trade_journal "
            "WHERE correlation_id LIKE 'legacy-realised-%' AND (entry_reason=? OR exit_reason=?)",
            (PLACEHOLDER_ENTRY, PLACEHOLDER_EXIT))]
        if not pending:
            return 0
        for row in pending:
            symbol, sell_id = row['symbol'], row['alpaca_exit_order_id']
            sell_order = db.execute('SELECT timestamp FROM orders WHERE alpaca_order_id=?', (sell_id,)).fetchone() if sell_id else None
            exit_when = _parse_time(sell_order['timestamp'] if sell_order else None) or _parse_time(row['exit_time'])
            entry_when = _parse_time(row['entry_time'])
            buy_order = db.execute("SELECT alpaca_order_id FROM orders WHERE symbol=? AND UPPER(side)='BUY' AND timestamp=? LIMIT 1",
                                   (symbol, row['entry_time'])).fetchone()
            buy_id = buy_order['alpaca_order_id'] if buy_order else None

            sells = [dict(r) for r in db.execute("SELECT * FROM trades WHERE symbol=? AND UPPER(action)='SELL'", (symbol,))]
            buys = [dict(r) for r in db.execute("SELECT * FROM trades WHERE symbol=? AND UPPER(action)='BUY'", (symbol,))]
            exit_trade = next((t for t in sells if sell_id and t.get('alpaca_order_id') == sell_id), None) \
                or _nearest(sells, 'timestamp', exit_when, sell_id, 'alpaca_order_id')
            entry_trade = next((t for t in buys if buy_id and t.get('alpaca_order_id') == buy_id), None) \
                or _nearest(buys, 'timestamp', entry_when, buy_id, 'alpaca_order_id')
            entries = [dict(r) for r in db.execute('SELECT * FROM position_entries WHERE symbol=?', (symbol,))]
            entry_rec = next((e for e in entries if buy_id and e.get('alpaca_order_id') == buy_id), None) \
                or _nearest(entries, 'entered_at', entry_when, buy_id, 'alpaca_order_id')

            exit_reason = _describe_exit(exit_trade, entry_rec, row['entry_price']) if exit_trade else UNRECORDED_EXIT
            entry_reason = _describe_entry(entry_trade, entry_rec)
            rec = entry_rec or {}
            db.execute(
                'UPDATE trade_journal SET entry_reason=?,exit_reason=?,alpaca_entry_order_id=COALESCE(alpaca_entry_order_id,?),'
                'entry_signal=COALESCE(?,entry_signal),entry_sma_short=COALESCE(?,entry_sma_short),'
                'entry_sma_long=COALESCE(?,entry_sma_long),entry_adx=COALESCE(?,entry_adx),'
                'entry_atr=COALESCE(?,entry_atr),updated_at=? WHERE id=?',
                (entry_reason, exit_reason, buy_id, rec.get('signal'), rec.get('sma_short'), rec.get('sma_long'),
                 rec.get('adx'), rec.get('atr'), now(), row['id']))
        return len(pending)

def rebuild_from_history():
 """Backfill the actual realised_trades schema without assuming legacy column names."""
 ensure_schema();created=0
 with connect() as db:
  columns={r['name'] for r in db.execute('PRAGMA table_info(realised_trades)')}
  required={'id','symbol','opened_at','closed_at','qty','buy_price','sell_price','realised_pnl','return_pct'}
  missing=required-columns
  if missing:raise RuntimeError(f"realised_trades schema missing required columns: {sorted(missing)}")
  sql='INSERT OR IGNORE INTO trade_journal(correlation_id,symbol,side,status,entry_time,entry_action,entry_qty,entry_price,entry_reason,alpaca_entry_order_id,exit_time,exit_action,exit_qty,exit_price,exit_reason,alpaca_exit_order_id,realised_pnl,return_pct,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)'
  for r in db.execute('SELECT id,symbol,opened_at,closed_at,qty,buy_price,sell_price,realised_pnl,return_pct,sell_order_id FROM realised_trades ORDER BY closed_at,id'):
   corr=f"legacy-realised-{r['id']}";qty=float(r['qty'] or 0);entry=float(r['buy_price'] or 0);exitp=float(r['sell_price'] or 0);pnl=float(r['realised_pnl'] or 0);pct=float(r['return_pct'] or 0)
   values=(corr,r['symbol'],'long','closed',r['opened_at'] or r['closed_at'],'BUY',qty,entry,'Historical realised long trade',None,r['closed_at'],'SELL',qty,exitp,'Historical realised close',r['sell_order_id'],pnl,pct,r['opened_at'] or r['closed_at'],now())
   created+=db.execute(sql,values).rowcount
# Reason repair is a convenience: if it ever fails (unexpected data), log it and carry on
 # rather than taking the Trade Journal page down with it.
 try:
  _enrich_legacy_rows()
 except Exception as exc:
  try:
   from database import event
   event('warning','journal_reason_repair_failed',f'{type(exc).__name__}: {exc}')
  except Exception:
   pass
 return created

def payload(symbol=None,side=None,status=None):
 ensure_schema();rebuild_from_history();where=[];p=[]
 for col,val in [('symbol',symbol),('side',side),('status',status)]:
  if val:where.append(col+'=?');p.append(val.upper() if col=='symbol' else val.lower())
 clause=(' WHERE '+' AND '.join(where)) if where else ''
 trades=_rows('SELECT * FROM trade_journal'+clause+' ORDER BY entry_time DESC',p)
 closed=[x for x in trades if x['status']=='closed'];wins=[x for x in closed if float(x['realised_pnl'] or 0)>0];losses=[x for x in closed if float(x['realised_pnl'] or 0)<0]
 gp=sum(float(x['realised_pnl']) for x in wins);gl=abs(sum(float(x['realised_pnl']) for x in losses));total=sum(float(x['realised_pnl'] or 0) for x in closed)
 summary={'trades':len(closed),'open':sum(x['status']=='open' for x in trades),'wins':len(wins),'losses':len(losses),'win_rate':len(wins)/len(closed)*100 if closed else 0,'realised_pnl':total,'average_pnl':total/len(closed) if closed else 0,'profit_factor':gp/gl if gl else (None if not gp else gp),'largest_win':max([float(x['realised_pnl']) for x in wins],default=0),'largest_loss':min([float(x['realised_pnl']) for x in losses],default=0)}
 return {'summary':summary,'trades':trades}

def export(fmt='csv'):
 data=payload()['trades']
 if fmt=='json':return json.dumps(data,indent=2), 'application/json','trade-journal.json'
 out=io.StringIO();fields=list(data[0]) if data else ['id','symbol','side','status','entry_time','exit_time','realised_pnl'];w=csv.DictWriter(out,fieldnames=fields);w.writeheader();w.writerows(data)
 return out.getvalue(),'text/csv','trade-journal.csv'
ensure_schema()

def lifecycle_payload():
 """Operational timeline from decisions, orders, current positions, journal and exceptions."""
 ensure_schema();rebuild_from_history();events=[]
 with connect() as db:
  tables={r['name'] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
  if 'orders' in tables:
   cols={r['name'] for r in db.execute('PRAGMA table_info(orders)')}
   for r in db.execute('SELECT * FROM orders ORDER BY id DESC LIMIT 1000'):
    d=dict(r);status=str(d.get('status') or 'recorded').lower();action=str(d.get('action') or d.get('side') or '').upper();events.append({'time':d.get('timestamp') or d.get('submitted_at') or d.get('created_at'),'category':'exception' if status in {'rejected','cancelled','failed','error'} else 'order','event':'Order '+status,'status':status,'symbol':d.get('symbol'),'side':'short' if action=='SELL' else 'long','intended_qty':d.get('qty'),'submitted_qty':d.get('qty'),'filled_qty':d.get('filled_qty'),'expected_price':d.get('price'),'fill_price':d.get('filled_avg_price'),'reason':d.get('reason'),'alpaca_order_id':d.get('alpaca_order_id') or d.get('order_id'),'correlation_id':d.get('client_order_id') or f"order-{d.get('id')}"})
  if 'position_snapshots' in tables:
   latest={}
   for r in db.execute('SELECT * FROM position_snapshots ORDER BY id DESC'):
    d=dict(r);latest.setdefault(d['symbol'],d)
   for d in latest.values():
    qty=float(d.get('qty') or 0)
    if qty:
     events.append({'time':d.get('timestamp'),'category':'position','event':'Open position','status':'open','symbol':d['symbol'],'side':str(d.get('position_side') or ('short' if float(d.get('signed_qty') if d.get('signed_qty') is not None else qty)<0 else 'long')).lower(),'intended_qty':abs(qty),'submitted_qty':None,'filled_qty':abs(qty),'expected_price':d.get('entry_price'),'fill_price':d.get('current_price'),'reason':'Current broker position snapshot','alpaca_order_id':None,'correlation_id':f"position-{d['symbol']}"})
  for r in db.execute('SELECT * FROM trade_journal ORDER BY entry_time DESC'):
   d=dict(r);events.append({'time':d['entry_time'],'category':'completed' if d['status']=='closed' else 'position','event':'Trade completed' if d['status']=='closed' else 'Journal position opened','status':d['status'],'symbol':d['symbol'],'side':d['side'],'intended_qty':d['entry_qty'],'submitted_qty':d['entry_qty'],'filled_qty':d['exit_qty'] if d['status']=='closed' else d['entry_qty'],'expected_price':d['entry_price'],'fill_price':d['exit_price'],'reason':d['exit_reason'] or d['entry_reason'],'alpaca_order_id':d['alpaca_exit_order_id'] or d['alpaca_entry_order_id'],'correlation_id':d['correlation_id']})
 events.sort(key=lambda x:x.get('time') or '',reverse=True)
 counts={k:sum(e['category']==k for e in events) for k in ('decision','order','position','completed','exception')}
 return {'counts':counts,'events':events}
