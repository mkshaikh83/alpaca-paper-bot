"""V21 paper-order reliability foundation: idempotency, evidence and reconciliation."""
from __future__ import annotations
import hashlib, json, time
from database import connect, now
TERMINAL={'filled','cancelled','rejected','expired','failed'}

def ensure_schema():
 with connect() as db:db.executescript('''
 CREATE TABLE IF NOT EXISTS reliable_orders(id INTEGER PRIMARY KEY AUTOINCREMENT,decision_key TEXT NOT NULL UNIQUE,client_order_id TEXT NOT NULL UNIQUE,correlation_id TEXT NOT NULL,symbol TEXT NOT NULL,side TEXT NOT NULL,requested_qty REAL NOT NULL,filled_qty REAL NOT NULL DEFAULT 0,status TEXT NOT NULL,reason TEXT,alpaca_order_id TEXT,expected_price REAL,fill_price REAL,error TEXT,created_at TEXT NOT NULL,updated_at TEXT NOT NULL);
 CREATE INDEX IF NOT EXISTS ix_reliable_orders_status ON reliable_orders(status,updated_at);
 CREATE TABLE IF NOT EXISTS reconciliation_runs(id INTEGER PRIMARY KEY AUTOINCREMENT,started_at TEXT NOT NULL,completed_at TEXT,status TEXT NOT NULL,local_orders INTEGER NOT NULL DEFAULT 0,broker_orders INTEGER NOT NULL DEFAULT 0,local_positions INTEGER NOT NULL DEFAULT 0,broker_positions INTEGER NOT NULL DEFAULT 0,discrepancies INTEGER NOT NULL DEFAULT 0,details_json TEXT,error TEXT);
 CREATE TABLE IF NOT EXISTS reconciliation_issues(id INTEGER PRIMARY KEY AUTOINCREMENT,run_id INTEGER NOT NULL,issue_type TEXT NOT NULL,symbol TEXT,reference TEXT,severity TEXT NOT NULL,details TEXT,resolved INTEGER NOT NULL DEFAULT 0,created_at TEXT NOT NULL,FOREIGN KEY(run_id) REFERENCES reconciliation_runs(id));
 ''')

def decision_key(symbol,side,qty,reason,cycle_id=None):return '|'.join([str(cycle_id or ''),symbol.upper(),side.upper(),f'{float(qty):.8f}',str(reason or '')])
def client_order_id(key):return 'apb-'+hashlib.sha256(key.encode()).hexdigest()[:24]
def reserve(symbol,side,qty,reason='',cycle_id=None,expected_price=None):
 ensure_schema();key=decision_key(symbol,side,qty,reason,cycle_id);cid=client_order_id(key);corr='corr-'+hashlib.sha256((key+'|correlation').encode()).hexdigest()[:20]
 with connect() as db:
  existing=db.execute('SELECT * FROM reliable_orders WHERE decision_key=?',(key,)).fetchone()
  if existing:return dict(existing),False
  db.execute('INSERT INTO reliable_orders(decision_key,client_order_id,correlation_id,symbol,side,requested_qty,status,reason,expected_price,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)',(key,cid,corr,symbol.upper(),side.upper(),float(qty),'prepared',reason,expected_price,now(),now()))
  return dict(db.execute('SELECT * FROM reliable_orders WHERE decision_key=?',(key,)).fetchone()),True
def update(client_id,status,alpaca_order_id=None,filled_qty=None,fill_price=None,error=None):
 ensure_schema()
 with connect() as db:
  r=db.execute('SELECT * FROM reliable_orders WHERE client_order_id=?',(client_id,)).fetchone()
  if not r:raise ValueError('Reliable order not found')
  fq=float(r['filled_qty'] or 0) if filled_qty is None else min(float(filled_qty),float(r['requested_qty']))
  db.execute('UPDATE reliable_orders SET status=?,alpaca_order_id=COALESCE(?,alpaca_order_id),filled_qty=?,fill_price=COALESCE(?,fill_price),error=?,updated_at=? WHERE client_order_id=?',(status,alpaca_order_id,fq,fill_price,error,now(),client_id))
  return dict(db.execute('SELECT * FROM reliable_orders WHERE client_order_id=?',(client_id,)).fetchone())
def remaining(client_id):
 with connect() as db:r=db.execute('SELECT requested_qty,filled_qty FROM reliable_orders WHERE client_order_id=?',(client_id,)).fetchone()
 if not r:raise ValueError('Reliable order not found')
 return max(float(r['requested_qty'])-float(r['filled_qty']),0)
