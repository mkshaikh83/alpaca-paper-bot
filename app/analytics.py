"""Order reconciliation and FIFO realised trade analytics."""
from collections import defaultdict, deque
from database import connect, now

def normalise(value):
    text=str(value or "unknown").lower()
    return text.split(".")[-1]

def attr(obj,name,default=None):
    result=getattr(obj,name,default)
    return result.value if hasattr(result,"value") else result

def upsert_order(order,reason="reconciled"):
    order_id=str(attr(order,"id","") or "")
    if not order_id:return
    symbol=str(attr(order,"symbol","") or "").upper(); side=normalise(attr(order,"side","")).upper()
    qty=float(attr(order,"qty",0) or 0); filled_qty=float(attr(order,"filled_qty",0) or 0)
    raw=attr(order,"filled_avg_price",None); filled_price=float(raw) if raw not in (None,"") else None
    submitted=attr(order,"submitted_at",None) or attr(order,"created_at",None) or now(); status=normalise(attr(order,"status","unknown"))
    with connect() as db:
        old=db.execute("SELECT reason FROM orders WHERE alpaca_order_id=?",(order_id,)).fetchone(); stored=old[0] if old and old[0] else reason
        db.execute("""INSERT INTO orders(alpaca_order_id,timestamp,symbol,side,qty,status,filled_qty,filled_avg_price,reason,updated_at)
        VALUES(?,?,?,?,?,?,?,?,?,?) ON CONFLICT(alpaca_order_id) DO UPDATE SET status=excluded.status,filled_qty=excluded.filled_qty,filled_avg_price=excluded.filled_avg_price,updated_at=excluded.updated_at""",
        (order_id,str(submitted),symbol,side,qty,status,filled_qty,filled_price,stored,now()))

def rebuild_realised_trades():
    with connect() as db:
        orders=[dict(r) for r in db.execute("SELECT * FROM orders WHERE filled_qty>0 AND filled_avg_price IS NOT NULL ORDER BY timestamp,id")]
        db.execute("DELETE FROM realised_trades"); lots=defaultdict(deque)
        for order in orders:
            symbol=order["symbol"]; qty=float(order["filled_qty"]); price=float(order["filled_avg_price"]); side=order["side"].upper()
            if side=="BUY": lots[symbol].append([qty,price,order["timestamp"]]); continue
            if side!="SELL": continue
            remaining=qty
            while remaining>1e-9 and lots[symbol]:
                lot_qty,buy_price,opened=lots[symbol][0]; matched=min(remaining,lot_qty); pnl=(price-buy_price)*matched; ret=(price-buy_price)/buy_price*100 if buy_price else 0
                db.execute("INSERT INTO realised_trades(sell_order_id,symbol,opened_at,closed_at,qty,buy_price,sell_price,realised_pnl,return_pct) VALUES(?,?,?,?,?,?,?,?,?)",
                (order["alpaca_order_id"],symbol,opened,order["updated_at"],matched,buy_price,price,pnl,ret))
                remaining-=matched; lot_qty-=matched
                if lot_qty<=1e-9: lots[symbol].popleft()
                else: lots[symbol][0][0]=lot_qty

def summary(rows):
    wins=[r for r in rows if r["realised_pnl"]>0]; losses=[r for r in rows if r["realised_pnl"]<0]
    gp=sum(r["realised_pnl"] for r in wins); gl=abs(sum(r["realised_pnl"] for r in losses))
    return {"closed_lots":len(rows),"wins":len(wins),"losses":len(losses),"win_rate":len(wins)/len(rows)*100 if rows else 0,"gross_profit":gp,"gross_loss":gl,"profit_factor":gp/gl if gl else (gp if gp else 0),"realised_pnl":sum(r["realised_pnl"] for r in rows),"average_win":gp/len(wins) if wins else 0,"average_loss":-gl/len(losses) if losses else 0}
