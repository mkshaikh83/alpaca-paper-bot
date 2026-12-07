# Alpaca Paper Bot V22.2.3 User Manual

## Dashboard

Review account values, portfolio use, open P&L, symbols, recent orders and current positions. Order intent is shown as Open Long, Close Long, Open Short or Cover Short. Position state is Long, Short or Flat.

## Portfolio

Use Portfolio to add symbols and review current holdings. Open a symbol to change trading enablement, pools, fractional selection, short controls and strategy overrides. Symbols with open positions or pending orders cannot be removed.

## Symbol strategy overrides

A symbol can inherit global SMA, ADX and ATR values or use its own Short SMA, Long SMA, ADX threshold and ATR stop multiplier. Restart the bot after changing runtime strategy values.

## Orders

Review intent, broker status, requested quantity, filled quantity and fill price. A partially filled stale order retains the completed fill when the unfilled remainder is cancelled.

## Trade Journal

Use the Trade Journal to follow position, order, fill and trade evidence. Short positions use explicit broker side and negative signed quantity.

## Investigation

Search for a configured or new symbol, choose the history period and strategy values, and run long and short simulations. Apply selected values to an existing symbol or add a new symbol and enable its override. Investigation never submits orders.

## System

The consolidated System page contains:

- Service Lifecycle
- Position Integrity
- Reliability Status
- Database metrics
- Operational Control Centre
- Stale Paper Orders
- Operational Action History
- Recent Bot Cycles

Available operational actions are Run Reconciliation, Refresh Orders, Refresh Positions, Revalidate Readiness and Rebuild Local Positions.

Rebuilding positions requires:

```text
REBUILD PAPER POSITIONS
```

Cancelling a stale paper order requires:

```text
CANCEL STALE PAPER ORDER
```

Operational actions are restricted to paper trading. Critical unresolved reconciliation issues block new entries and cannot be cleared by acknowledgement.

## Settings

Global Settings controls the processing interval, trading pool, default SMA, ADX and ATR values, position sizing, paper short execution, maximum open short positions and stale-order threshold.

## Routine checks

Daily:

- Confirm the dashboard shows Live.
- Review positions and recent orders.
- Review unresolved reliability issues.
- Review stale orders and recent bot cycles.

After configuration changes:

```bash
sudo systemctl restart alpaca-paper-bot.service
```

Diagnostics:

```bash
sudo systemctl status alpaca-paper-bot.service alpaca-dashboard.service --no-pager
sudo journalctl -u alpaca-paper-bot.service -n 100 --no-pager
sudo journalctl -u alpaca-dashboard.service -n 100 --no-pager
curl -fsS http://127.0.0.1/alpaca/api/health
```