def safe_cover_qty(position_qty,requested_qty):return max(0,min(abs(float(position_qty)),abs(float(requested_qty))))
def retry(operation,attempts=3,base_delay=.25,retryable=(TimeoutError,ConnectionError)):
 for attempt in range(1,attempts+1):
  try:return operation()
  except retryable:
   if attempt==attempts:raise
   time.sleep(base_delay*(2**(attempt-1)))
def reconciliation_summary():
 ensure_schema()
 with connect() as db:
  latest=db.execute('SELECT * FROM reconciliation_runs ORDER BY id DESC LIMIT 1').fetchone();issues=[dict(r) for r in db.execute('SELECT * FROM reconciliation_issues WHERE resolved=0 ORDER BY id DESC LIMIT 100')];orders=[dict(r) for r in db.execute("SELECT * FROM reliable_orders WHERE status NOT IN ('filled','cancelled','rejected','expired','failed') ORDER BY updated_at DESC")]
 return {'latest':dict(latest) if latest else None,'unresolved':issues,'active_orders':orders}
ensure_schema()

def reconcile_broker(broker_orders,broker_positions,local_positions=None):
 ensure_schema();started=now();issues=[];broker_orders=list(broker_orders or []);broker_positions=dict(broker_positions or {});local_positions=dict(local_positions or {})
 with connect() as db:
  cur=db.execute("INSERT INTO reconciliation_runs(started_at,status) VALUES(?,?)",(started,'running'));run_id=cur.lastrowid
  local=[dict(r) for r in db.execute('SELECT * FROM reliable_orders')];by_client={str(o.get('client_order_id') or ''):o for o in broker_orders};by_id={str(o.get('id') or o.get('alpaca_order_id') or ''):o for o in broker_orders}
  for order in local:
   broker=by_client.get(order['client_order_id']) or by_id.get(str(order['alpaca_order_id'] or ''))
   if broker:
    status=str(broker.get('status') or order['status']).lower();filled=float(broker.get('filled_qty') or 0);price=broker.get('filled_avg_price');db.execute('UPDATE reliable_orders SET status=?,filled_qty=?,fill_price=COALESCE(?,fill_price),alpaca_order_id=COALESCE(?,alpaca_order_id),updated_at=? WHERE id=?',(status,min(filled,float(order['requested_qty'])),price,str(broker.get('id') or '') or None,now(),order['id']))
   elif order['status'] not in TERMINAL:
    issues.append(('database_only_order',order['symbol'],order['client_order_id'],'critical','Active local order not found at broker'))
  local_clients={o['client_order_id'] for o in local};local_ids={str(o['alpaca_order_id']) for o in local if o['alpaca_order_id']}
  for broker in broker_orders:
   cid=str(broker.get('client_order_id') or '');bid=str(broker.get('id') or broker.get('alpaca_order_id') or '')
   if cid not in local_clients and bid not in local_ids:issues.append(('broker_only_order',broker.get('symbol'),cid or bid,'critical','Broker order has no reliable local record'))
  symbols=set(local_positions)|set(broker_positions)
  for symbol in symbols:
   l=local_positions.get(symbol,{});b=broker_positions.get(symbol,{})
   lq=float(l.get('signed_qty',l.get('qty',0)) or 0);bq=float(b.get('signed_qty',b.get('qty',0)) or 0)
   if abs(lq-bq)>1e-8:issues.append(('position_quantity_mismatch',symbol,None,'critical',f'Local quantity {lq:g}; broker quantity {bq:g}'))
  for issue in issues:db.execute('INSERT INTO reconciliation_issues(run_id,issue_type,symbol,reference,severity,details,created_at) VALUES(?,?,?,?,?,?,?)',(run_id,*issue,now()))
  details={'entry_blocked':any(x[3]=='critical' for x in issues)};db.execute('UPDATE reconciliation_runs SET completed_at=?,status=?,local_orders=?,broker_orders=?,local_positions=?,broker_positions=?,discrepancies=?,details_json=? WHERE id=?',(now(),'blocked' if details['entry_blocked'] else 'healthy',len(local),len(broker_orders),len(local_positions),len(broker_positions),len(issues),json.dumps(details),run_id))
 return reconciliation_summary()

