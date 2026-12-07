"""Controlled Alpaca paper-only short execution helpers."""
import math

def short_quantity(pool, buying_power, price):
    if pool <= 0 or buying_power <= 0 or price <= 0:return 0
    return math.floor(min(pool,buying_power)/(price*1.03))

def short_loss_limit(pool, loss_pct):
    return max(float(pool),0)*max(float(loss_pct),0)/100

def should_cover_short(unrealized_pl,pool,loss_pct,bullish):
    limit=short_loss_limit(pool,loss_pct)
    return bool(bullish or (limit>0 and float(unrealized_pl)<=-limit))

def borrow_allowed(status):
    return str(status or '').lower() in {'easy','available','shortable','etb'}

def process_symbol(executor,symbol,position,last,live_price,signal,short_cfg,master_enabled,max_open):
    """Return an action tuple or None. Executes paper shorts only after all gates pass."""
    side=position.get('side','flat') if position else 'flat';qty=float(position.get('qty',0) or 0)
    pool=float(short_cfg.get('short_pool_limit') or 0);pct=float(short_cfg.get('short_loss_pct') or 0)
    bullish=float(last.get('sma_short',0) or 0)>float(last.get('sma_long',0) or 0)
    bearish=float(last.get('sma_short',0) or 0)<float(last.get('sma_long',0) or 0) and float(last.get('adx',0) or 0)>=25
    if side=='short':
        if should_cover_short(position.get('unrealized_pl',0),pool,pct,bullish) and not executor.has_open_order(symbol):
            reason='short-pool-loss-trigger' if float(position.get('unrealized_pl',0))<=-short_loss_limit(pool,pct) else 'bullish-trend-cover'
            executor.cover_short(symbol,int(qty));return ('COVER',int(qty),reason)
        return ('SHORT_HELD',int(qty),'monitoring')
    if not master_enabled or not bool(short_cfg.get('short_enabled')) or side!='flat' or not bearish:return None
    if executor.has_open_order(symbol):return ('SKIP',0,'open order exists')
    account=executor.get_account()
    if not bool(getattr(account,'shorting_enabled',False)) or float(account.equity)<2000:return ('SKIP',0,'paper account not short eligible')
    if sum(1 for p in executor.get_positions().values() if p.get('side')=='short')>=int(max_open):return ('SKIP',0,'maximum open shorts reached')
    asset=executor.short_asset_status(symbol)
    if not asset['shortable'] or not borrow_allowed(asset['borrow_status']):return ('SKIP',0,f"borrow status {asset['borrow_status']}")
    if live_price<float(short_cfg.get('minimum_short_price') or 5):return ('SKIP',0,'below minimum price')
    q=short_quantity(pool,float(account.buying_power),live_price)
    if q<1 or pct<=0:return ('SKIP',0,'pool or loss trigger invalid')
    executor.open_short(symbol,q);return ('SHORT',q,f"pool=${pool:.2f}; loss_trigger=${short_loss_limit(pool,pct):.2f}")
