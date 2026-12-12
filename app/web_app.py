"""V16 consolidated Flask API and single-page web application."""
import hmac
import net_timeouts  # noqa: F401  (time limit on every Alpaca call)
import os
from datetime import datetime,timedelta,timezone
from pathlib import Path
from flask import Flask,Response,jsonify,redirect,request,send_file,send_from_directory
from werkzeug.security import check_password_hash
from alpaca.data.historical import StockHistoricalDataClient
from alpaca.data.requests import StockBarsRequest
from alpaca.data.timeframe import TimeFrame
from database import DB_PATH,connect,get_credential,get_setting,get_symbol_strategy,set_symbol_strategy
from analytics import summary
from backtest_web import run as run_web_backtest
from short_shadow import analyse as analyse_short_shadow,history as short_shadow_history
from investigation_v2167 import run as run_investigation
from short_operations import disable_new_shorts,cover_short,cover_all_shorts
from reliability import reconciliation_summary,entries_allowed,acknowledge_issue,validate_position_integrity,latest_local_positions
from trade_journal import payload as journal_payload,export as journal_export,rebuild_from_history,lifecycle_payload
from operational_control import run_reconciliation,rebuild_positions,stale_orders,cancel_stale_order,history as operational_history,refresh_orders,refresh_positions,revalidate_readiness,acknowledge_warning,history_page
from service_lifecycle import status_payload as service_lifecycle_status
import config
from overview import payload as overview_payload
from admin import *
BASE_PATH=os.getenv('DASHBOARD_BASE_PATH','/alpaca').rstrip('/');STATIC_DIR=Path(__file__).parent/'web';app=Flask(__name__,static_folder=None)

# --- Authentication ---------------------------------------------------
# Every route in this app (dashboard, all /api/* endpoints including the
# admin/credential/short-selling/service-restart ones) requires HTTP Basic
# Auth. Credentials are set during install (or via set_dashboard_password.py)
# and stored the same way the Alpaca keys already are — as a row in the
# credentials table — but the password itself is stored as a salted hash,
# never in plaintext, and compared with werkzeug's constant-time check.
#
# This fails CLOSED: if no dashboard username/password has been configured
# yet, every request is rejected rather than allowed through. A previous
# version of this app had no authentication at all on any route, including
# ones that can replace your Alpaca API credentials or restart the service
# as root — do not remove or bypass this check.
def _auth_ok():
    stored_user=get_credential('dashboard_username')
    stored_hash=get_credential('dashboard_password_hash')
    if not stored_user or not stored_hash:
        return False
    auth=request.authorization
    if not auth or not auth.username or auth.password is None:
        return False
    user_ok=hmac.compare_digest(auth.username, stored_user)
    pass_ok=check_password_hash(stored_hash, auth.password)
    return user_ok and pass_ok

_UNAUTHENTICATED_PATHS = {BASE_PATH + '/api/health'}  # minimal info, used by validate_install.sh and monitoring

@app.before_request
def _require_auth():
    if request.path in _UNAUTHENTICATED_PATHS:
        return
    if not _auth_ok():
        return Response(
            'Authentication required.',
            401,
            {'WWW-Authenticate': 'Basic realm="Kestrel"'},
        )
# ------------------------------------------------------------------------
def rows(sql,p=()):
 with connect() as db:return [dict(r) for r in db.execute(sql,p)]
def latest(table):return {r['symbol']:r for r in rows(f'SELECT p.* FROM {table} p JOIN (SELECT symbol,MAX(id) id FROM {table} GROUP BY symbol)x ON p.id=x.id')}
def classify_order(order, evidence=''):
    side=str(order.get('side') or '').upper()
    text=' '.join(str(x or '').lower() for x in (order.get('position_effect'),order.get('reason'),evidence))
    if any(k in text for k in ('open-short','open_short','loss_trigger=','loss trigger=')) and side=='SELL': return 'OPEN SHORT'
    if any(k in text for k in ('cover-short','cover_short','bullish-trend-cover','short-pool-loss-trigger','cover paper short')) and side=='BUY': return 'COVER SHORT'
    if any(k in text for k in ('close-long','stop-loss','manual-close','manual-partial-close')) and side=='SELL': return 'CLOSE LONG'
    if any(k in text for k in ('open-long','pool=')) and side=='BUY': return 'OPEN LONG'
    return 'OPEN LONG' if side=='BUY' else ('CLOSE LONG' if side=='SELL' else side or 'ORDER')