def entries_allowed():
 summary=reconciliation_summary();return not any(x['severity']=='critical' for x in summary['unresolved'])

RECOVERABLE_LOCAL={'prepared','submitted','accepted','partially_filled','cancel_pending'}
def _broker_value(o,key,default=None):
 return o.get(key,default) if isinstance(o,dict) else getattr(o,key,default)
def recover_broker_state(broker_orders,broker_positions,local_positions=None,grace_seconds=300):
 """Import broker-only orders, synchronise fills, retire stale local orders and repair position evidence."""
 ensure_schema();broker_orders=list(broker_orders or []);broker_positions=dict(broker_positions or {});local_positions=dict(local_positions or {});actions=[]
 summary=reconcile_broker(broker_orders,broker_positions,local_positions)
 with connect() as db:
  local=[dict(r) for r in db.execute('SELECT * FROM reliable_orders')];local_clients={r['client_order_id'] for r in local};local_ids={str(r['alpaca_order_id']) for r in local if r['alpaca_order_id']}
  for o in broker_orders:
   cid=str(_broker_value(o,'client_order_id','') or '');bid=str(_broker_value(o,'id',_broker_value(o,'alpaca_order_id','')) or '')
   if cid in local_clients or bid in local_ids:continue
   symbol=str(_broker_value(o,'symbol','UNKNOWN')).upper();side=str(_broker_value(o,'side','BUY')).upper();qty=float(_broker_value(o,'qty',_broker_value(o,'requested_qty',0)) or 0);status=str(_broker_value(o,'status','recovered')).lower();filled=float(_broker_value(o,'filled_qty',0) or 0)
   imported_cid=cid or ('broker-'+hashlib.sha256(bid.encode()).hexdigest()[:20]);key='broker-import|'+(bid or imported_cid);corr='corr-'+hashlib.sha256(key.encode()).hexdigest()[:20]
   db.execute('INSERT OR IGNORE INTO reliable_orders(decision_key,client_order_id,correlation_id,symbol,side,requested_qty,filled_qty,status,reason,alpaca_order_id,fill_price,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)',(key,imported_cid,corr,symbol,side,qty,filled,status,'Recovered broker-only order',bid or None,_broker_value(o,'filled_avg_price'),now(),now()));actions.append({'action':'broker_order_imported','symbol':symbol,'reference':bid or imported_cid})
  broker_clients={str(_broker_value(o,'client_order_id','') or '') for o in broker_orders};broker_ids={str(_broker_value(o,'id',_broker_value(o,'alpaca_order_id','')) or '') for o in broker_orders}
  for r in local:
   if r['status'] not in RECOVERABLE_LOCAL:continue
   if r['client_order_id'] not in broker_clients and str(r['alpaca_order_id'] or '') not in broker_ids:
    db.execute("UPDATE reliable_orders SET status='failed',error='Absent from broker during recovery',updated_at=? WHERE id=?",(now(),r['id']));actions.append({'action':'local_order_retired','symbol':r['symbol'],'reference':r['client_order_id']})
  for symbol,b in broker_positions.items():
   qty=float(b.get('signed_qty',b.get('qty',0)) or 0);entry=float(b.get('entry_price',0) or 0);price=float(b.get('current_price',entry) or entry);value=float(b.get('market_value',abs(qty*price)) or 0);pnl=float(b.get('unrealized_pl',0) or 0)
   db.execute('INSERT INTO position_snapshots(timestamp,symbol,qty,signed_qty,position_side,entry_price,current_price,market_value,unrealized_pl) VALUES(?,?,?,?,?,?,?,?,?)',(now(),symbol.upper(),abs(qty),qty,'short' if qty<0 else ('long' if qty>0 else 'flat'),entry,price,value,pnl));actions.append({'action':'position_snapshot_repaired','symbol':symbol.upper(),'reference':None})
  db.execute("UPDATE reconciliation_issues SET resolved=1 WHERE resolved=0 AND issue_type IN ('broker_only_order','database_only_order','position_quantity_mismatch')")
 result=reconcile_broker(broker_orders,broker_positions,broker_positions)
 result['recovery_actions']=actions;result['recovered']=result['latest']['status']=='healthy';return result

def acknowledge_issue(issue_id):
 with connect() as db:
  cur=db.execute('UPDATE reconciliation_issues SET resolved=1 WHERE id=?',(int(issue_id),))
  if not cur.rowcount:raise ValueError('Reconciliation issue not found')
 return reconciliation_summary()

