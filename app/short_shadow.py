import math
from database import connect,now
def analyse():
 out=[]
 with connect() as db:
  rows=db.execute('''SELECT s.*,i.close_price,i.sma_short,i.sma_long,i.adx FROM symbols s LEFT JOIN indicator_snapshots i ON i.id=(SELECT MAX(id) FROM indicator_snapshots WHERE symbol=s.symbol) WHERE s.short_enabled=1 ORDER BY s.symbol''').fetchall()
  for r in rows:
   price=float(r['close_price'] or 0);pool=float(r['short_pool_limit']);pct=float(r['short_loss_pct']);allowance=pool*pct/100;qty=math.floor(pool/(price*1.03)) if price else 0
   reasons=[]
   if not r['shortable']:reasons.append('not shortable')
   if str(r['borrow_status']).lower() not in {'easy','available','shortable','etb'}:reasons.append('borrow unavailable')
   if price<float(r['minimum_short_price']):reasons.append('below minimum price')
   if not(float(r['sma_short'] or 0)<float(r['sma_long'] or 0) and float(r['adx'] or 0)>=25):reasons.append('bearish trend not confirmed')
   if qty<1:reasons.append('short pool too small')
   accepted=not reasons;cover=price+allowance/qty if qty else None
   item={'timestamp':now(),'symbol':r['symbol'],'signal':'WOULD_SHORT' if accepted else 'SKIP','price':price,'short_pool_limit':pool,'short_loss_pct':pct,'loss_allowance':allowance,'proposed_qty':qty,'indicative_cover_price':cover,'accepted':accepted,'reason':'All shadow checks passed' if accepted else '; '.join(reasons)}
   db.execute('INSERT INTO short_shadow_signals(timestamp,symbol,signal,price,short_pool_limit,short_loss_pct,loss_allowance,proposed_qty,indicative_cover_price,accepted,reason) VALUES(?,?,?,?,?,?,?,?,?,?,?)',tuple(item.values()));out.append(item)
 return out
def history(limit=100):
 with connect() as db:return [dict(r) for r in db.execute('SELECT * FROM short_shadow_signals ORDER BY id DESC LIMIT ?',(max(1,min(int(limit),500)),))]