def classified_orders(symbol=None,limit=200):
    params=[]; where=''
    if symbol: where=' WHERE symbol=?';params.append(symbol.upper())
    orders=rows(f'SELECT * FROM orders{where} ORDER BY id DESC LIMIT {int(limit)}',params)
    evidence={}
    for t in rows('SELECT alpaca_order_id,reason FROM trades WHERE alpaca_order_id IS NOT NULL ORDER BY id DESC'):
        evidence.setdefault(str(t['alpaca_order_id']),t.get('reason') or '')
    reliability={}
    try:
        for r in rows('SELECT alpaca_order_id,reason FROM reliable_orders WHERE alpaca_order_id IS NOT NULL ORDER BY id DESC'):
            reliability.setdefault(str(r['alpaca_order_id']),r.get('reason') or '')
    except Exception: pass
    # Use explicit evidence first. For active SELL orders created before authoritative
    # intent was stored, use current position state and per-symbol short permission.
    latest_positions=latest('position_snapshots')
    short_permissions={r['symbol']:bool(r['short_enabled']) for r in rows('SELECT symbol,short_enabled FROM symbols')}
    terminal={'filled','cancelled','canceled','rejected','expired'}
    for order in orders:
        oid=str(order.get('alpaca_order_id') or '')
        joined=' '.join((evidence.get(oid,''),reliability.get(oid,'')))
        effect=classify_order(order,joined)
        side=str(order.get('side') or '').upper()
        status=str(order.get('status') or '').lower()
        symbol=str(order.get('symbol') or '').upper()
        explicit=' '.join(str(x or '').lower() for x in (order.get('position_effect'),order.get('reason'),joined))
        # The position-state guess is only for LIVE orders with no recorded intent.
        # A finished order, or one with any logged reason (e.g. 'strategy'), keeps
        # the label from classify_order(): today's position says nothing about what
        # a fill meant when it happened (a long closed by the strategy leaves the
        # symbol flat, which used to be misread as 'OPEN SHORT').
        has_evidence=bool(joined.strip() or str(order.get('reason') or '').strip() or str(order.get('position_effect') or '').strip())
        if side=='SELL' and status not in terminal and not has_evidence and not any(k in explicit for k in ('close-long','stop-loss','manual-close','manual-partial-close')):
            pos=latest_positions.get(symbol) or {}; qty=float(pos.get('signed_qty') if pos.get('signed_qty') is not None else (-abs(float(pos.get('qty') or 0)) if pos.get('position_side')=='short' else float(pos.get('qty') or 0)))
            if qty < 0 or (qty == 0 and short_permissions.get(symbol,False)): effect='OPEN SHORT'
        order['position_effect']=effect
    return orders

