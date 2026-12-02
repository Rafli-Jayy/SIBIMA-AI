"""Live-screen regression tests with real prompt_toolkit input, fake data sources."""
import asyncio
import os
import sys
import unittest
from types import SimpleNamespace
from dataclasses import replace
from unittest.mock import Mock, patch

from prompt_toolkit.input import create_pipe_input

from app.ui import live_refresh as live
from app.ui.admin_confirmation import ConfirmationWorkspace
from app.ui.admin_workspace import AdminDashboardWorkspace, Snapshot, line
from app.ui.auth_workspace import Field
from app.ui.student_workspace import StudentDashboardNavigator, StudentWorkspace
from app.ui.tutor_workspace import TutorDashboardNavigator, TutorWorkspace
from test_ui002_admin_workspace import Output, SUMMARY, SCHEDULE
from test_ui007a_student_workspace import fixture
from test_ui008_tutor_features import SNAP


async def until(predicate, timeout=3):
    async def loop():
        while not predicate():
            await asyncio.sleep(.01)
    await asyncio.wait_for(loop(), timeout)


def render(w, item=None, selected=False):
    return line('ID' if item is None else str(item['id']), w, 'title')


def build(data):
    return [('read', str(data)), ('other', 'Other'), ('back', 'Kembali')], lambda w,b: [[line(str(data),w,'title')]]


class RealScreenTests(unittest.TestCase):
    def setUp(self):
        p=patch.dict(os.environ, {'SIBIMA_LIVE_INTERVAL':'.25'})
        p.start()
        self.addCleanup(p.stop)

    def run_screen(self, flow, drive, cls=ConfirmationWorkspace):
        with create_pipe_input() as inp:
            w=cls('Demo',input=inp,output=Output(36,108),motion_enabled=False)
            async def start(view):
                task=asyncio.create_task(flow(view))
                driver=asyncio.create_task(drive(view,inp))
                try:
                    await asyncio.wait_for(asyncio.gather(task,driver),8)
                    return task.result()
                finally:
                    task.cancel()
                    driver.cancel()
                    await asyncio.gather(task,driver,return_exceptions=True)
            return w.run(start)

    def test_menu_updates_keep_focus_and_return_latest(self):
        state={'value':1}
        async def load():return state['value']
        async def flow(view):
            return await live.page(view,'TEST',1,build,load,default='other')
        async def drive(w,inp):
            await until(lambda:w.live_status is not None)
            state['value']=4
            await until(lambda:w.choices[0]==('read','4'))
            self.assertEqual(w.choices[w.index][0],'other')
            inp.send_text('\r')
        self.assertEqual(self.run_screen(flow,drive),('other',4))

    def test_table_reorder_removal_requires_reselection(self):
        rows=[{'id':1},{'id':2}]
        state={'rows':rows[:]}
        async def load():return state['rows'][:]
        async def flow(view):
            return await live.table(view,'TEST',rows,load,key='id',renderer=render,initial=2)
        async def drive(w,inp):
            await until(lambda:w.live_status is not None)
            state['rows']=[{'id':3},{'id':1},{'id':2}]
            await until(lambda:len(w.table_data)==3)
            self.assertEqual(w.choices[w.index][0],2)
            state['rows']=[{'id':3},{'id':1}]
            await until(lambda:len(w.table_data)==2)
            self.assertTrue(w.live_reselect)
            self.assertEqual(rows,state['rows'])
            inp.send_text('\r')
            await until(lambda:not w.live_reselect)
            self.assertTrue(w.table_active)
            inp.send_text('\r')
        self.assertEqual(self.run_screen(flow,drive),1)

    def test_empty_to_records_is_not_implicit_selection(self):
        rows=[]
        state={'rows':[]}
        async def load():return state['rows'][:]
        async def flow(view):
            return await live.table(view,'TEST',rows,load,key='id',renderer=render)
        async def drive(w,inp):
            await until(lambda:w.live_status is not None)
            self.assertFalse(w.table_data)
            state['rows']=[{'id':9}]
            await until(lambda:bool(w.table_data))
            self.assertTrue(w.live_reselect)
            inp.send_text('\r')
            await until(lambda:not w.live_reselect)
            self.assertTrue(w.table_active)
            inp.send_text('\r')
        self.assertEqual(self.run_screen(flow,drive),9)

    def test_outage_recovery_manual_wake_without_leaving(self):
        state={'failed':True}
        async def load():
            if state['failed']:raise RuntimeError('private error')
            return 2
        async def flow(w):
            return await live.page(w,'TEST',1,build,load,default='other')
        async def drive(w,inp):
            await until(lambda:(w.live_status or '').startswith('Data lama'))
            self.assertEqual(w.choices[0],('read','1'))
            self.assertNotIn('private',w.live_status)
            state['failed']=False
            inp.send_text('r')
            await until(lambda:w.choices[0]==('read','2'))
            self.assertEqual(w.choices[w.index][0],'other')
            inp.send_text('\r')
        self.assertEqual(self.run_screen(flow,drive),('other',2))

    def test_denied_read_hides_protected_rows_then_restores(self):
        rows=[{'id':1}]
        state={'allowed':False}
        def repo():return (True,[{'id':2}]) if state['allowed'] else (False,'private')
        async def flow(w):
            return await live.table(w,'TEST',rows,lambda:live.read(repo,service=True),key='id',renderer=render)
        async def drive(w,inp):
            await until(lambda:w.live_discard)
            self.assertEqual(rows,[])
            self.assertEqual(w.table_data,[])
            self.assertEqual(w.choices,[('back','Kembali')])
            state['allowed']=True
            inp.send_text('r')
            await until(lambda:not w.live_discard)
            self.assertEqual(rows,[{'id':2}])
            self.assertTrue(w.live_reselect)
            inp.send_text('\r')
            await until(lambda:not w.live_reselect)
            inp.send_text('\r')
        self.assertEqual(self.run_screen(flow,drive),2)

    def test_form_input_not_interrupted_or_polled(self):
        calls=[]
        async def load():
            calls.append(1)
            return 2
        async def flow(w):
            await live.page(w,'TEST',1,build,load)
            return await w.form('INPUT',[Field('name','Nama')])
        async def drive(w,inp):
            await until(lambda:bool(calls))
            inp.send_text('\r')
            await until(lambda:w.mode=='form')
            count=len(calls)
            inp.send_text('unsaved draft')
            await until(lambda:w.form_fields['name'].text=='unsaved draft')
            await asyncio.sleep(.6)
            self.assertEqual(len(calls),count)
            self.assertEqual(w.form_fields['name'].text,'unsaved draft')
            inp.send_text('\r')
        self.assertEqual(self.run_screen(flow,drive),{'name':'unsaved draft'})

    def test_access_changed_closes_screen(self):
        async def load():raise live.AccessChanged()
        async def flow(w):return await live.page(w,'TEST',1,build,load)
        async def drive(w,inp):
            await until(lambda:w.live_status is not None)
        self.assertEqual(self.run_screen(flow,drive),(None,1))

    def test_onboarding_status_transition_returns_refresh(self):
        async def flow(w):
            async def load():return False
            return await live.page(w,'ONBOARDING',True,build,load,stop_when=lambda waiting:not waiting)
        async def drive(w,inp):
            await until(lambda:w.live_status is not None)
        self.assertEqual(self.run_screen(flow,drive),('refresh',True))

    def test_student_and_tutor_dashboards_update_unread_counts(self):
        for cls,nav,initial,args in [
            (StudentWorkspace,StudentDashboardNavigator,fixture(),({'id':22},[])),
            (TutorWorkspace,TutorDashboardNavigator,SNAP,({'id':21},)),
        ]:
            with self.subTest(role=cls.__name__):
                state={'snapshot':initial}
                navigator=nav(load=lambda *a:state['snapshot'])
                async def flow(w):return await navigator.choose(w,*args)
                async def drive(w,inp):
                    await until(lambda:w.live_status is not None)
                    chosen=w.choices[w.index][0]
                    state['snapshot']=replace(initial,unread=9)
                    await until(lambda:any('9 belum dibaca' in l for k,l in w.choices if k=='notifikasi'))
                    self.assertEqual(w.choices[w.index][0],chosen)
                    inp.send_text('\r')
                self.assertIsNotNone(self.run_screen(flow,drive,cls))

    def test_admin_dashboard_live_refresh(self):
        state={'data':Snapshot(SUMMARY,SCHEDULE)}
        with create_pipe_input() as inp:
            w=AdminDashboardWorkspace('Demo',load=lambda:state['data'],input=inp,output=Output(36,108),motion_enabled=False)
            async def drive():
                try:
                    await until(lambda:not w.loading)
                    chosen=w.index
                    state['data']=Snapshot(dict(SUMMARY,siswa_aktif=99),SCHEDULE)
                    await until(lambda:w.snapshot.summary['siswa_aktif']==99)
                    self.assertEqual(w.index,chosen)
                    self.assertIn('siswa_aktif',w.metrics_changed)
                    self.assertTrue(w.live_status.startswith('Live'))
                    inp.send_text('\r')
                    # Enter may open a home submenu; use Esc from there, then exit.
                    await asyncio.sleep(.05)
                    w.app.exit(result='tested')
                except Exception as exc:
                    w.app.exit(exception=exc)
            def start():
                w.live_wake=asyncio.Event()
                w.app.create_background_task(w._fetch())
                w.app.create_background_task(w._live())
                w.app.create_background_task(drive())
            self.assertEqual(w.app.run(pre_run=start),'tested')


