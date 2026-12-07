"""Long/short research simulations and current shadow context. Never submits orders."""
from __future__ import annotations
import math
from dataclasses import dataclass
from backtest import prepare_symbol_data, run_backtest
from data_feed import DataFeed
from short_shadow import history as shadow_history

@dataclass
class ShortPosition:
    qty:int
    entry:float
    allowance:float
    opened:object

def _metrics(start,equity,trades):
    ending=equity[-1]['equity'] if equity else start
    peak=start;max_dd=0
    for p in equity:
        peak=max(peak,p['equity']);max_dd=max(max_dd,(peak-p['equity'])/peak*100 if peak else 0)
    closed=[t for t in trades if t['pnl'] is not None];wins=[t for t in closed if t['pnl']>0]
    return {'starting_capital':start,'ending_capital':ending,'return_pct':(ending/start-1)*100,'realised_pnl':sum(t['pnl'] for t in closed),'completed_trades':len(closed),'winning_trades':len(wins),'win_rate':len(wins)/len(closed)*100 if closed else 0,'max_drawdown_pct':max_dd}

def short_backtest(symbol,days,capital,short_window,long_window,adx_threshold,short_pool,loss_pct,minimum_price):
    df=prepare_symbol_data(DataFeed(),symbol,days,short_window,long_window,adx_threshold)
    cash=float(capital);position=None;trades=[];curve=[];pool=min(float(short_pool),cash);allowance=pool*float(loss_pct)/100
    for ts,row in df.iterrows():
        price=float(row['close']);sma_s=float(row.get('sma_short',0) or 0);sma_l=float(row.get('sma_long',0) or 0);adx=float(row.get('adx',0) or 0)
        bearish=sma_s<sma_l and adx>=adx_threshold;bullish=sma_s>sma_l
        if position is None and bearish and price>=minimum_price:
            qty=math.floor(pool/(price*1.03))
            if qty>=1:
                position=ShortPosition(qty,price,allowance,ts);trades.append({'timestamp':ts.isoformat(),'symbol':symbol,'action':'SHORT','qty':qty,'price':price,'pnl':None,'reason':'Bearish SMA and ADX entry'})
        elif position:
            unrealised=(position.entry-price)*position.qty
            loss_stop=unrealised<=-position.allowance
            if bullish or loss_stop:
                pnl=unrealised;cash+=pnl;trades.append({'timestamp':ts.isoformat(),'symbol':symbol,'action':'COVER','qty':position.qty,'price':price,'pnl':pnl,'reason':'Pool loss trigger' if loss_stop else 'Bullish trend reversal'});position=None
        equity=cash+((position.entry-price)*position.qty if position else 0);curve.append({'timestamp':ts.isoformat(),'equity':equity})
    if position:
        ts=df.index[-1];price=float(df.iloc[-1]['close']);pnl=(position.entry-price)*position.qty;cash+=pnl;trades.append({'timestamp':ts.isoformat(),'symbol':symbol,'action':'COVER','qty':position.qty,'price':price,'pnl':pnl,'reason':'End of test'});position=None;curve.append({'timestamp':ts.isoformat(),'equity':cash})
    return {'summary':_metrics(capital,curve,trades),'trades':trades,'equity_curve':curve,'short_pool':pool,'loss_pct':loss_pct,'loss_allowance':allowance}

def serialise_long(result):
    trades=[{'timestamp':t.timestamp.isoformat(),'symbol':t.symbol,'action':t.action,'qty':float(t.qty),'price':float(t.price),'pnl':None if t.pnl is None else float(t.pnl),'reason':'Existing long strategy'} for t in result['trades']]
    curve=[{'timestamp':ts.isoformat(),'equity':float(v)} for ts,v in result['equity_curve']]
    return {'summary':_metrics(float(result['starting_capital']),curve,trades),'trades':trades,'equity_curve':curve}

def run(payload):
    symbol=str(payload.get('symbol','')).strip().upper();days=int(payload.get('days',365));capital=float(payload.get('capital',10000));sw=int(payload.get('short_window',20));lw=int(payload.get('long_window',50));adx=float(payload.get('adx_threshold',25));pool=float(payload.get('short_pool',1000));loss=float(payload.get('short_loss_pct',5));minimum=float(payload.get('minimum_short_price',5))
    if not symbol or not 60<=days<=3650 or not 2<=sw<lw<=1000 or not 0<=adx<=100 or not 0<pool<=capital or not 0<loss<=20 or minimum<5:raise ValueError('Invalid investigation parameters')
    long_result=serialise_long(run_backtest([symbol],days,capital,sw,lw,adx))
    short_result=short_backtest(symbol,days,capital,sw,lw,adx,pool,loss,minimum)
    return {'mode':'INVESTIGATION_ONLY','parameters':{'symbol':symbol,'days':days,'capital':capital,'short_window':sw,'long_window':lw,'adx_threshold':adx,'short_pool':pool,'short_loss_pct':loss,'minimum_short_price':minimum},'long':long_result,'short':short_result,'shadow_history':shadow_history(20),'warning':'Historical simulations and shadow analysis do not place orders or predict future performance.'}