def dashboard_data():
 settings={r['key']:r['value'] for r in rows('SELECT key,value FROM settings')};symbols=rows('SELECT * FROM symbols ORDER BY symbol');pos=latest('position_snapshots');ind=latest('indicator_snapshots');eq=rows('SELECT * FROM equity_snapshots ORDER BY id DESC LIMIT 1');eq=eq[0] if eq else {};pool=float(settings.get('trading_pool_size',0) or 0) or float(eq.get('equity') or 0);items=[]
 for s in symbols:
  p=pos.get(s['symbol'],{});i=ind.get(s['symbol'],{});qty=abs(float(p.get('qty') or 0)); signed=float(p.get('signed_qty') if p.get('signed_qty') is not None else (-qty if p.get('position_side')=='short' else qty)); p['qty']=qty; p['signed_qty']=signed; p['side']=p.get('position_side') or ('short' if signed<0 else ('long' if qty else 'flat')); entry=float(p.get('entry_price') or 0);price=float(p.get('current_price') or 0);used=abs(float(p.get('market_value') or 0));raw=p.get('unrealized_pl');pnl=float(raw) if raw is not None else ((price-entry)*qty if qty and entry else 0)
  items.append({**s,'position':p,'indicator':i,'used':used,'open_pnl':pnl,'open_pnl_pct':pnl/(abs(entry*qty))*100 if entry and qty else 0,'unlimited':float(s['pool_limit'])==0})
 managed=sum(x['used'] for x in items if x['enabled']);realised=rows('SELECT * FROM realised_trades ORDER BY closed_at DESC LIMIT 500')
 return {'generated_at':datetime.now(timezone.utc).isoformat(),'overview':{'equity':float(eq.get('equity') or 0),'cash':float(eq.get('cash') or 0),'buying_power':float(eq.get('buying_power') or 0),'global_pool':pool,'managed':managed,'available':max(pool-managed,0),'open_pnl':sum(x['open_pnl'] for x in items),'positions':sum(bool(float(x['position'].get('qty') or 0)) for x in items),'pool_usage_pct':managed/pool*100 if pool else 0},'symbols':items,'equity_history':rows('SELECT * FROM equity_snapshots ORDER BY id DESC LIMIT 1000')[::-1],'orders':classified_orders(limit=200),'trades':rows('SELECT * FROM trades ORDER BY id DESC LIMIT 200'),'realised':realised[:200],'analytics':summary(realised),'cycles':rows('SELECT * FROM bot_cycles ORDER BY id DESC LIMIT 200'),'events':rows('SELECT * FROM service_events ORDER BY id DESC LIMIT 100'),'deleted_symbols':rows('SELECT * FROM deleted_symbols ORDER BY id DESC LIMIT 100')}
@app.after_request
def no_cache(r):r.headers['Cache-Control']='no-store' if 'json' in (r.content_type or '') else 'no-cache';return r
@app.get(BASE_PATH or '/')
def root():return redirect(BASE_PATH+'/',308)
@app.get(BASE_PATH+'/assets/<path:name>')
def assets(name):return send_from_directory(STATIC_DIR,name)
@app.get(BASE_PATH+'/api/dashboard')
def api_dashboard():return jsonify(dashboard_data())
@app.get(BASE_PATH+'/api/symbol/<symbol>')
def api_symbol(symbol):
 symbol=symbol.upper();d=dashboard_data();item=next((x for x in d['symbols'] if x['symbol']==symbol),None)
 if not item:return jsonify({'error':'Unknown symbol'}),404
 return jsonify({'summary':item,'strategy':get_symbol_strategy(symbol),'positions':rows('SELECT * FROM position_snapshots WHERE symbol=? ORDER BY id DESC LIMIT 500',(symbol,))[::-1],'indicators':rows('SELECT * FROM indicator_snapshots WHERE symbol=? ORDER BY id DESC LIMIT 500',(symbol,))[::-1],'orders':classified_orders(symbol,100),'trades':rows('SELECT * FROM trades WHERE symbol=? ORDER BY id DESC LIMIT 100',(symbol,)),'realised':rows('SELECT * FROM realised_trades WHERE symbol=? ORDER BY closed_at DESC LIMIT 100',(symbol,))})
@app.get(BASE_PATH+'/api/market/<symbol>/<period>')
def api_market(symbol,period):
 days={'1m':31,'3m':93,'6m':186,'1y':366}.get(period,93);client=StockHistoricalDataClient(config.ALPACA_API_KEY,config.ALPACA_SECRET_KEY);df=client.get_stock_bars(StockBarsRequest(symbol_or_symbols=symbol.upper(),timeframe=TimeFrame.Day,start=datetime.now(timezone.utc)-timedelta(days=days))).df
 if getattr(df.index,'nlevels',1)>1:df=df.xs(symbol.upper(),level=0)
 return jsonify({'bars':[{'time':int(t.timestamp()),'open':float(r.open),'high':float(r.high),'low':float(r.low),'close':float(r.close),'volume':float(r.volume)} for t,r in df.iterrows()]})
@app.get(BASE_PATH+'/api/trade-journal/lifecycle')
def api_trade_journal_lifecycle():
 try:return jsonify(lifecycle_payload())
 except Exception as e:return jsonify({'error':str(e)}),400
@app.get(BASE_PATH+'/api/trade-journal')
def api_trade_journal():
 try:return jsonify(journal_payload(request.args.get('symbol'),request.args.get('side'),request.args.get('status')))
 except Exception as e:return jsonify({'error':str(e)}),400
