"""Alpaca paper-order execution and account/position queries."""

from __future__ import annotations

import math
from decimal import Decimal, ROUND_DOWN

from alpaca.trading.client import TradingClient
from alpaca.trading.enums import OrderSide, QueryOrderStatus, TimeInForce
from alpaca.trading.requests import GetOrdersRequest, MarketOrderRequest

import config
from analytics import upsert_order, rebuild_realised_trades
from reliability import reserve,update,retry,reconcile_broker,entries_allowed,safe_cover_qty,recover_broker_state,continuous_integrity_cycle


class Executor:
    def __init__(self):
        config.require_api_credentials()
        self.client = TradingClient(
            config.ALPACA_API_KEY,
            config.ALPACA_SECRET_KEY,
            paper=config.PAPER_TRADING,
        )

    def get_account(self):
        return self.client.get_account()

    def get_clock(self):
        return retry(lambda: self.client.get_clock())

    def get_equity(self) -> float:
        return float(self.get_account().equity)

    def get_cash(self) -> float:
        return float(self.get_account().cash)

    def get_buying_power(self) -> float:
        return float(self.get_account().buying_power)

    def get_positions(self) -> dict[str, dict[str, float]]:
        positions: dict[str, dict[str, float]] = {}
        for position in self.client.get_all_positions():
            raw_qty = float(position.qty)
            market_value = abs(float(position.market_value))
            raw_side=getattr(position,"side",None)
            side=str(getattr(raw_side,"value",raw_side) or ("short" if raw_qty<0 else "long")).lower()
            qty=abs(raw_qty)
            signed_qty=-qty if side=="short" else qty
            positions[position.symbol.upper()] = {
                "qty": qty,
                "signed_qty": signed_qty,
                "side": side,
                "entry_price": float(position.avg_entry_price),
                "market_value": market_value,
                "current_price": float(position.current_price),
                "unrealized_pl": float(position.unrealized_pl),
            }
        return positions

    def get_position_qty(self, symbol: str) -> float:
        return self.get_positions().get(symbol.upper(), {}).get("qty", 0.0)

    def get_position_entry_price(self, symbol: str) -> float:
        return self.get_positions().get(symbol.upper(), {}).get("entry_price", 0.0)

    def has_open_order(self, symbol: str) -> bool:
        request = GetOrdersRequest(
            status=QueryOrderStatus.OPEN,
            symbols=[symbol.upper()],
        )
        return bool(self.client.get_orders(filter=request))

    def submit_market_order(self, symbol: str, qty: float, side: str, reason="strategy", cycle_id=None, expected_price=None):
        qty = float(qty)
        if qty <= 0:
            raise ValueError("Order quantity must be greater than zero.")
        if not math.isfinite(qty):
            raise ValueError("Order quantity must be finite.")
        qty = float(Decimal(str(qty)).quantize(Decimal("0.000001"), rounding=ROUND_DOWN))
        side = side.upper()
        if side not in {"BUY", "SELL"}:
            raise ValueError("Order side must be BUY or SELL.")

        reliable,is_new=reserve(symbol,side,qty,reason,cycle_id,expected_price)
        if not is_new:
            if reliable["status"] not in {"rejected","cancelled","expired","failed"}: return None
            raise RuntimeError("Duplicate reliable order decision blocked")
        if not entries_allowed() and reason not in {"cover","stop-loss","emergency-cover"}:
            update(reliable["client_order_id"],"failed",error="New entries blocked by critical reconciliation issue")
            raise RuntimeError("New entries blocked by critical reconciliation issue")
        request = MarketOrderRequest(symbol=symbol.upper(),qty=qty,side=OrderSide.BUY if side == "BUY" else OrderSide.SELL,time_in_force=TimeInForce.DAY,client_order_id=reliable["client_order_id"])
        try:
            order=retry(lambda:self.client.submit_order(order_data=request))
            status=str(getattr(getattr(order,"status",None),"value",getattr(order,"status","submitted"))).lower()
            update(reliable["client_order_id"],status,alpaca_order_id=str(getattr(order,"id","")) or None,filled_qty=float(getattr(order,"filled_qty",0) or 0),fill_price=float(getattr(order,"filled_avg_price",0) or 0) or None)
            upsert_order(order, reason=reason);return order
        except Exception as exc:
            update(reliable["client_order_id"],"failed",error=f"{type(exc).__name__}: {exc}");raise

    def reconcile_startup(self, local_positions=None):
        request=GetOrdersRequest(status=QueryOrderStatus.ALL,limit=500)
        broker=[]
        for o in retry(lambda:self.client.get_orders(filter=request)):
            broker.append({"id":str(o.id),"client_order_id":getattr(o,"client_order_id",None),"symbol":o.symbol,"status":getattr(getattr(o,"status",None),"value",str(o.status)),"filled_qty":float(getattr(o,"filled_qty",0) or 0),"filled_avg_price":float(getattr(o,"filled_avg_price",0) or 0) or None})
        return recover_broker_state(broker,self.get_positions(),local_positions or {})

    def integrity_cycle(self):
        request=GetOrdersRequest(status=QueryOrderStatus.ALL,limit=500)
        orders=[]
        for o in retry(lambda:self.client.get_orders(filter=request)):
            orders.append({"id":str(o.id),"client_order_id":getattr(o,"client_order_id",None),"symbol":o.symbol,"side":getattr(getattr(o,"side",None),"value",str(getattr(o,"side",""))),"qty":float(getattr(o,"qty",0) or 0),"status":getattr(getattr(o,"status",None),"value",str(o.status)),"filled_qty":float(getattr(o,"filled_qty",0) or 0),"filled_avg_price":float(getattr(o,"filled_avg_price",0) or 0) or None})
        return continuous_integrity_cycle(orders,self.get_positions())

    def short_asset_status(self, symbol):
        asset=self.client.get_asset(symbol.upper())
        borrow=getattr(asset,"borrow_status",None);borrow=getattr(borrow,"value",borrow)
        if not borrow:borrow="easy" if bool(getattr(asset,"easy_to_borrow",False)) else "unknown"
        return {"shortable":bool(getattr(asset,"shortable",False)),"borrow_status":str(borrow).lower()}

    def open_short(self,symbol,qty):
        if not config.PAPER_TRADING:raise RuntimeError("Short execution is hard-locked to paper trading")
        qty=int(qty)
        if qty<1:raise ValueError("Short quantity must be a positive whole number")
        if self.get_position_qty(symbol):raise RuntimeError("Short entry requires a flat position")
        return self.submit_market_order(symbol,qty,"SELL",reason="open-short")

    def cover_short(self,symbol,qty):
        if not config.PAPER_TRADING:raise RuntimeError("Short execution is hard-locked to paper trading")
        position=self.get_positions().get(symbol.upper(),{})
        qty=safe_cover_qty(-abs(float(position.get("qty",0))),qty)
        if qty<=0:raise RuntimeError("No broker short quantity is available to cover")
        p=self.get_positions().get(symbol.upper())
        if not p or p.get("side")!="short":raise RuntimeError("No short position exists to cover")
        qty=int(qty)
        if qty<1 or qty>int(p["qty"]):raise ValueError("Invalid cover quantity")
        return self.submit_market_order(symbol,qty,"BUY",reason="cover-short")

    def reconcile_orders(self):
        request = GetOrdersRequest(status=QueryOrderStatus.ALL, limit=500)
        orders = self.client.get_orders(filter=request)
        for order in orders:
            upsert_order(order)
        rebuild_realised_trades()
        return len(orders)
