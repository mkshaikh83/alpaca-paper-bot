"""V16 validated administration and maintenance helpers."""
import os, re, sqlite3, subprocess
from pathlib import Path
from database import DB_PATH, connect, now
LOGS_DIR = Path(os.getenv("ALPACA_LOGS_DIR", DB_PATH.parent.parent / "logs"))
SETTINGS={
'bot_interval':('Processing interval','int',30,86400,900,'Seconds between bot cycles.'),
'short_window':('Short SMA window','int',2,500,20,'Bars used for the short moving average.'),
'long_window':('Long SMA window','int',3,1000,50,'Bars used for the long moving average; must exceed short SMA.'),
'adx_period':('ADX period','int',2,100,14,'Bars used to calculate Average Directional Index.'),
'adx_threshold':('ADX threshold','float',0,100,25,'Minimum trend strength required for a crossover trade.'),
'atr_stop_multiplier':('ATR stop multiplier','float',0.1,20,2.5,'ATR multiplier used for the volatility stop.'),
'max_position_pct':('Maximum position percentage','float',0.01,1,1,'Fraction of available symbol budget used by one order.'),
'trading_pool_size':('Global trading pool','float',0,1e9,10000,'Maximum managed value; zero uses account equity.'),
'short_execution_enabled':('Enable paper short execution','bool',None,None,False,'Master switch; V20.3 is hard-locked to paper trading.'),
'max_open_short_positions':('Maximum open short positions','int',1,20,2,'Maximum simultaneous paper short positions.'),
'reentry_requires_fresh_signal':('Fresh signal after a stop','bool',None,None,True,'On: after a stop-loss, the symbol is only bought again once its BUY signal has switched off and back on.'),
'protect_signal_exit_at_loss':('Strategy exits only at a profit','bool',None,None,True,'On: a strategy SELL is held while the position is at a loss and the protective stops decide.'),
'min_exit_profit_pct':('Minimum profit for a strategy exit (%)','float',0,100,0,'Gain over entry a strategy SELL needs when the loss guard is on (0 = break-even).'),
'max_loss_pct':('Maximum loss stop (%)','float',0,90,10,'Sell if the price falls this % below entry, even if the ATR stop is wider. 0 turns it off.'),
'trailing_atr_mult':('Trailing stop (ATRs)','float',0,20,0,'Sell if the price falls this many entry-ATRs below its high since entry. 0 turns it off.'),
'donchian_entry_days':('Donchian: entry channel (days)','int',5,250,20,'Donchian strategy: buy on a close above the highest high of this many previous days.'),
'donchian_exit_days':('Donchian: exit channel (days)','int',2,250,10,'Donchian strategy: sell on a close below the lowest low of this many previous days.'),
'rsi_period':('RSI pullback: RSI period','int',2,50,2,'RSI pullback strategy: bars in the RSI.'),
'rsi_entry_below':('RSI pullback: buy below','float',1,50,10,'RSI pullback strategy: buy when RSI is below this value.'),
'rsi_trend_sma':('RSI pullback: trend SMA (days)','int',20,400,200,'RSI pullback strategy: only buy while the close is above this SMA.'),
'rsi_exit_sma':('RSI pullback: exit SMA (days)','int',2,50,5,'RSI pullback strategy: sell on a close above this SMA.'),
'macd_fast':('MACD fast EMA','int',2,100,12,'MACD strategy: fast EMA length.'),
'macd_slow':('MACD slow EMA','int',3,300,26,'MACD strategy: slow EMA length; must exceed the fast EMA.'),
'macd_signal':('MACD signal EMA','int',2,100,9,'MACD strategy: signal-line EMA length.')}
def ensure_schema():
 with connect() as db:db.execute("CREATE TABLE IF NOT EXISTS configuration_audit(id INTEGER PRIMARY KEY AUTOINCREMENT,timestamp TEXT NOT NULL,source TEXT NOT NULL,client_ip TEXT,action TEXT NOT NULL,setting_key TEXT,old_value TEXT,new_value TEXT,result TEXT NOT NULL,message TEXT)")
