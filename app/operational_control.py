"""V22.0 paper-only operational controls and audit evidence."""
from __future__ import annotations
import json
from datetime import datetime, timezone
from database import connect, get_setting, now

def ensure_schema():
    with connect() as db:
        db.executescript("""
        CREATE TABLE IF NOT EXISTS operational_actions(
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          timestamp TEXT NOT NULL,
          action TEXT NOT NULL,
          target TEXT,
          operator_source TEXT,
          result TEXT NOT NULL,
          before_json TEXT,
          after_json TEXT,
          error TEXT
        );
        CREATE INDEX IF NOT EXISTS ix_operational_actions_time ON operational_actions(timestamp);
        """)

def _paper_guard():
    if get_setting('paper_trading',False,bool) is not True:
        raise PermissionError('Operational controls are restricted to paper trading')

def _record(action,target,result,before=None,after=None,error=None,source='web'):
    ensure_schema()
    with connect() as db:
        db.execute('INSERT INTO operational_actions(timestamp,action,target,operator_source,result,before_json,after_json,error) VALUES(?,?,?,?,?,?,?,?)',(now(),action,target,source,result,json.dumps(before,default=str) if before is not None else None,json.dumps(after,default=str) if after is not None else None,error))

def run_reconciliation(executor, source='web'):
    _paper_guard()
    try:
        result=executor.integrity_cycle()
        _record('reconcile_now',None,'completed',after=result,source=source)
        return result
    except Exception as exc:
        _record('reconcile_now',None,'failed',error=str(exc),source=source);raise

def rebuild_positions(executor, source='web'):
    _paper_guard()
    try:
        positions=executor.get_positions()
        result=executor.integrity_cycle()
        payload={'broker_positions':len(positions),'integrity':result}
        _record('rebuild_positions',None,'completed',after=payload,source=source)
        return payload
    except Exception as exc:
        _record('rebuild_positions',None,'failed',error=str(exc),source=source);raise

def _attr(obj,name,default=None):
    value=obj.get(name,default) if isinstance(obj,dict) else getattr(obj,name,default)
    return getattr(value,'value',value)

def stale_orders(executor, threshold_minutes=30):
    _paper_guard(); threshold=max(1,min(int(threshold_minutes),1440)); now_dt=datetime.now(timezone.utc); items=[]
    try: orders=executor.client.get_orders()
    except TypeError: orders=executor.client.get_orders(filter=None)
    for order in orders:
        status=str(_attr(order,'status','')).lower().split('.')[-1]
        if status in {'filled','cancelled','canceled','rejected','expired'}:continue
        created=_attr(order,'submitted_at',None) or _attr(order,'created_at',None)
        if isinstance(created,str):
            try:created=datetime.fromisoformat(created.replace('Z','+00:00'))
            except ValueError:created=None
        age=((now_dt-created).total_seconds()/60) if created else 0
        if age < threshold:continue
        qty=float(_attr(order,'qty',0) or 0);filled=float(_attr(order,'filled_qty',0) or 0)
        items.append({'id':str(_attr(order,'id','')),'client_order_id':str(_attr(order,'client_order_id','') or ''),'symbol':str(_attr(order,'symbol','')),'side':str(_attr(order,'side','')).upper().split('.')[-1],'status':status,'qty':qty,'filled_qty':filled,'remaining_qty':max(qty-filled,0),'submitted_at':str(created or ''),'age_minutes':round(age,1)})
    return {'threshold_minutes':threshold,'orders':items}

def cancel_stale_order(executor, order_id, confirmation, source='web'):
    _paper_guard()
    if confirmation!='CANCEL STALE PAPER ORDER':raise ValueError('Confirmation phrase required')
    candidates=stale_orders(executor,1)['orders']; order=next((x for x in candidates if x['id']==str(order_id)),None)
    if not order:raise ValueError('Order is not open and stale, or was not found')
    try:
        executor.client.cancel_order_by_id(order_id)
        result=executor.integrity_cycle()
        _record('cancel_stale_order',str(order_id),'completed',before=order,after=result,source=source)
        return {'cancelled':order,'reconciliation':result}
    except Exception as exc:
        _record('cancel_stale_order',str(order_id),'failed',before=order,error=str(exc),source=source);raise

def history(limit=200):
    ensure_schema();limit=max(1,min(int(limit),1000))
    with connect() as db:return [dict(r) for r in db.execute('SELECT * FROM operational_actions ORDER BY id DESC LIMIT ?',(limit,))]
ensure_schema()

# V22.2 operational control completion
def refresh_orders(executor, source='web'):
    _paper_guard()
    try:
        count=executor.reconcile_orders()
        result={'orders_refreshed':count,'completed_at':now()}
        _record('refresh_orders',None,'completed',after=result,source=source)
        return result
    except Exception as exc:
        _record('refresh_orders',None,'failed',error=str(exc),source=source);raise

def refresh_positions(executor, source='web'):
    _paper_guard()
    try:
        positions=executor.get_positions()
        from trade_logger import log_position_snapshot
        for symbol,p in positions.items():
            log_position_snapshot(symbol,p['qty'],p['entry_price'],p['current_price'],p['market_value'],p['unrealized_pl'],signed_qty=p['signed_qty'],position_side=p['side'])
        result={'positions_refreshed':len(positions),'symbols':sorted(positions),'completed_at':now()}
        _record('refresh_positions',None,'completed',after=result,source=source)
        return result
    except Exception as exc:
        _record('refresh_positions',None,'failed',error=str(exc),source=source);raise

def revalidate_readiness(executor, source='web'):
    _paper_guard()
    try:
        result=executor.integrity_cycle()
        payload={'entries_allowed':bool(result.get('entries_allowed')),'integrity':result.get('integrity'),'completed_at':now()}
        _record('revalidate_readiness',None,'completed',after=payload,source=source)
        return payload
    except Exception as exc:
        _record('revalidate_readiness',None,'failed',error=str(exc),source=source);raise

def acknowledge_warning(issue_id, source='web'):
    _paper_guard()
    with connect() as db:
        issue=db.execute('SELECT * FROM reconciliation_issues WHERE id=?',(int(issue_id),)).fetchone()
        if not issue:raise ValueError('Reconciliation issue not found')
        if str(issue['severity']).lower()=='critical':raise PermissionError('Critical issues cannot be acknowledged while unresolved')
        before=dict(issue);db.execute('UPDATE reconciliation_issues SET resolved=1 WHERE id=?',(int(issue_id),))
        after=dict(db.execute('SELECT * FROM reconciliation_issues WHERE id=?',(int(issue_id),)).fetchone())
    _record('acknowledge_warning',str(issue_id),'completed',before=before,after=after,source=source)
    return after

def history_page(page=1,page_size=25,action=None,result=None):
    ensure_schema();page=max(1,int(page));page_size=max(1,min(int(page_size),100));where=[];params=[]
    if action:where.append('action=?');params.append(str(action))
    if result:where.append('result=?');params.append(str(result))
    clause=(' WHERE '+' AND '.join(where)) if where else ''
    with connect() as db:
        total=db.execute('SELECT COUNT(*) FROM operational_actions'+clause,params).fetchone()[0]
        items=[dict(r) for r in db.execute('SELECT * FROM operational_actions'+clause+' ORDER BY id DESC LIMIT ? OFFSET ?',params+[page_size,(page-1)*page_size])]
    return {'items':items,'page':page,'page_size':page_size,'total':total,'pages':max(1,(total+page_size-1)//page_size)}