@app.get(BASE_PATH+'/api/trade-journal/export/<fmt>')
def api_trade_journal_export(fmt):
 if fmt not in {'csv','json'}:return jsonify({'error':'Format must be csv or json'}),400
 content,mimetype,name=journal_export(fmt)
 from flask import Response
 return Response(content,mimetype=mimetype,headers={'Content-Disposition':f'attachment; filename={name}'})
@app.get(BASE_PATH+'/api/reliability')
def api_reliability():
 try:result=reconciliation_summary();result['entries_allowed']=entries_allowed();return jsonify(result)
 except Exception as e:return jsonify({'error':str(e)}),400
@app.post(BASE_PATH+'/api/reliability/issues/<int:issue_id>/acknowledge')
def api_reliability_acknowledge(issue_id):
 try:return jsonify(acknowledge_issue,validate_position_integrity,latest_local_positions(issue_id))
 except Exception as e:return jsonify({'error':str(e)}),400
@app.get(BASE_PATH+'/api/reliability/position-integrity')
def api_position_integrity():
 try:return jsonify(validate_position_integrity(latest_local_positions(),repair=False))
 except Exception as e:return jsonify({'error':str(e)}),400

@app.get(BASE_PATH+'/api/operations')
def api_operations():
    try:
        from executor import Executor
        executor=Executor();threshold=request.args.get('threshold',get_setting('stale_order_threshold_minutes',30,int))
        # The stale-order check needs Alpaca. If Alpaca can't be reached, still return the rest so
        # the System page loads, and say what couldn't be checked.
        try:stale,stale_error=stale_orders(executor,threshold),None
        except Exception as exc:stale,stale_error=[],f'Could not reach Alpaca to check for stale orders: {exc}'
        return jsonify({'stale':stale,'stale_error':stale_error,'history':history_page(request.args.get('page',1),request.args.get('page_size',25),request.args.get('action'),request.args.get('result')),'paper_trading':get_setting('paper_trading',False,bool)})
    except Exception as exc:return jsonify({'error':str(exc)}),400

@app.post(BASE_PATH+'/api/operations/refresh-orders')
def api_operations_refresh_orders():
    try:
        from executor import Executor
        return jsonify(refresh_orders(Executor(),request.remote_addr))
    except Exception as exc:return jsonify({'error':str(exc)}),400
@app.post(BASE_PATH+'/api/operations/refresh-positions')
def api_operations_refresh_positions():
    try:
        from executor import Executor
        return jsonify(refresh_positions(Executor(),request.remote_addr))
    except Exception as exc:return jsonify({'error':str(exc)}),400
@app.post(BASE_PATH+'/api/operations/revalidate')
def api_operations_revalidate():
    try:
        from executor import Executor
        return jsonify(revalidate_readiness(Executor(),request.remote_addr))
    except Exception as exc:return jsonify({'error':str(exc)}),400
@app.post(BASE_PATH+'/api/operations/issues/<int:issue_id>/acknowledge')
def api_operations_acknowledge(issue_id):
    try:return jsonify(acknowledge_warning(issue_id,request.remote_addr))
    except Exception as exc:return jsonify({'error':str(exc)}),400

@app.post(BASE_PATH+'/api/operations/reconcile')
def api_operations_reconcile():
    try:
        from executor import Executor
        return jsonify(run_reconciliation(Executor(),request.remote_addr))
    except Exception as exc:return jsonify({'error':str(exc)}),400
@app.post(BASE_PATH+'/api/operations/rebuild-positions')
def api_operations_rebuild():
    body=request.get_json() or {}
    if body.get('confirmation')!='REBUILD PAPER POSITIONS':return jsonify({'error':'Confirmation phrase required'}),400
    try:
        from executor import Executor
        return jsonify(rebuild_positions(Executor(),request.remote_addr))
    except Exception as exc:return jsonify({'error':str(exc)}),400
@app.post(BASE_PATH+'/api/operations/cancel-stale/<order_id>')
def api_operations_cancel(order_id):
    body=request.get_json() or {}
    try:
        from executor import Executor
        return jsonify(cancel_stale_order(Executor(),order_id,body.get('confirmation'),request.remote_addr))
    except Exception as exc:return jsonify({'error':str(exc)}),400