def audit(ip,action,key=None,old=None,new=None,result='success',message=''):
 with connect() as db:db.execute('INSERT INTO configuration_audit(timestamp,source,client_ip,action,setting_key,old_value,new_value,result,message) VALUES(?,?,?,?,?,?,?,?,?)',(now(),'web-admin',ip,action,key,None if old is None else str(old),None if new is None else str(new),result,message))
def settings_payload():
 with connect() as db:
  current={r['key']:r['value'] for r in db.execute('SELECT key,value FROM settings')}
  symbols=[dict(r) for r in db.execute('SELECT symbol,enabled,pool_limit,fractionable,fractional_enabled,shortable,borrow_status,short_enabled,short_pool_limit,short_loss_pct,minimum_short_price,short_eligibility_checked_at,updated_at FROM symbols ORDER BY symbol')]
  history=[dict(r) for r in db.execute('SELECT * FROM configuration_audit ORDER BY id DESC LIMIT 100')]
 return {'settings':[{'key':k,'label':m[0],'type':m[1],'min':m[2],'max':m[3],'default':m[4],'description':m[5],'value':current.get(k,str(m[4]))} for k,m in SETTINGS.items()],'symbols':symbols,'audit':history}
def apply_settings(changes,ip):
 with connect() as db:old={r['key']:r['value'] for r in db.execute('SELECT key,value FROM settings')}
 values={}
 for k,v in changes.items():
  if k not in SETTINGS:raise ValueError('Unsupported setting: '+k)
  m=SETTINGS[k]
  try:
   if m[1]=='bool':
    if isinstance(v,bool): value=v
    elif str(v).strip().lower() in {'1','true','yes','on'}: value=True
    elif str(v).strip().lower() in {'0','false','no','off'}: value=False
    else: raise ValueError(m[0]+' must be 0 or 1')
   else: value=int(v) if m[1]=='int' else float(v)
  except (TypeError,ValueError) as exc:
   if m[1]=='bool': raise ValueError(m[0]+' must be 0 or 1') from exc
   raise ValueError(m[0]+' must be numeric') from exc
  if m[2] is not None and value<m[2]:raise ValueError(f'{m[0]} must be at least {m[2]}')
  if m[3] is not None and value>m[3]:raise ValueError(f'{m[0]} must be no more than {m[3]}')
  values[k]=value
 short=float(values.get('short_window',old.get('short_window',20)));long=float(values.get('long_window',old.get('long_window',50)))
 if short>=long:raise ValueError('Short SMA must be less than long SMA')
 fast=float(values.get('macd_fast',old.get('macd_fast',12)));slow=float(values.get('macd_slow',old.get('macd_slow',26)))
 if fast>=slow:raise ValueError('MACD fast EMA must be less than MACD slow EMA')
 if 'trading_pool_size' in values:enforce_pool_capacity(global_pool=values['trading_pool_size'])
 with connect() as db:
  for k,v in values.items():
   db.execute('UPDATE settings SET value=?,value_type=?,description=?,updated_at=? WHERE key=?',(('true' if v else 'false') if SETTINGS[k][1]=='bool' else str(v),SETTINGS[k][1],SETTINGS[k][5],now(),k))
   db.execute('INSERT INTO configuration_audit(timestamp,source,client_ip,action,setting_key,old_value,new_value,result,message) VALUES(?,?,?,?,?,?,?,?,?)',(now(),'web-admin',ip,'setting-change',k,old.get(k),str(v),'success',''))
 return values
