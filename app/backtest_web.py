"""Validated web adapter for the existing long-only backtest engine."""
from __future__ import annotations
import contextlib, io, math, re, threading
from datetime import datetime, timezone
import backtest

_LOCK=threading.Lock()

def _finite(value, default=0.0):
    try:
        value=float(value)
        return value if math.isfinite(value) else default
    except (TypeError,ValueError):
        return default

def validate_request(payload):
    symbol=str(payload.get('symbol','')).strip().upper()
    if not re.fullmatch(r'[A-Z][A-Z0-9.\-]{0,14}',symbol): raise ValueError('Enter a valid stock symbol')
    days=int(payload.get('days',365));capital=float(payload.get('capital',10000));short=int(payload.get('short_window',20));long=int(payload.get('long_window',50));adx=float(payload.get('adx_threshold',25))
    if not 60<=days<=3650: raise ValueError('History must be between 60 and 3650 days')
    if not 1<=capital<=10_000_000: raise ValueError('Starting capital must be between $1 and $10,000,000')
    if not 2<=short<long<=1000: raise ValueError('Moving averages must satisfy 2 <= short < long <= 1000')
    if not 0<=adx<=100: raise ValueError('ADX threshold must be between 0 and 100')
    return symbol,days,capital,short,long,adx

def serialise(result,parameters):
    trades=[]
    for t in result['trades']:
        trades.append({'symbol':t.symbol,'timestamp':t.timestamp.isoformat(),'action':t.action,'qty':_finite(t.qty),'price':_finite(t.price),'pnl':None if t.pnl is None else _finite(t.pnl)})
    curve=[]
    for point in result['equity_curve']:
        if isinstance(point,(tuple,list)) and len(point)>=2: ts,value=point[0],point[1]
        else: ts,value=getattr(point,'timestamp',None),getattr(point,'equity',None)
        curve.append({'timestamp':ts.isoformat() if hasattr(ts,'isoformat') else str(ts),'equity':_finite(value)})
    closed=[t for t in trades if t['pnl'] is not None];wins=[t for t in closed if t['pnl']>0];losses=[t for t in closed if t['pnl']<0]
    return {'generated_at':datetime.now(timezone.utc).isoformat(),'mode':'LONG ONLY','parameters':parameters,'summary':{'starting_capital':_finite(result['starting_capital']),'ending_capital':_finite(result['ending_capital']),'total_return_pct':_finite(result['total_return_pct']),'benchmark_final_value':_finite(result['benchmark_final_value']),'benchmark_return_pct':_finite(result['benchmark_return_pct']),'edge_vs_benchmark':_finite(result['edge_vs_benchmark']),'max_drawdown_pct':_finite(result['max_drawdown_pct']),'completed_trades':len(closed),'winning_trades':len(wins),'losing_trades':len(losses),'win_rate':len(wins)/len(closed)*100 if closed else 0,'realised_pnl':sum(t['pnl'] for t in closed),'stop_loss_exits':int(result['stop_loss_exits'])},'trades':trades,'equity_curve':curve}

def run(payload):
    symbol,days,capital,short,long,adx=validate_request(payload)
    parameters={'symbol':symbol,'days':days,'capital':capital,'short_window':short,'long_window':long,'adx_threshold':adx}
    if not _LOCK.acquire(blocking=False): raise RuntimeError('Another backtest is already running. Please wait for it to finish.')
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            result=backtest.run_backtest([symbol],days,capital,short,long,adx)
        return serialise(result,parameters)
    finally:_LOCK.release()
