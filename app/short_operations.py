"""Paper-only emergency short controls for V20.5."""
import config
from database import set_setting
from executor import Executor

def disable_new_shorts():
    set_setting('short_execution_enabled','false','bool','Master switch for paper short execution')
    return {'short_execution_enabled':False}

def cover_short(symbol):
    if not config.PAPER_TRADING: raise RuntimeError('Emergency short controls are paper-only')
    ex=Executor(); p=ex.get_positions().get(symbol.upper())
    if not p or p.get('side')!='short': raise ValueError('No open short position exists for this symbol')
    order=ex.cover_short(symbol,int(p['qty']))
    return {'symbol':symbol.upper(),'qty':int(p['qty']),'order_id':str(getattr(order,'id',''))}

def cover_all_shorts():
    if not config.PAPER_TRADING: raise RuntimeError('Emergency short controls are paper-only')
    ex=Executor();results=[]
    for symbol,p in ex.get_positions().items():
        if p.get('side')=='short':
            order=ex.cover_short(symbol,int(p['qty']))
            results.append({'symbol':symbol,'qty':int(p['qty']),'order_id':str(getattr(order,'id',''))})
    return results
