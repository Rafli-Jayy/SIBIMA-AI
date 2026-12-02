"""Event-driven refresh with screen-scoped polling fallback.

No database writes, notification synchronization, or auto-selection during refresh.
The event loop updates only the open screen. A slow query never queues another.
"""
from __future__ import annotations

import asyncio
import os
from contextvars import ContextVar
from datetime import datetime
from functools import partial
from app import session

POLLING = ContextVar('sibima_live_read', default=False)
EXPECTED_SESSION = ContextVar('sibima_live_session', default=None)


class Unavailable(Exception):
    """An authorized data source returned no usable snapshot."""
    def __init__(self,*,discard=False):
        super().__init__('Data tidak tersedia')
        self.discard=discard


AccessChanged = session.SessionRevoked


def interval():
    try:
        value=float(os.getenv('SIBIMA_LIVE_INTERVAL','1.5'))
        return min(60.,max(0.25,value)) if 0 < value < float('inf') else 0.
    except (ValueError,TypeError):
        return 1.5


def enabled():
    return interval()>0


def stamp():
    return datetime.now().strftime('%H:%M:%S')


def status(signal=None):
    mode='Event' if signal is not None and signal.listener_connected else 'Polling'
    return 'Live · '+mode+' · '+stamp()


def footer_hint(status_text,width,*,filter_action=False,reselect=False):
    """Status first; progressively shorten shortcuts, not the error itself."""
    from prompt_toolkit.utils import get_cwidth
    from .auth_workspace import fit_line
    if reselect:
        variants=('Data berubah · Enter pilih ulang · ↑↓ · Esc','Pilih ulang · Enter · Esc','Pilih ulang · Esc')
    else:
        status_text=str(status_text or '')
        if status_text.startswith('Live · '):
            short=' · '.join(status_text.split(' · ')[:2])
        elif status_text.startswith('Data lama'):
            short='Data lama'
        elif status_text.startswith('Data tidak tersedia'):
            short='Data tidak tersedia'
        elif status_text.startswith('Data belum lengkap'):
            short='Data belum lengkap'
        elif status_text.startswith('Auto-refresh'):
            short='Auto-refresh'
        else:
            short='Refresh'
        f=' · F Filter' if filter_action else ''
        f_short=' · F' if filter_action else ''
        variants=(status_text+' · ↑↓ Enter · PgUp/Dn · R · Esc'+f,
                  short+' · PgUp/Dn · R · Esc'+f_short,
                  status_text+' · R · Esc'+f_short,
                  short+' · ↑↓ · R · Esc'+f_short,
                  short+' · R/Esc'+f_short,
                  short+' · Esc', 'R · Esc')
    for item in variants:
        if get_cwidth(item)<=width:
            return item
    return fit_line(variants[-1],width)


def valid_rows(rows,key):
    if not isinstance(rows,list):
        raise Unavailable()
    try:
        keys=[r[key] for r in rows]
        valid=len(keys)==len(set(keys)) and all(k is not None and k not in ('back','refresh','filter') for k in keys)
    except (KeyError,TypeError):
        valid=False
    if not valid:raise Unavailable(discard=True)
    return rows


async def read(fn,*args,service=False,**kwargs):
    """A background-only read; never open a busy/result dialog."""
    result=await asyncio.to_thread(partial(fn,*args,**kwargs))
    if service:
        ok,result=result
        if not ok:
            raise Unavailable(discard=True)
    if result is None:
        raise Unavailable()
    return result


async def active_account(role=None):
    # When a real session exists, do not continue background reads for a
    # remotely disabled account. Dependency-injected views need no session.
    # Protected live tasks pin the original account. A logout/new login
    # during an await must not turn into an unscoped dependency-injected read.
    user=EXPECTED_SESSION.get()
    if user is None:
        user=session.get_user()
    if user is None:
        return
    await asyncio.to_thread(session.verify,role,expected_user=user)


async def quiet(loader):
    token=POLLING.set(True)
    try:
        await active_account()
        data=await loader()
        if data is None:
            raise Unavailable()
        return data
    finally:
        POLLING.reset(token)


async def poll(load,apply,fail,active,delay=None,wake=None):
    """Wake on DB event, manual R or fallback timeout; no overlapping reads."""
    base=interval() if delay is None else delay
    if base<=0:
        return
    wait=base
    while active():
        if wake is None:
            await asyncio.sleep(wait)
        else:
            try:
                await asyncio.wait_for(wake.wait(),timeout=wait)
                # Several commits (e.g. approval + notification) may arrive
                # together; combine them before reading the latest snapshot.
                await asyncio.sleep(.05 if wait==base else min(.25,wait))
            except asyncio.TimeoutError:
                pass
            wake.clear()
        if not active():
            return
        try:
            data=await load()
            if not active():
                return
            apply(data)
            wait=base
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            if not active():
                return
            fail(exc)
            wait=max(base,min(30.,wait*2))


async def page(view,title,initial,build,loader,*,default=None,stop_when=None):
    """Build choices + renderer from the same data. Return freshest snapshot.
    Old test/alternate views retain their manual refresh contract.
    """
    method=getattr(view,'live_page',None)
    if callable(method) and enabled():
        return await method(title,initial,build,loader,default=default,stop_when=stop_when)
    choices,renderer=build(initial)
    return await view.page(title,choices,renderer,default=default),initial


async def table(view,title,rows,loader,**kw):
    """Only use stable database keys, never a row number.
    Keep the controller's list synchronized with the visible selectable records.
    """
    method=getattr(view,'live_table',None)
    if callable(method) and enabled() and isinstance(rows,list):
        return await method(title,rows,loader,**kw)
    return await view.record_table(title,rows,**kw)


async def admin_read(is_admin,fn,*args,**kwargs):
    if not is_admin():
        raise AccessChanged()
    await active_account('admin')
    return await read(fn,*args,**kwargs)


def changed(old,new):
    if not isinstance(old,dict) or not isinstance(new,dict):return set()
    return {k for k,v in new.items() if v is not None and old.get(k) is not None and old[k]!=v}


def table_supported(view):
    return enabled() and callable(getattr(view,'live_table',None))


def find_row(rows,key,target):
    getter=key if callable(key) else lambda r:r[key]
    matches=[r for r in rows if getter(r)==target]
    if len(matches)!=1:
        raise Unavailable(discard=True)
    return matches[0]


async def detail(view,title,initial,loader,renderer,*,back='Kembali ke daftar'):
    """Live detail for an explicitly read-only screen; no confirmation actions."""
    return await page(view,title,initial,
        lambda data:([('back',back)],lambda w,b:renderer(data,w,b)),loader,default='back')