def lookup_asset(symbol):
 from alpaca.trading.client import TradingClient
 symbol=str(symbol or '').strip().upper()
 if not re.fullmatch(r'[A-Z][A-Z0-9.\-]{0,14}',symbol):raise ValueError('Invalid symbol format')
 with connect() as db:c={r['key']:r['value'] for r in db.execute('SELECT key,value FROM credentials')}
 try:a=TradingClient(c.get('alpaca_api_key'),c.get('alpaca_secret_key'),paper=True).get_asset(symbol)
 except Exception as e:raise ValueError(symbol+' was not found in Alpaca') from e
 def val(x):return x.value if hasattr(x,'value') else str(x or '')
 result={'symbol':a.symbol,'name':a.name,'exchange':val(a.exchange),'asset_class':val(a.asset_class),'status':val(a.status),'tradable':bool(a.tradable),'shortable':bool(a.shortable),'fractionable':bool(a.fractionable),'min_order_size':float(a.min_order_size) if getattr(a,'min_order_size',None) is not None else None,'min_trade_increment':float(a.min_trade_increment) if getattr(a,'min_trade_increment',None) is not None else None}
 result['valid']=result['status'].lower()=='active' and result['tradable'] and result['asset_class'].lower()=='us_equity'
 return result
def save_symbol(action,symbol,pool,ip):
 symbol=str(symbol).upper();pool=float(pool or 0)
 if action in {'add','update','enable'}:enforce_pool_capacity(symbol,proposed_pool=pool,proposed_enabled=True)
 if action in {'add','update','enable'}:
  asset=lookup_asset(symbol)
  if not asset['valid']:raise ValueError('Asset is not an active tradable US equity')
 with connect() as db:
  old=db.execute('SELECT enabled,pool_limit FROM symbols WHERE symbol=?',(symbol,)).fetchone()
  if action in {'add','update'}:db.execute('INSERT INTO symbols(symbol,enabled,pool_limit,fractionable,fractional_enabled,updated_at) VALUES(?,?,?,?,?,?) ON CONFLICT(symbol) DO UPDATE SET enabled=1,pool_limit=excluded.pool_limit,fractionable=excluded.fractionable,fractional_enabled=CASE WHEN excluded.fractionable=1 THEN symbols.fractional_enabled ELSE 0 END,updated_at=excluded.updated_at',(symbol,1,pool,1 if asset['fractionable'] else 0,0,now()))
  elif action in {'enable','disable'}:db.execute('UPDATE symbols SET enabled=?,updated_at=? WHERE symbol=?',(1 if action=='enable' else 0,now(),symbol))
  else:raise ValueError('Unsupported symbol action')
  db.execute('INSERT INTO configuration_audit(timestamp,source,client_ip,action,setting_key,old_value,new_value,result,message) VALUES(?,?,?,?,?,?,?,?,?)',(now(),'web-admin',ip,'symbol-'+action,symbol,str(dict(old)) if old else None,str({'pool':pool}),'success',''))
 return symbol
def credential_status():
 with connect() as db:d={r['key']:r['updated_at'] for r in db.execute('SELECT key,updated_at FROM credentials')}
 return {'api_key_configured':'alpaca_api_key' in d,'secret_key_configured':'alpaca_secret_key' in d}
def replace_credentials(key,secret,ip):
 key=str(key or '').strip();secret=str(secret or '').strip()
 if not key and not secret:raise ValueError('Enter at least one credential')
 with connect() as db:
  if key:db.execute("INSERT INTO credentials VALUES('alpaca_api_key',?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at",(key,now()))
  if secret:db.execute("INSERT INTO credentials VALUES('alpaca_secret_key',?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at",(secret,now()))
 audit(ip,'credentials-replaced','alpaca',None,'REDACTED')
def test_credentials(key='',secret=''):
 from alpaca.trading.client import TradingClient
 with connect() as db:d={r['key']:r['value'] for r in db.execute('SELECT key,value FROM credentials')}
 a=TradingClient(key or d.get('alpaca_api_key'),secret or d.get('alpaca_secret_key'),paper=True).get_account()
 return {'ok':True,'status':str(a.status),'account_suffix':str(a.account_number)[-4:],'equity':float(a.equity),'buying_power':float(a.buying_power)}
def backup():
 target=DB_PATH.parent/'backups'/f"alpaca-{now().replace(':','').replace('+','_')}.db";target.parent.mkdir(parents=True,exist_ok=True)
 with connect() as source,sqlite3.connect(target) as dest:source.backup(dest)
 return {'name':target.name,'size':target.stat().st_size}
