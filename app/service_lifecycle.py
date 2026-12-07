"""V22.1 service-run lifecycle evidence and restart-loop detection."""
from __future__ import annotations
import os, signal, socket, uuid
from datetime import datetime, timedelta, timezone
from database import connect, now

RESTART_WINDOW_MINUTES=5
RESTART_WARNING_COUNT=3

def ensure_schema():
    with connect() as db:
        db.executescript("""
        CREATE TABLE IF NOT EXISTS service_runs(
          run_id TEXT PRIMARY KEY,
          started_at TEXT NOT NULL,
          stopped_at TEXT,
          pid INTEGER NOT NULL,
          host TEXT,
          status TEXT NOT NULL,
          exit_kind TEXT,
          exit_message TEXT,
          fatal_error TEXT
        );
        CREATE INDEX IF NOT EXISTS ix_service_runs_started ON service_runs(started_at);
        """)
        columns={r['name'] for r in db.execute('PRAGMA table_info(service_events)')}
        if 'run_id' not in columns: db.execute('ALTER TABLE service_events ADD COLUMN run_id TEXT')

def recent_runs(minutes=RESTART_WINDOW_MINUTES):
    ensure_schema(); cutoff=(datetime.now(timezone.utc)-timedelta(minutes=minutes)).isoformat(timespec='seconds')
    with connect() as db:return [dict(r) for r in db.execute('SELECT * FROM service_runs WHERE started_at>=? ORDER BY started_at DESC',(cutoff,))]

def status_payload():
    ensure_schema(); recent=recent_runs();
    with connect() as db:
        current=db.execute('SELECT * FROM service_runs ORDER BY started_at DESC LIMIT 1').fetchone()
        last_fatal=db.execute("SELECT * FROM service_runs WHERE fatal_error IS NOT NULL ORDER BY started_at DESC LIMIT 1").fetchone()
    rapid=len(recent)>=RESTART_WARNING_COUNT
    return {'current':dict(current) if current else None,'recent_runs':recent,'restart_window_minutes':RESTART_WINDOW_MINUTES,'restart_count':len(recent),'restart_loop_warning':rapid,'last_fatal':dict(last_fatal) if last_fatal else None}

class ServiceRun:
    def __init__(self):
        ensure_schema();self.run_id='run-'+uuid.uuid4().hex[:20];self.closed=False;self.signal_name=None
    def start(self):
        with connect() as db:
            db.execute('INSERT INTO service_runs(run_id,started_at,pid,host,status) VALUES(?,?,?,?,?)',(self.run_id,now(),os.getpid(),socket.gethostname(),'running'))
            db.execute('INSERT INTO service_events(timestamp,level,event_type,message,run_id) VALUES(?,?,?,?,?)',(now(),'INFO','service_start',f'Service run {self.run_id} started',self.run_id))
        return self
    def note_signal(self,signum,frame=None):
        try:self.signal_name=signal.Signals(signum).name
        except Exception:self.signal_name=str(signum)
        raise KeyboardInterrupt
    def close(self,kind='clean',message='Shutdown complete',fatal_error=None):
        if self.closed:return
        self.closed=True;status='stopped' if kind in {'clean','signal'} else 'failed';level='INFO' if status=='stopped' else 'ERROR'
        with connect() as db:
            db.execute('UPDATE service_runs SET stopped_at=?,status=?,exit_kind=?,exit_message=?,fatal_error=? WHERE run_id=?',(now(),status,kind,message,fatal_error,self.run_id))
            db.execute('INSERT INTO service_events(timestamp,level,event_type,message,run_id) VALUES(?,?,?,?,?)',(now(),level,'service_stop' if status=='stopped' else 'service_failure',message,self.run_id))
    def install_signal_handlers(self):
        for sig in (signal.SIGTERM,signal.SIGINT): signal.signal(sig,self.note_signal)
        return self