@app.get(BASE_PATH+'/api/system')
def api_system():
 with connect() as db:integrity=db.execute('PRAGMA quick_check').fetchone()[0];counts={t:db.execute(f'SELECT COUNT(*) FROM {t}').fetchone()[0] for t in ['orders','trades','equity_snapshots','position_snapshots','indicator_snapshots','realised_trades','bot_cycles']}
 return jsonify({'integrity':integrity,'database':str(DB_PATH),'database_size':DB_PATH.stat().st_size,'counts':counts,'cycles':rows('SELECT * FROM bot_cycles ORDER BY id DESC LIMIT 50'),'events':rows('SELECT * FROM service_events ORDER BY id DESC LIMIT 100'),'service_lifecycle':service_lifecycle_status()})
@app.get(BASE_PATH+'/api/admin/pool-capacity')
def api_pool_capacity():
 try:return jsonify(pool_capacity(request.args.get('symbol')))
 except Exception as e:return jsonify({'error':str(e)}),400
@app.get(BASE_PATH+'/api/admin/settings')
def api_settings():return jsonify(settings_payload())
@app.put(BASE_PATH+'/api/admin/settings')
def api_settings_save():
 try:return jsonify({'changes':apply_settings((request.get_json() or {}).get('settings',{}),request.remote_addr)})
 except Exception as e:return jsonify({'error':str(e)}),400
@app.put(BASE_PATH+'/api/admin/settings/short-execution')
def api_short_execution_save():
 b=request.get_json() or {}
 if not isinstance(b.get('enabled'),bool):return jsonify({'error':'enabled must be a Boolean'}),400
 try:
  apply_settings({'short_execution_enabled':b['enabled']},request.remote_addr)
  saved=get_setting('short_execution_enabled',not b['enabled'],bool)
  if saved is not b['enabled']:raise RuntimeError('Database read-back did not match the requested value')
  return jsonify({'short_execution_enabled':saved})
 except Exception as e:return jsonify({'error':str(e)}),400
def _crypto_rejection(symbol):
 # Alpaca crypto pairs are always written as "BTC/USD" (base/quote). A "/"
 # never appears in a US equity ticker, so this is a reliable, cheap check.
 # This app only supports equities: data_feed.py imports StockHistoricalDataClient,
 # not the separate CryptoHistoricalDataClient crypto bars require, so even
 # if a crypto symbol got past this check and was added, the trading loop
 # would fail to fetch price data for it on every single cycle. Reject it
 # here instead, with an honest message, rather than let it fail silently
 # and repeatedly deeper in the system.
 if '/' in symbol:
  return {'valid':False,'error':f'{symbol} looks like a crypto pair — this app only supports US equities (no crypto market-data client is configured).'}
 return None

@app.get(BASE_PATH+'/api/admin/assets/<path:symbol>')
def api_asset(symbol):
 # <path:symbol>, not the default <symbol>, specifically so a symbol
 # containing "/" (e.g. a crypto pair like "BTC/USD") actually reaches
 # this route at all. The default converter silently refuses to match
 # anything with a "/" in it, so a request like .../assets/BTC%2FUSD was
 # falling through to the SPA catch-all route instead (which returns the
 # app's HTML shell with a 200 status) rather than ever reaching this
 # function — that's what caused "Expected JSON ... received 200".
 rejection=_crypto_rejection(symbol)
 if rejection:return jsonify(rejection),400
 try:return jsonify(lookup_asset(symbol))
 except Exception as e:return jsonify({'valid':False,'error':str(e)}),404
@app.post(BASE_PATH+'/api/admin/symbols')
def api_symbols():
 b=request.get_json() or {};action=b.get('action');symbol=str(b.get('symbol') or '').strip().upper()
 if action=='add':
  rejection=_crypto_rejection(symbol)
  if rejection:return jsonify({**rejection,'symbol':symbol}),400
 try:
  saved=save_symbol(action,symbol,b.get('pool_limit',0),request.remote_addr)
  result={'symbol':saved}
  if action=='add':
   checks={};errors=[]
   try:checks['fractional']=refresh_fractional_eligibility(symbol,request.remote_addr)
   except Exception as exc:errors.append({'check':'fractional','error':str(exc)})
   try:checks['short']=refresh_short_eligibility(symbol,request.remote_addr)
   except Exception as exc:errors.append({'check':'short','error':str(exc)})
   result.update({'eligibility':checks,'eligibility_errors':errors,'message':f'{symbol} added; fractional and short eligibility checked' if not errors else f'{symbol} added; some eligibility checks failed'})
  return jsonify(result)
 except Exception as e:return jsonify({'error':str(e),'symbol':symbol}),400