def backups():
 root=DB_PATH.parent/'backups';root.mkdir(parents=True,exist_ok=True)
 return [{'name':p.name,'size':p.stat().st_size} for p in sorted(root.glob('alpaca-*.db'),key=lambda x:x.stat().st_mtime,reverse=True)]
def backup_path(name):
 if not re.fullmatch(r'alpaca-[A-Za-z0-9_+\-.]+\.db',name):raise ValueError('Invalid backup')
 p=(DB_PATH.parent/'backups'/name).resolve()
 if p.parent!=(DB_PATH.parent/'backups').resolve() or not p.is_file():raise ValueError('Backup not found')
 return p
def control(action,*args):
 # Only 'restart' and 'status' are permitted here — these are the only two
 # actions both /etc/sudoers.d/alpaca-paper-bot-web and alpaca-bot-control
 # itself actually support. An earlier version of this function was also
 # called with a 'logs' action, which was never added to either of those —
 # sudo denies it outright as a policy violation (not a NoNewPrivileges
 # issue), which is where "sudo: I'm sorry alpaca, I'm afraid I can't do
 # that" comes from. Fetching logs doesn't need sudo in the first place —
 # see read_recent_logs() below, which reads the log files directly.
 if action not in ('restart','status'):
  raise ValueError(f"control() only supports 'restart' or 'status', got {action!r}")
 cmd=['/usr/bin/sudo','/usr/local/sbin/alpaca-bot-control',action,*map(str,args)];r=subprocess.run(cmd,text=True,capture_output=True)
 if r.returncode and action!='status':raise RuntimeError(r.stderr.strip() or 'Command failed')
 return r.stdout.strip() or 'inactive'
def read_recent_logs(n_lines=200, include_stderr=True):
 """
 Reads the last n_lines from the bot's log file(s) directly. No privilege
 escalation needed: alpaca-paper-bot.service and alpaca-dashboard.service
 both run as the same unprivileged 'alpaca' user, and that user already
 owns these files (see the systemd units' StandardOutput/StandardError
 and the logrotate config, all under LOGS_DIR).
 """
 n_lines=max(1,min(int(n_lines),1000))
 paths=[LOGS_DIR/'bot.log']
 if include_stderr:
  paths.append(LOGS_DIR/'bot-error.log')
 lines=[]
 for p in paths:
  if not p.is_file():
   continue
  try:
   with open(p,'r',errors='replace') as f:
    tail=f.readlines()[-n_lines:]
   lines.extend(f'[{p.name}] {line.rstrip()}' for line in tail)
  except OSError as e:
   lines.append(f'[{p.name}] ERROR reading log file: {e}')
 return lines[-n_lines:] if lines else ['(no log output yet)']
ensure_schema()

def pool_capacity(symbol=None, proposed_pool=None, proposed_enabled=None, global_pool=None):
 with connect() as db:
  configured={r['symbol']:dict(r) for r in db.execute('SELECT symbol,enabled,pool_limit FROM symbols')}
  settings={r['key']:r['value'] for r in db.execute('SELECT key,value FROM settings')}
 limit=float(settings.get('trading_pool_size',0) if global_pool is None else global_pool)
 if symbol and symbol in configured:
  if proposed_pool is not None: configured[symbol]['pool_limit']=float(proposed_pool)
  if proposed_enabled is not None: configured[symbol]['enabled']=1 if proposed_enabled else 0
 used=sum(float(x['pool_limit'] or 0) for x in configured.values() if x['enabled'] and float(x['pool_limit'] or 0)>0)
 available=max(limit-used,0) if limit>0 else None
 return {'global_pool':limit,'allocated_pool':used,'available_pool':available}

def enforce_pool_capacity(symbol=None, proposed_pool=None, proposed_enabled=None, global_pool=None):
 capacity=pool_capacity(symbol,proposed_pool,proposed_enabled,global_pool)
 if capacity['global_pool']>0 and capacity['allocated_pool']>capacity['global_pool']:
  raise ValueError(f"Capped symbol pools would total ${capacity['allocated_pool']:,.2f}, exceeding the global pool of ${capacity['global_pool']:,.2f}")
 return capacity

