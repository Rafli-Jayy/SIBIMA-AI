"""SIBIMA-AI UI change hints over PostgreSQL LISTEN/NOTIFY.

The payload is intentionally empty of business data. Every UI still re-reads
its authorized snapshot. No triggers, new tables, or changes to transaction
decisions. Synchronous psycopg listener runs on a daemon thread so the
Windows prompt_toolkit event loop does not need to be replaced.
"""
from __future__ import annotations

import asyncio
import os
import threading
from time import monotonic

CHANNEL = "sibima_ui_v1"
PAYLOAD = "changed"
NOTIFY_TIMEOUT = 0.25
CONNECT_TIMEOUT = 3
RETRY_MIN = 2.0
RETRY_MAX = 60.0


def events_enabled():
    return os.getenv('SIBIMA_NO_REALTIME','').strip().lower() not in ('1','true','yes')


def commit_and_notify(conn, *, changed=True):
    """Commit the existing business transaction, THEN send a best-effort hint.

    Sending on a separate short transaction protects the already-committed
    business operation from a notification/queue/network failure. No
    notification is issued if the original commit raises. Polling covers
    missing hints and SQL changes made outside this application's repositories.
    """
    conn.commit()
    if not changed or not events_enabled():
        return
    try:
        with conn.transaction():
            conn.execute("SELECT pg_notify(%s, %s)", (CHANNEL, PAYLOAD))
    except Exception:
        # transaction() rolls back the notification transaction, not the
        # business data. Do not report a committed write as a failed write.
        # An unusable connection is closed so the pool can replace it; this
        # also prevents its context manager from attempting another commit.
        try:
            if conn.broken:
                conn.close()
        except Exception:
            pass


class ChangeSignal:
    """Thread-safe delivery via loop.call_soon_threadsafe; coalesced wake-ups."""
    def __init__(self):
        self.wake=asyncio.Event()
        self.version=0
        self.listener_connected=False
        self.listener_error=None

    def mark(self):
        self.version+=1
        self.wake.set()

    def connected(self):
        self.listener_connected=True
        self.listener_error=None
        # Re-read after reconnect to catch events missed while offline.
        self.mark()

    def disconnected(self,error_class):
        self.listener_connected=False
        self.listener_error=error_class


def _default_connect():
    # Lazy import: existing app configuration continues to select the same DB.
    from app.db import conninfo
    import psycopg
    return psycopg.connect(conninfo,autocommit=True,connect_timeout=CONNECT_TIMEOUT)


def _receive(signal,loop,stop,connect):
    failures=0

    def ui(method,*args):
        if stop.is_set():
            return
        try:
            loop.call_soon_threadsafe(method,*args)
        except RuntimeError:
            stop.set()

    while not stop.is_set():
        connected_at=None
        try:
            with connect() as conn:
                if stop.is_set():
                    break
                # Never subscribe to the original SIBIMA database by mistake.
                with conn.cursor() as cur:
                    cur.execute('SELECT current_database()')
                    if cur.fetchone()[0]!='sibima_db':
                        raise RuntimeError('Database listener tidak sesuai.')
                conn.execute(f'LISTEN {CHANNEL}')
                connected_at=monotonic()
                ui(signal.connected)
                while not stop.is_set():
                    for notice in conn.notifies(timeout=NOTIFY_TIMEOUT,stop_after=1):
                        if stop.is_set():
                            break
                        if notice.channel==CHANNEL:
                            failures=0
                            ui(signal.mark)
        except Exception as exc:
            if stop.is_set():
                break
            ui(signal.disconnected,type(exc).__name__)
            if connected_at is not None and monotonic()-connected_at>=15:
                failures=0
            failures+=1
            stop.wait(min(RETRY_MAX,RETRY_MIN*2**min(failures-1,5)))


async def listen_changes(signal, *, connect=None):
    """One listener per active workspace; cancellable, never writes to stdout."""
    if not events_enabled():
        return
    loop=asyncio.get_running_loop()
    stop=threading.Event()
    worker=threading.Thread(target=_receive,
        args=(signal,loop,stop,connect or _default_connect),
        name='sibima-ui-listen',daemon=True)
    worker.start()
    try:
        await asyncio.Future()
    finally:
        stop.set()
        # Normal LISTEN wait is only 250 ms. Bound teardown even if an
        # initial network connect is stuck; the daemon closes when it returns.
        await asyncio.to_thread(worker.join,0.35)
        signal.listener_connected=False
