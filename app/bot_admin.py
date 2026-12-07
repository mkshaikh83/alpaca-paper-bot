"""Manage the SQLite-backed Alpaca bot."""
import argparse,getpass,sqlite3
from pathlib import Path
from database import DB_PATH,connect,initialize,set_credential,set_setting,now

def status():
 with connect() as db:
  print(f"Database: {DB_PATH}")
  for r in db.execute("SELECT key,value FROM settings ORDER BY key"): print(f"{r['key']:<24} {r['value']}")
  print("\nSymbols:")
  for r in db.execute("SELECT symbol,enabled,pool_limit FROM symbols ORDER BY symbol"): print(f"{r['symbol']:<10} {'enabled' if r['enabled'] else 'disabled':<9} {'Unlimited' if r['pool_limit']==0 else '$'+format(r['pool_limit'],',.2f')}")
def main():
 p=argparse.ArgumentParser(); sub=p.add_subparsers(dest="command",required=True)
 sub.add_parser("init"); sub.add_parser("status")
 c=sub.add_parser("credentials"); c.add_argument("action",choices=["set"])
 cfg=sub.add_parser("config"); cfg.add_argument("action",choices=["set"]); cfg.add_argument("key"); cfg.add_argument("value")
 sy=sub.add_parser("symbol"); sy.add_argument("action",choices=["add","set-pool","enable","disable","remove"]); sy.add_argument("symbol"); sy.add_argument("value",nargs="?")
 dbp=sub.add_parser("database"); dbp.add_argument("action",choices=["check","backup"]); dbp.add_argument("--output")
 a=p.parse_args(); initialize()
 if a.command=="init": print(f"Initialized {DB_PATH}")
 elif a.command=="status": status()
 elif a.command=="credentials":
  set_credential("alpaca_api_key",input("Alpaca API key: ").strip()); set_credential("alpaca_secret_key",getpass.getpass("Alpaca secret key: ").strip()); print("Credentials saved.")
 elif a.command=="config": set_setting(a.key,a.value); print("Setting saved. Restart the service to apply it.")
 elif a.command=="symbol":
  symbol=a.symbol.upper()
  with connect() as db:
   if a.action in {"add","set-pool"}:
    pool=float(a.value or 0); assert pool>=0
    db.execute("INSERT INTO symbols VALUES(?,?,?,?) ON CONFLICT(symbol) DO UPDATE SET enabled=1,pool_limit=excluded.pool_limit,updated_at=excluded.updated_at",(symbol,1,pool,now()))
   elif a.action in {"enable","disable"}: db.execute("UPDATE symbols SET enabled=?,updated_at=? WHERE symbol=?",(1 if a.action=="enable" else 0,now(),symbol))
   else: db.execute("DELETE FROM symbols WHERE symbol=?",(symbol,))
  print("Symbol configuration saved. Restart the service to apply it.")
 elif a.action=="check":
  with connect() as db: print("Integrity:",db.execute("PRAGMA integrity_check").fetchone()[0]); print("Foreign keys:",list(db.execute("PRAGMA foreign_key_check")) or "OK")
 else:
  destination=Path(a.output or DB_PATH.parent/"backups"/f"alpaca-{now().replace(':','').replace('+','_')}.db"); destination.parent.mkdir(parents=True,exist_ok=True)
  with connect() as source, sqlite3.connect(destination) as target: source.backup(target)
  print(f"Backup: {destination}")
if __name__=="__main__": main()