@app.get(BASE_PATH+'/api/admin/advanced')
def api_advanced():
 try:state=control('status')
 except:state='unknown'
 try:logs=read_recent_logs(200)
 except Exception as e:logs=[str(e)]
 return jsonify({'credentials':credential_status(),'backups':backups(),'service':state,'logs':logs})
@app.post(BASE_PATH+'/api/admin/credentials/<action>')
def api_credentials(action):
 b=request.get_json() or {}
 try:
  if action=='test':return jsonify(test_credentials(b.get('api_key',''),b.get('secret_key','')))
  replace_credentials(b.get('api_key',''),b.get('secret_key',''),request.remote_addr);return jsonify({'ok':True})
 except Exception as e:return jsonify({'error':str(e)}),400
@app.post(BASE_PATH+'/api/admin/database/<action>')
def api_database(action):
 try:
  if action=='backup':return jsonify(backup())
  with connect() as db:return jsonify({'integrity':db.execute('PRAGMA integrity_check').fetchone()[0],'foreign_keys':len(list(db.execute('PRAGMA foreign_key_check')))})
 except Exception as e:return jsonify({'error':str(e)}),400
@app.get(BASE_PATH+'/api/admin/backups/<name>')
def api_backup(name):
 try:p=backup_path(name);return send_file(p,as_attachment=True,download_name=p.name)
 except Exception as e:return jsonify({'error':str(e)}),404
@app.post(BASE_PATH+'/api/admin/service/<action>')
def api_service(action):
 try:return jsonify({'status':control(action)})
 except Exception as e:return jsonify({'error':str(e)}),400
@app.get(BASE_PATH+'/api/admin/logs')
def api_logs():
 try:return jsonify({'lines':read_recent_logs(request.args.get('lines',200))})
 except Exception as e:return jsonify({'error':str(e)}),500
@app.post(BASE_PATH+'/api/admin/symbols/fractional/refresh')
def api_fractional_refresh_all():
 try:return jsonify(refresh_all_fractional_eligibility(request.remote_addr))
 except Exception as e:return jsonify({'error':str(e)}),400
@app.post(BASE_PATH+'/api/admin/symbols/<symbol>/fractional/refresh')
def api_fractional_refresh(symbol):
 try:return jsonify(refresh_fractional_eligibility(symbol,request.remote_addr))
 except Exception as e:return jsonify({'error':str(e)}),400
@app.put(BASE_PATH+'/api/admin/symbols/<symbol>/fractional')
def api_symbol_fractional(symbol):
 b=request.get_json() or {}
 try:return jsonify(set_fractional_trading(symbol,b.get('enabled') is True,request.remote_addr))
 except Exception as e:return jsonify({'error':str(e)}),400
@app.put(BASE_PATH+'/api/admin/symbols/<symbol>/pool')
def api_symbol_pool(symbol):
 b=request.get_json() or {}
 try:return jsonify(update_symbol_pool(symbol,b.get('pool_limit'),request.remote_addr))
 except Exception as e:return jsonify({'error':str(e)}),400
@app.delete(BASE_PATH+'/api/admin/symbols/<symbol>')
def api_symbol_delete(symbol):
 b=request.get_json(silent=True) or {}
 try:return jsonify(delete_symbol(symbol,b.get('reason','Removed through web administration'),request.remote_addr))
 except Exception as e:return jsonify({'error':str(e)}),400
@app.post(BASE_PATH+'/api/admin/deleted-symbols/<int:archive_id>/restore')
def api_symbol_restore(archive_id):
 b=request.get_json(silent=True) or {}
 try:return jsonify(restore_symbol(archive_id,b.get('pool_limit'),request.remote_addr))
 except Exception as e:return jsonify({'error':str(e)}),400
@app.get(BASE_PATH+'/api/admin/short/account')
def api_short_account():
 try:return jsonify(account_short_status())
 except Exception as e:return jsonify({'error':str(e)}),400