class PollTests(unittest.IsolatedAsyncioTestCase):
    async def test_slow_poll_is_sequential(self):
        current=maximum=0
        applied=[]
        async def load():
            nonlocal current,maximum
            current+=1
            maximum=max(maximum,current)
            await asyncio.sleep(.04)
            current-=1
            return len(applied)
        await live.poll(load,applied.append,self.fail,lambda:len(applied)<3,delay=.01)
        self.assertEqual(maximum,1)
        self.assertEqual(applied,[0,1,2])

    async def test_revoked_real_session_stops_background_read(self):
        from app import session
        original=session.get_user()
        session.set_user({'id':23,'role':'admin','status':'aktif'})
        repo=SimpleNamespace(user_repo=SimpleNamespace(cari_by_id=Mock(return_value={'id':23,'role':'admin','status':'nonaktif'})))
        loader=Mock()
        try:
            with patch.dict(sys.modules,{'app.repositories':repo}):
                with self.assertRaises(live.AccessChanged):
                    await live.admin_read(lambda:True,loader)
            loader.assert_not_called()
            self.assertIsNone(session.get_user())
        finally:
            session.set_user(original)

    async def test_disable_and_invalid_keys(self):
        calls=[]
        with patch.dict(os.environ,{'SIBIMA_LIVE_INTERVAL':'0'}):
            await live.poll(lambda:calls.append(1),self.fail,self.fail,lambda:True)
        self.assertEqual(calls,[])
        with self.assertRaises(live.Unavailable):
            live.valid_rows([{'id':1},{'id':1}],'id')
        with self.assertRaises(live.Unavailable):
            live.find_row([{'id':1}],'id',2)


if __name__=='__main__':
    unittest.main()