def update_symbol_pool(symbol, pool, ip):
 symbol=str(symbol or '').strip().upper()
 try:pool=float(pool)
 except (TypeError,ValueError):raise ValueError('Pool limit must be numeric')
 if pool<0:raise ValueError('Pool limit cannot be negative')
 capacity=enforce_pool_capacity(symbol,proposed_pool=pool)
 with connect() as db:
  row=db.execute('SELECT pool_limit FROM symbols WHERE symbol=?',(symbol,)).fetchone()
  if not row:raise ValueError('Configured symbol not found')
  old=float(row['pool_limit'])
  db.execute('UPDATE symbols SET pool_limit=?,updated_at=? WHERE symbol=?',(pool,now(),symbol))
  db.execute('INSERT INTO configuration_audit(timestamp,source,client_ip,action,setting_key,old_value,new_value,result,message) VALUES(?,?,?,?,?,?,?,?,?)',(now(),'web-admin',ip,'symbol-pool-change',symbol,str(old),str(pool),'success',''))
 return {'symbol':symbol,'pool_limit':pool,'previous_pool_limit':old,'capacity':capacity}


def delete_symbol(symbol, reason, ip):
 symbol=str(symbol or '').strip().upper();reason=str(reason or '').strip()
 with connect() as db:
  configured=db.execute('SELECT * FROM symbols WHERE symbol=?',(symbol,)).fetchone()
  if not configured:raise ValueError('Configured symbol not found')
  position=db.execute('SELECT * FROM position_snapshots WHERE symbol=? ORDER BY id DESC LIMIT 1',(symbol,)).fetchone()
  qty=float(position['qty'] or 0) if position else 0.0
  if qty!=0:raise ValueError(f'{symbol} has an open position of {qty:g} shares; close it before removal')
  pending=db.execute("SELECT COUNT(*) FROM orders WHERE symbol=? AND lower(status) IN ('new','accepted','pending_new','partially_filled','held','calculated','submitted')",(symbol,)).fetchone()[0]
  if pending:raise ValueError(f'{symbol} has {pending} pending order(s); resolve them before removal')
  stats=db.execute('SELECT MIN(timestamp) first_seen,MAX(timestamp) last_seen,MIN(current_price) lowest_price,MAX(current_price) highest_price FROM position_snapshots WHERE symbol=?',(symbol,)).fetchone()
  first=db.execute('SELECT current_price FROM position_snapshots WHERE symbol=? AND current_price IS NOT NULL ORDER BY id LIMIT 1',(symbol,)).fetchone()
  last=db.execute('SELECT current_price FROM position_snapshots WHERE symbol=? AND current_price IS NOT NULL ORDER BY id DESC LIMIT 1',(symbol,)).fetchone()
  first_price=float(first[0]) if first and first[0] is not None else None;last_price=float(last[0]) if last and last[0] is not None else None
  change=(last_price-first_price) if first_price is not None and last_price is not None else None
  change_pct=(change/first_price*100) if change is not None and first_price else None
  orders=db.execute('SELECT COUNT(*) FROM orders WHERE symbol=?',(symbol,)).fetchone()[0]
  trades=db.execute('SELECT COUNT(*) FROM trades WHERE symbol=?',(symbol,)).fetchone()[0]
  realised=float(db.execute('SELECT COALESCE(SUM(realised_pnl),0) FROM realised_trades WHERE symbol=?',(symbol,)).fetchone()[0] or 0)
  db.execute('''INSERT INTO deleted_symbols(symbol,deleted_at,deleted_by,pool_limit,first_seen,last_seen,first_price,last_price,price_change,price_change_pct,highest_price,lowest_price,orders_count,trades_count,realised_pnl,last_qty,last_entry_price,last_market_value,reason) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',(symbol,now(),ip,float(configured['pool_limit']),stats['first_seen'],stats['last_seen'],first_price,last_price,change,change_pct,stats['highest_price'],stats['lowest_price'],orders,trades,realised,qty,position['entry_price'] if position else None,float(position['market_value'] or 0) if position else 0,reason))
  archive_id=db.execute('SELECT last_insert_rowid()').fetchone()[0]
  db.execute('DELETE FROM symbols WHERE symbol=?',(symbol,))
  db.execute('INSERT INTO configuration_audit(timestamp,source,client_ip,action,setting_key,old_value,new_value,result,message) VALUES(?,?,?,?,?,?,?,?,?)',(now(),'web-admin',ip,'symbol-delete',symbol,str(dict(configured)),f'archive:{archive_id}','success',reason))
 return {'symbol':symbol,'archive_id':archive_id}


def restore_symbol(archive_id, pool, ip):
 try:archive_id=int(archive_id)
 except (TypeError,ValueError):raise ValueError('Invalid archive record')
 with connect() as db:archived=db.execute('SELECT * FROM deleted_symbols WHERE id=?',(archive_id,)).fetchone()
 if not archived:raise ValueError('Archived symbol not found')
 symbol=archived['symbol'];asset=lookup_asset(symbol)
 if not asset['valid']:raise ValueError('Symbol is no longer an active tradable US equity')
 pool=float(archived['pool_limit'] if pool is None else pool)
 with connect() as db:
  db.execute('INSERT INTO symbols(symbol,enabled,pool_limit,fractionable,fractional_enabled,updated_at) VALUES(?,?,?,?,?,?) ON CONFLICT(symbol) DO UPDATE SET enabled=1,pool_limit=excluded.pool_limit,fractionable=excluded.fractionable,fractional_enabled=0,updated_at=excluded.updated_at',(symbol,1,pool,1 if asset['fractionable'] else 0,0,now()))
  db.execute('DELETE FROM deleted_symbols WHERE id=?',(archive_id,))
  db.execute('INSERT INTO configuration_audit(timestamp,source,client_ip,action,setting_key,old_value,new_value,result,message) VALUES(?,?,?,?,?,?,?,?,?)',(now(),'web-admin',ip,'symbol-restore',symbol,f'archive:{archive_id}',str(pool),'success',''))
 return {'symbol':symbol,'pool_limit':pool}


def set_fractional_trading(symbol, enabled, ip):
 symbol=str(symbol or '').strip().upper();enabled=bool(enabled)
 asset=lookup_asset(symbol)
 if enabled and not asset['fractionable']:raise ValueError(f'{symbol} is not fractionable on Alpaca')
 with connect() as db:
  row=db.execute('SELECT fractionable,fractional_enabled FROM symbols WHERE symbol=?',(symbol,)).fetchone()
  if not row:raise ValueError('Configured symbol not found')
  old=bool(row['fractional_enabled'])
  db.execute('UPDATE symbols SET fractionable=?,fractional_enabled=?,updated_at=? WHERE symbol=?',(1 if asset['fractionable'] else 0,1 if enabled else 0,now(),symbol))
  db.execute('INSERT INTO configuration_audit(timestamp,source,client_ip,action,setting_key,old_value,new_value,result,message) VALUES(?,?,?,?,?,?,?,?,?)',(now(),'web-admin',ip,'fractional-trading-change',symbol,str(old),str(enabled),'success',f"Alpaca fractionable={asset['fractionable']}"))
 return {'symbol':symbol,'fractionable':asset['fractionable'],'fractional_enabled':enabled,'min_order_size':asset.get('min_order_size'),'min_trade_increment':asset.get('min_trade_increment')}

def refresh_fractional_eligibility(symbol, ip, preserve_enabled=True):
 symbol=str(symbol or '').strip().upper()
 asset=lookup_asset(symbol)
 with connect() as db:
  row=db.execute('SELECT fractionable,fractional_enabled FROM symbols WHERE symbol=?',(symbol,)).fetchone()
  if not row:raise ValueError('Configured symbol not found')
  old_fractionable=bool(row['fractionable']);old_enabled=bool(row['fractional_enabled'])
  eligible=bool(asset['fractionable'])
  enabled=old_enabled if preserve_enabled and eligible else False
  db.execute('UPDATE symbols SET fractionable=?,fractional_enabled=?,updated_at=? WHERE symbol=?',(1 if eligible else 0,1 if enabled else 0,now(),symbol))
  db.execute('INSERT INTO configuration_audit(timestamp,source,client_ip,action,setting_key,old_value,new_value,result,message) VALUES(?,?,?,?,?,?,?,?,?)',(now(),'web-admin',ip,'fractional-eligibility-refresh',symbol,str(old_fractionable),str(eligible),'success',f"fractional_enabled={enabled}"))
 return {'symbol':symbol,'fractionable':eligible,'fractional_enabled':enabled,'min_order_size':asset.get('min_order_size'),'min_trade_increment':asset.get('min_trade_increment')}

def refresh_all_fractional_eligibility(ip):
 with connect() as db:symbols=[r['symbol'] for r in db.execute('SELECT symbol FROM symbols ORDER BY symbol')]
 results=[];errors=[]
 for symbol in symbols:
  try:results.append(refresh_fractional_eligibility(symbol,ip))
  except Exception as exc:errors.append({'symbol':symbol,'error':str(exc)})
 return {'updated':results,'errors':errors,'updated_count':len(results),'error_count':len(errors)}

def _enum_text(value):
 return value.value if hasattr(value,'value') else str(value or '')

def account_short_status():
 from alpaca.trading.client import TradingClient
 with connect() as db:c={r['key']:r['value'] for r in db.execute('SELECT key,value FROM credentials')}
 a=TradingClient(c.get('alpaca_api_key'),c.get('alpaca_secret_key'),paper=True).get_account();equity=float(getattr(a,'equity',0) or 0)
 enabled=bool(getattr(a,'shorting_enabled',False));trading_blocked=bool(getattr(a,'trading_blocked',False));account_blocked=bool(getattr(a,'account_blocked',False))
 return {'eligible':enabled and equity>=2000 and not trading_blocked and not account_blocked,'shorting_enabled':enabled,'equity':equity,'buying_power':float(getattr(a,'buying_power',0) or 0),'trading_blocked':trading_blocked,'account_blocked':account_blocked,'status':_enum_text(getattr(a,'status','unknown')),'paper':True}

def refresh_short_eligibility(symbol,ip):
 from alpaca.trading.client import TradingClient
 symbol=str(symbol or '').strip().upper()
 with connect() as db:c={r['key']:r['value'] for r in db.execute('SELECT key,value FROM credentials')}
 a=TradingClient(c.get('alpaca_api_key'),c.get('alpaca_secret_key'),paper=True).get_asset(symbol);shortable=bool(getattr(a,'shortable',False));borrow=_enum_text(getattr(a,'borrow_status',None)).lower()
 if not borrow:borrow='easy' if bool(getattr(a,'easy_to_borrow',False)) else ('shortable' if shortable else 'unavailable')
 with connect() as db:
  row=db.execute('SELECT short_enabled FROM symbols WHERE symbol=?',(symbol,)).fetchone()
  if not row:raise ValueError('Configured symbol not found')
  enabled=bool(row['short_enabled']) and shortable
  db.execute('UPDATE symbols SET shortable=?,borrow_status=?,short_enabled=?,short_eligibility_checked_at=?,updated_at=? WHERE symbol=?',(int(shortable),borrow,int(enabled),now(),now(),symbol))
 return {'symbol':symbol,'shortable':shortable,'borrow_status':borrow,'short_enabled':enabled,'checked_at':now()}

def refresh_all_short_eligibility(ip):
 with connect() as db:syms=[r['symbol'] for r in db.execute('SELECT symbol FROM symbols ORDER BY symbol')]
 out=[];errors=[]
 for symbol in syms:
  try:out.append(refresh_short_eligibility(symbol,ip))
  except Exception as e:errors.append({'symbol':symbol,'error':str(e)})
 return {'updated':out,'errors':errors,'updated_count':len(out),'error_count':len(errors)}

def configure_short(symbol,enabled,pool,loss_pct,minimum_price,ip):
 symbol=str(symbol or '').strip().upper();enabled=bool(enabled)
 try:pool=float(pool);loss_pct=float(loss_pct);minimum_price=float(minimum_price)
 except:raise ValueError('Short pool, loss percentage and minimum price must be numeric')
 if pool<0:raise ValueError('Short pool cannot be negative')
 if not 0<=loss_pct<=20:raise ValueError('Short loss percentage must be between 0 and 20')
 if minimum_price<5:raise ValueError('Minimum short price must be at least $5')
 if enabled and pool<=0:raise ValueError('A positive dedicated short pool is required')
 if enabled and loss_pct<=0:raise ValueError('A positive short loss percentage is required')
 account=account_short_status() if enabled else {'eligible':True}
 with connect() as db:
  row=db.execute('SELECT * FROM symbols WHERE symbol=?',(symbol,)).fetchone()
  if not row:raise ValueError('Configured symbol not found')
  if enabled and not row['shortable']:raise ValueError('Alpaca has not confirmed this symbol as shortable')
  if enabled and not account['eligible']:raise ValueError('The Alpaca paper account is not eligible for short selling')
  db.execute('UPDATE symbols SET short_enabled=?,short_pool_limit=?,short_loss_pct=?,minimum_short_price=?,updated_at=? WHERE symbol=?',(int(enabled),pool,loss_pct,minimum_price,now(),symbol))
  db.execute('INSERT INTO configuration_audit(timestamp,source,client_ip,action,setting_key,old_value,new_value,result,message) VALUES(?,?,?,?,?,?,?,?,?)',(now(),'web-admin',ip,'short-configuration',symbol,str(dict(row)),str({'enabled':enabled,'pool':pool,'loss_pct':loss_pct,'minimum_price':minimum_price}),'success',f'cover_trigger_allowance={pool*loss_pct/100:.2f}; execution disabled in V20'))
 return {'symbol':symbol,'short_enabled':enabled,'short_pool_limit':pool,'short_loss_pct':loss_pct,'minimum_short_price':minimum_price,'loss_allowance':pool*loss_pct/100,'execution_mode':'configuration_only'}


def strategy_payload():
 """Strategy catalogue, the global choice, each symbol's choice and which strategy owns its open position."""
 from strategy_library import catalogue, resolve
 from database import get_symbol_strategy, ensure_symbol_strategy_schema
 ensure_symbol_strategy_schema()
 with connect() as db:
  syms=[r['symbol'] for r in db.execute('SELECT symbol FROM symbols ORDER BY symbol')]
  owners={r['symbol']:r['strategy'] for r in db.execute('SELECT symbol,strategy FROM position_entries WHERE closed_at IS NULL')}
  current={r['key']:r['value'] for r in db.execute('SELECT key,value FROM settings')}
 out=[]
 for s in syms:
  st=get_symbol_strategy(s)
  out.append({'symbol':s,'choice':st['strategy_choice'],'effective':st['effective']['strategy'],'source':st['strategy_source'],'open_position_strategy':owners.get(s)})
 return {'strategies':catalogue(),'global':resolve(current.get('strategy')),'symbols':out,
         'reentry_requires_fresh_signal':str(current.get('reentry_requires_fresh_signal','true')).lower() in {'1','true','yes','on'},
         'protect_signal_exit_at_loss':str(current.get('protect_signal_exit_at_loss','true')).lower() in {'1','true','yes','on'}}

def apply_global_strategy(key,ip):
 from database import set_global_strategy
 with connect() as db:row=db.execute("SELECT value FROM settings WHERE key='strategy'").fetchone()
 set_global_strategy(key)
 audit(ip,'strategy-change','strategy',row[0] if row else None,key)
 return key

def apply_symbol_strategy(symbol,key,ip):
 from database import get_symbol_strategy, set_symbol_strategy_choice
 before=get_symbol_strategy(symbol)['strategy_choice']
 saved=set_symbol_strategy_choice(symbol,key)
 audit(ip,'symbol-strategy-change',f'strategy:{saved["symbol"]}',before,saved['strategy_choice'] or 'global')
 return saved