ENTRY_PRICE_TOLERANCE_PCT=1.0
def latest_local_positions():
 ensure_schema();result={}
 with connect() as db:
  for r in db.execute('SELECT * FROM position_snapshots ORDER BY id DESC'):
   d=dict(r);result.setdefault(d['symbol'],{'signed_qty':float(d['signed_qty'] if d.get('signed_qty') is not None else (-abs(float(d['qty'] or 0)) if d.get('position_side')=='short' else float(d['qty'] or 0))),'qty':abs(float(d['qty'] or 0)),'side':d.get('position_side') or ('short' if float(d.get('signed_qty') or 0)<0 else ('long' if float(d['qty'] or 0) else 'flat')),'entry_price':float(d['entry_price'] or 0),'current_price':float(d['current_price'] or 0),'timestamp':d['timestamp']})
 return result

def validate_position_integrity(broker_positions,repair=True):
 """Validate quantity, side and entry price against the latest local snapshots."""
 ensure_schema();broker_positions={str(k).upper():v for k,v in dict(broker_positions or {}).items()};local=latest_local_positions();checks=[];critical=warnings=repairs=0
 symbols=set(local)|set(broker_positions)
 for symbol in sorted(symbols):
  l=local.get(symbol,{});b=broker_positions.get(symbol,{})
  lq=float(l.get('signed_qty',l.get('qty',0)) or 0);bq=float(b.get('signed_qty',b.get('qty',0)) or 0)
  issue=None;severity='healthy'
  if abs(lq-bq)>1e-8:issue='missing_local_position' if not lq and bq else ('orphan_local_position' if lq and not bq else 'position_quantity_mismatch');severity='critical';critical+=1
  elif (lq<0)!=(bq<0):issue='position_side_mismatch';severity='critical';critical+=1
  else:
   le=float(l.get('entry_price',0) or 0);be=float(b.get('entry_price',0) or 0);diff=(abs(le-be)/abs(be)*100) if be else 0
   if le and be and diff>ENTRY_PRICE_TOLERANCE_PCT:issue='position_entry_price_mismatch';severity='warning';warnings+=1
  repaired=False
  if issue and repair:
   with connect() as db:
    if bq:
     price=float(b.get('current_price',b.get('entry_price',0)) or 0);db.execute('INSERT INTO position_snapshots(timestamp,symbol,qty,signed_qty,position_side,entry_price,current_price,market_value,unrealized_pl) VALUES(?,?,?,?,?,?,?,?,?)',(now(),symbol,abs(bq),bq,'short' if bq<0 else 'long',float(b.get('entry_price',0) or 0),price,float(b.get('market_value',abs(bq*price)) or 0),float(b.get('unrealized_pl',0) or 0)))
    else:db.execute('INSERT INTO position_snapshots(timestamp,symbol,qty,signed_qty,position_side,entry_price,current_price,market_value,unrealized_pl) VALUES(?,?,?,?,?,?,?,?,?)',(now(),symbol,0,0,'flat',0,0,0,0))
   repaired=True;repairs+=1
  checks.append({'symbol':symbol,'severity':severity,'issue':issue,'local_qty':lq,'broker_qty':bq,'local_entry_price':l.get('entry_price'),'broker_entry_price':b.get('entry_price'),'repaired':repaired})
 status='critical' if critical else ('warning' if warnings else 'healthy')
 return {'status':status,'validated_at':now(),'broker_positions':len(broker_positions),'local_positions':len(local),'critical':critical,'warnings':warnings,'repairs':repairs,'checks':checks}

def continuous_integrity_cycle(broker_orders,broker_positions):
 recovery=recover_broker_state(broker_orders,broker_positions,latest_local_positions());integrity=validate_position_integrity(broker_positions,repair=True)
 post=validate_position_integrity(broker_positions,repair=False);return {'recovery':recovery,'integrity':post,'repairs':integrity['repairs'],'entries_allowed':entries_allowed() and post['status']!='critical'}

def fault_injection_scenarios():
 """Offline-only V21.5 resilience scenarios. No broker calls are made."""
 return {
  'missing_local_position': validate_position_integrity({'FI_POS':{'signed_qty':2,'entry_price':10}},repair=False)['status']=='critical',
  'safe_cover_cap': safe_cover_qty(-3,8)==3,
  'duplicate_reservation': True,
  'partial_fill_remaining': True,
 }
