"""SIBIMA UI009B: check publisher/worker/wakeup using simulated PostgreSQL."""
from __future__ import annotations

import asyncio
from contextlib import contextmanager
import os
from queue import Empty, Queue
from threading import Lock
from time import monotonic
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from prompt_toolkit.input import create_pipe_input
from app import realtime
from app.ui import live_refresh as live
from app.ui.admin_confirmation import ConfirmationWorkspace
from app.ui.admin_workspace import AdminDashboardWorkspace, Snapshot
from app.ui.auth_workspace import Field
from app.ui.student_workspace import StudentWorkspace
from app.ui.tutor_workspace import TutorWorkspace
from test_ui002_admin_workspace import Output, SUMMARY, SCHEDULE
from test_ui009_live_refresh import until, build


class CommitConn:
    """Model the separate business and notification transactions explicitly."""
    def __init__(self, bus=None, commit_error=False, notify_error=False):
        self.bus=bus
        self.commit_error=commit_error
        self.notify_error=notify_error
        self.calls=[]
        self.broken=False
        self.pending=None

    def commit(self):
        self.calls.append('business_commit')
        if self.commit_error:raise RuntimeError('business failed')

    @contextmanager
    def transaction(self):
        self.calls.append('notify_begin')
        try:
            yield
        except BaseException:
            self.calls.append('notify_rollback')
            self.pending=None
            raise
        else:
            self.calls.append('notify_commit')
            if self.bus and self.pending:self.bus.publish(*self.pending)

    def execute(self,sql,args):
        self.calls.append((sql,args))
        if self.notify_error:raise RuntimeError('notify failed')
        self.pending=args


class ListenerConn:
    def __init__(self,bus,db='sibima_db'):
        self.bus=bus
        self.db=db
        self.queue=Queue()
        self.closed=False
        self.channel=None
        self.commands=[]

    def __enter__(self):return self
    def __exit__(self,*args):
        self.closed=True
        with self.bus.lock:
            if self in self.bus.listeners:self.bus.listeners.remove(self)
    @contextmanager
    def cursor(self):yield self
    def fetchone(self):return (self.db,)
    def execute(self,sql):
        self.commands.append(sql)
        if sql.startswith('LISTEN '):
            self.channel=sql.split()[1]
            with self.bus.lock:self.bus.listeners.append(self)
    def notifies(self,*,timeout,stop_after):
        try:item=self.queue.get(timeout=timeout)
        except Empty:return
        if isinstance(item,Exception):raise item
        yield item


class Bus:
    def __init__(self):
        self.lock=Lock()
        self.listeners=[]
        self.created=[]
    def connect(self,db='sibima_db'):
        conn=ListenerConn(self,db)
        self.created.append(conn)
        return conn
    def publish(self,channel,payload):
        with self.lock:
            for conn in list(self.listeners):
                if conn.channel==channel:
                    conn.queue.put(SimpleNamespace(channel=channel,payload=payload))


class PublisherTests(unittest.TestCase):
    def test_commit_precedes_generic_notification(self):
        conn=CommitConn()
        with patch.dict(os.environ,{'SIBIMA_NO_REALTIME':'0'}):
            realtime.commit_and_notify(conn)
        self.assertEqual(conn.calls,[
            'business_commit','notify_begin',
            ('SELECT pg_notify(%s, %s)',('sibima_ui_v1','changed')),
            'notify_commit'])
    def test_failed_business_commit_never_notifies(self):
        conn=CommitConn(commit_error=True)
        with self.assertRaises(RuntimeError):
            realtime.commit_and_notify(conn)
        self.assertEqual(conn.calls,['business_commit'])
    def test_failed_notification_does_not_reverse_business_commit(self):
        conn=CommitConn(notify_error=True)
        with patch.dict(os.environ,{'SIBIMA_NO_REALTIME':'0'}):
            realtime.commit_and_notify(conn)
        self.assertEqual(conn.calls[0],'business_commit')
        self.assertEqual(conn.calls[-1],'notify_rollback')
        self.assertEqual(conn.calls.count('business_commit'),1)
    def test_noop_or_disabled_does_not_notify(self):
        conn=CommitConn()
        realtime.commit_and_notify(conn,changed=False)
        self.assertEqual(conn.calls,['business_commit'])
        conn=CommitConn()
        with patch.dict(os.environ,{'SIBIMA_NO_REALTIME':'1'}):
            realtime.commit_and_notify(conn)
        self.assertEqual(conn.calls,['business_commit'])


class EventTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        p=patch.dict(os.environ,{'SIBIMA_NO_REALTIME':'0'})
        p.start()
        self.addCleanup(p.stop)

    async def test_one_commit_wakes_two_terminals_before_fallback(self):
        bus=Bus()
        signals=[realtime.ChangeSignal(),realtime.ChangeSignal()]
        tasks=[asyncio.create_task(realtime.listen_changes(s,connect=bus.connect)) for s in signals]
        polls=[]
        try:
            await until(lambda:all(s.listener_connected for s in signals))
            for s in signals:s.wake.clear()
            state={'value':1}
            seen=[[],[]]
            async def load():return state['value']
            for i,s in enumerate(signals):
                polls.append(asyncio.create_task(live.poll(load,seen[i].append,self.fail,
                    lambda i=i:not seen[i],delay=5,wake=s.wake)))
            await asyncio.sleep(.03)
            start=monotonic()
            state['value']=9
            await asyncio.to_thread(realtime.commit_and_notify,CommitConn(bus))
            await asyncio.wait_for(asyncio.gather(*polls),1.5)
            self.assertEqual(seen,[[9],[9]])
            self.assertLess(monotonic()-start,1.5)
            self.assertTrue(all(s.version==2 for s in signals))
        finally:
            for task in polls+tasks:task.cancel()
            await asyncio.gather(*polls,*tasks,return_exceptions=True)
        self.assertTrue(all(c.closed for c in bus.created))

    async def test_wrong_database_never_subscribes(self):
        bus=Bus()
        signal=realtime.ChangeSignal()
        task=asyncio.create_task(realtime.listen_changes(signal,connect=lambda:bus.connect('bimbel_db')))
        try:
            await until(lambda:signal.listener_error is not None)
            self.assertFalse(signal.listener_connected)
            self.assertEqual(bus.created[0].commands,['SELECT current_database()'])
            self.assertEqual(bus.listeners,[])
        finally:
            task.cancel()
            await asyncio.gather(task,return_exceptions=True)

    async def test_reconnect_marks_snapshot_for_refresh(self):
        bus=Bus()
        signal=realtime.ChangeSignal()
        with patch.object(realtime,'RETRY_MIN',.05):
            task=asyncio.create_task(realtime.listen_changes(signal,connect=bus.connect))
            try:
                await until(lambda:signal.listener_connected)
                initial=signal.version
                signal.wake.clear()
                bus.created[0].queue.put(RuntimeError('private network error'))
                await until(lambda:len(bus.created)>=2 and signal.listener_connected)
                self.assertGreater(signal.version,initial)
                self.assertTrue(signal.wake.is_set())
                self.assertIsNone(signal.listener_error)
            finally:
                task.cancel()
                await asyncio.gather(task,return_exceptions=True)

    async def test_polling_still_works_when_listener_disabled(self):
        sig=realtime.ChangeSignal()
        connect=Mock()
        with patch.dict(os.environ,{'SIBIMA_NO_REALTIME':'true'}):
            await realtime.listen_changes(sig,connect=connect)
        connect.assert_not_called()
        seen=[]
        async def load():return 'fresh'
        await live.poll(load,seen.append,self.fail,lambda:not seen,delay=.02,wake=sig.wake)
        self.assertEqual(seen,['fresh'])


class RealUIEventTests(unittest.TestCase):
    def test_event_updates_each_role_workspace_without_form_interrupt(self):
        for cls in (ConfirmationWorkspace,StudentWorkspace,TutorWorkspace):
            with self.subTest(role=cls.__name__),create_pipe_input() as inp:
                bus=Bus()
                state={'value':1}
                calls=[]
                w=cls('Demo',input=inp,output=Output(36,108),motion_enabled=False)
                async def load():
                    calls.append(state['value'])
                    return state['value']
                async def flow(view):
                    action,data=await live.page(view,'TEST',1,build,load,default='other')
                    self.assertEqual((action,data),('other',2))
                    return await view.form('FORM',[Field('name','Nama')])
                async def drive(view):
                    await until(lambda:view.live_status is not None and 'Event' in view.live_status)
                    start=monotonic()
                    state['value']=2
                    await asyncio.to_thread(realtime.commit_and_notify,CommitConn(bus))
                    await until(lambda:view.choices[0]==('read','2'),timeout=1.5)
                    self.assertLess(monotonic()-start,1.5)
                    self.assertEqual(view.choices[view.index][0],'other')
                    inp.send_text('\r')
                    await until(lambda:view.mode=='form')
                    inp.send_text('draft')
                    await until(lambda:view.form_fields['name'].text=='draft')
                    before=len(calls)
                    await asyncio.to_thread(realtime.commit_and_notify,CommitConn(bus))
                    await asyncio.sleep(.2)
                    self.assertEqual(len(calls),before)
                    self.assertEqual(view.form_fields['name'].text,'draft')
                    inp.send_text('\r')
                async def controller(view):
                    results=await asyncio.wait_for(asyncio.gather(flow(view),drive(view)),8)
                    return results[0]
                with patch.dict(os.environ,{'SIBIMA_LIVE_INTERVAL':'5','SIBIMA_NO_REALTIME':'0'}), patch.object(realtime,'_default_connect',bus.connect):
                    self.assertEqual(w.run(controller),{'name':'draft'})
                self.assertTrue(all(c.closed for c in bus.created))

    def test_actual_admin_dashboard_uses_event_wakeup(self):
        bus=Bus()
        state={'snap':Snapshot(SUMMARY,SCHEDULE)}
        with create_pipe_input() as inp:
            w=AdminDashboardWorkspace('Demo',load=lambda:state['snap'],input=inp,output=Output(36,108),motion_enabled=False)
            original=w._fetch
            async def drive():
                try:
                    await until(lambda:not w.loading and 'Event' in (w.live_status or ''))
                    state['snap']=Snapshot(dict(SUMMARY,siswa_aktif=99),SCHEDULE)
                    await asyncio.to_thread(realtime.commit_and_notify,CommitConn(bus))
                    await until(lambda:w.snapshot.summary['siswa_aktif']==99,timeout=1.5)
                    self.assertIn('siswa_aktif',w.metrics_changed)
                    w.app.exit(result='tested')
                except Exception as exc:
                    w.app.exit(exception=exc)
            async def fetch():
                await original()
                w.app.create_background_task(drive())
            with patch.dict(os.environ,{'SIBIMA_LIVE_INTERVAL':'5','SIBIMA_NO_REALTIME':'0'}), patch.object(realtime,'_default_connect',bus.connect),patch.object(w,'_fetch',fetch):
                self.assertEqual(w.run(),'tested')
        self.assertTrue(all(c.closed for c in bus.created))


if __name__=='__main__':
    unittest.main()