@app.post(BASE_PATH+'/api/admin/short/refresh')
def api_short_refresh_all():
 try:return jsonify(refresh_all_short_eligibility(request.remote_addr))
 except Exception as e:return jsonify({'error':str(e)}),400
@app.post(BASE_PATH+'/api/admin/symbols/<symbol>/short/refresh')
def api_short_refresh(symbol):
 try:return jsonify(refresh_short_eligibility(symbol,request.remote_addr))
 except Exception as e:return jsonify({'error':str(e)}),400
@app.put(BASE_PATH+'/api/admin/symbols/<symbol>/short')
def api_short_config(symbol):
 b=request.get_json() or {}
 try:return jsonify(configure_short(symbol,b.get('enabled') is True,b.get('pool_limit',0),b.get('loss_pct',0),b.get('minimum_price',5),request.remote_addr))
 except Exception as e:return jsonify({'error':str(e)}),400
@app.post(BASE_PATH+'/api/admin/short/emergency/disable')
def api_short_emergency_disable():
 try:return jsonify(disable_new_shorts())
 except Exception as e:return jsonify({'error':str(e)}),400
@app.post(BASE_PATH+'/api/admin/short/emergency/cover/<symbol>')
def api_short_emergency_cover(symbol):
 b=request.get_json() or {}
 if b.get('confirmation') != 'COVER PAPER SHORT':return jsonify({'error':'Confirmation phrase required'}),400
 try:return jsonify(cover_short(symbol))
 except Exception as e:return jsonify({'error':str(e)}),400
@app.post(BASE_PATH+'/api/admin/short/emergency/cover-all')
def api_short_emergency_cover_all():
 b=request.get_json() or {}
 if b.get('confirmation') != 'COVER ALL PAPER SHORTS':return jsonify({'error':'Confirmation phrase required'}),400
 try:return jsonify({'results':cover_all_shorts()})
 except Exception as e:return jsonify({'error':str(e)}),400
@app.post(BASE_PATH+'/api/backtest')
def api_backtest():
 try:return jsonify(run_web_backtest(request.get_json() or {}))
 except ValueError as e:return jsonify({'error':str(e)}),400
 except RuntimeError as e:return jsonify({'error':str(e)}),409
 except Exception as e:return jsonify({'error':f'Backtest failed: {e}'}),500
@app.post(BASE_PATH+'/api/short-shadow/run')
def api_short_shadow_run():
 try:return jsonify({'mode':'SHADOW_ONLY','signals':analyse_short_shadow()})
 except Exception as e:return jsonify({'error':str(e)}),400
@app.get(BASE_PATH+'/api/short-shadow/history')
def api_short_shadow_history():return jsonify({'mode':'SHADOW_ONLY','signals':short_shadow_history(request.args.get('limit',100))})
@app.post(BASE_PATH+'/api/investigation')
def api_investigation():
 try:return jsonify(run_investigation(request.get_json() or {}))
 except ValueError as e:return jsonify({'error':str(e)}),400
 except Exception as e:return jsonify({'error':f'Investigation failed: {e}'}),500

@app.get(BASE_PATH+'/api/investigation/symbol-search')
def api_investigation_symbol_search():
    q=str(request.args.get('q') or '').strip().upper();configured={x['symbol']:x for x in rows('SELECT symbol,enabled FROM symbols ORDER BY symbol')}
    if not q:return jsonify({'results':[{'symbol':s,'name':'Configured symbol','exchange':'','configured':True} for s in configured][:50]})
    try:
        from alpaca.trading.client import TradingClient
        assets=TradingClient(config.ALPACA_API_KEY,config.ALPACA_SECRET_KEY,paper=True).get_all_assets();results=[]
        for asset in assets:
            symbol=str(getattr(asset,'symbol','') or '').upper();name=str(getattr(asset,'name','') or '')
            if q not in symbol and q.lower() not in name.lower():continue
            if not bool(getattr(asset,'tradable',False)):continue
            status=str(getattr(getattr(asset,'status',''),'value',getattr(asset,'status',''))).lower()
            if status and status!='active':continue
            results.append({'symbol':symbol,'name':name,'exchange':str(getattr(getattr(asset,'exchange',''),'value',getattr(asset,'exchange',''))),'configured':symbol in configured})
        results.sort(key=lambda x:(0 if x['symbol']==q else 1,0 if x['configured'] else 1,len(x['symbol']),x['symbol']))
        return jsonify({'results':results[:50]})
    except Exception as exc:return jsonify({'results':[{'symbol':x,'name':'Configured symbol','exchange':'','configured':True} for x in configured if q in x],'warning':str(exc)})

@app.post(BASE_PATH+'/api/investigation/apply')
def api_investigation_apply():
    import json
    body=request.get_json() or {};symbol=str(body.get('symbol') or '').strip().upper()
    try:
        if not symbol:raise ValueError('Symbol is required')
        with connect() as db:exists=db.execute('SELECT 1 FROM symbols WHERE symbol=?',(symbol,)).fetchone()
        added=False
        if not exists:
            lookup_asset(symbol);save_symbol('add',symbol,0,request.remote_addr);refresh_fractional_eligibility(symbol,request.remote_addr);refresh_short_eligibility(symbol,request.remote_addr);added=True
        previous=get_symbol_strategy(symbol);saved=set_symbol_strategy(symbol,True,body.get('short_window'),body.get('long_window'),body.get('adx_threshold'),body.get('atr_stop_multiplier'))
        with connect() as db:
            db.execute("INSERT INTO investigation_applications(applied_at,symbol,days,capital,short_window,long_window,adx_threshold,atr_stop_multiplier,long_return_pct,short_return_pct,previous_json,applied_json) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",(datetime.now(timezone.utc).isoformat(),symbol,int(body.get('days',365)),float(body.get('capital',10000)),int(body['short_window']),int(body['long_window']),float(body['adx_threshold']),float(body['atr_stop_multiplier']),body.get('long_return_pct'),body.get('short_return_pct'),json.dumps(previous),json.dumps(saved)))
        return jsonify({'symbol':symbol,'added':added,'strategy':saved,'message':f'{symbol} added and override enabled' if added else f'{symbol} override enabled'})
    except Exception as exc:return jsonify({'error':str(exc)}),400

@app.get(BASE_PATH+'/api/health')
def health():return jsonify({'ok':True,'database':str(DB_PATH)})
@app.get(BASE_PATH+'/')
@app.get(BASE_PATH+'/<path:path>')
def spa(path=''):return send_from_directory(STATIC_DIR,'index.html')
# Switchable strategies (strategy_library.py)
@app.get(BASE_PATH+'/api/overview')
def api_overview():
    try:return jsonify(overview_payload())
    except Exception as e:return jsonify({'error':str(e)}),500

@app.get(BASE_PATH+'/api/strategies')
def api_strategies():
    try:return jsonify(strategy_payload())
    except Exception as e:return jsonify({'error':str(e)}),400

@app.put(BASE_PATH+'/api/strategies/global')
def api_strategies_global():
    body=request.get_json() or {}
    try:return jsonify({'global':apply_global_strategy(str(body.get('strategy') or ''),request.remote_addr)})
    except Exception as e:return jsonify({'error':str(e)}),400

@app.put(BASE_PATH+'/api/strategies/symbol/<symbol>')
def api_strategies_symbol(symbol):
    body=request.get_json() or {}
    key=body.get('strategy')
    if key is not None and not isinstance(key,str):return jsonify({'error':'strategy must be a strategy key or null'}),400
    try:return jsonify(apply_symbol_strategy(symbol,key or None,request.remote_addr))
    except Exception as e:return jsonify({'error':str(e)}),400

# V21.6.4 symbol strategy override API
@app.get(BASE_PATH+'/api/symbol/<symbol>/strategy')
def api_symbol_strategy(symbol):
    try:return jsonify(get_symbol_strategy(symbol))
    except Exception as e:return jsonify({'error':str(e)}),400

@app.put(BASE_PATH+'/api/symbol/<symbol>/strategy')
def api_symbol_strategy_save(symbol):
    body=request.get_json() or {}
    try:
        return jsonify(set_symbol_strategy(
            symbol, body.get('override_enabled') is True, body.get('short_window'),
            body.get('long_window'), body.get('adx_threshold'), body.get('atr_stop_multiplier')))
    except Exception as e:return jsonify({'error':str(e)}),400

