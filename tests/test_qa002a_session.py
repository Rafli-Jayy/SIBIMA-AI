"""QA002A: session checks on real Prompt Toolkit screens, never a live DB."""
import asyncio
import ast
from pathlib import Path
import os
import sys
import time
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from prompt_toolkit.input import create_pipe_input

from app import session
from app.ui import session_gate, session_notice, live_refresh as live
from app.ui.admin_confirmation import ConfirmationWorkspace
from app.ui.admin_workspace import AdminDashboardWorkspace, load_snapshot, line
from app.ui.auth_workspace import Field
from app.ui.student_workspace import StudentWorkspace, _loader
from app.ui.tutor_workspace import TutorWorkspace, _load
from test_ui002_admin_workspace import Output, SUMMARY, SCHEDULE
from test_ui009_live_refresh import until


ROLES = (('admin', ConfirmationWorkspace), ('siswa', StudentWorkspace), ('tutor', TutorWorkspace))


def user(role='admin', **kw):
    return {'id':11, 'role':role, 'status':'aktif', 'email_verified':True,
            'nama_lengkap':'QA Demo', **kw}


def page(view):
    return view.page('TERLINDUNGI',[('read','Baca'),('logout','Logout')],
                     lambda w,b:[[line('Data terbatas',w,'title')]])


class SessionTests(unittest.TestCase):
    def setUp(self):
        self.addCleanup(session.logout)
        self.repo=SimpleNamespace(cari_by_id=Mock())
        fake=SimpleNamespace(user_repo=self.repo)
        p=patch.dict(sys.modules,{'app.repositories':fake})
        p.start()
        self.addCleanup(p.stop)

    def test_active_roles_and_expected_id(self):
        for role,_ in ROLES:
            with self.subTest(role=role):
                current=user(role)
                session.set_user(current)
                actual=user(role,nama_lengkap='Terbaru')
                self.repo.cari_by_id.return_value=actual
                self.assertIs(session.verify(role,expected_id=11),actual)
                self.assertIs(session.get_user(),current)
        with self.assertRaises(session.SessionRevoked):
            session.verify('tutor',expected_id=99)
        self.assertIsNotNone(session.get_user())

    def test_no_valid_session_does_not_query(self):
        for current in (None, {'id':True,'role':'admin','status':'aktif'},
                         user(status='nonaktif')):
            with self.subTest(current=current):
                session.set_user(current)
                with self.assertRaises(session.SessionRevoked):
                    session.verify('admin')
        self.repo.cari_by_id.assert_not_called()

    def test_all_revocation_reasons_clear_only_current_session(self):
        for actual in (None,user(status='nonaktif'),user(status='ditolak'),
                       user('tutor'),
                       user(must_change_password=True),user(id=12)):
            with self.subTest(actual=actual):
                session.set_user(user())
                self.repo.cari_by_id.return_value=actual
                with self.assertRaises(session.SessionRevoked):
                    session.verify('admin')
                self.assertIsNone(session.get_user())

    def test_pending_student_only_on_explicit_onboarding(self):
        pending=user('siswa',status='menunggu_konfirmasi')
        self.repo.cari_by_id.return_value=pending
        session.set_user(pending)
        self.assertEqual(session.verify('siswa',allow_pending_student=True)['status'],
                         'menunggu_konfirmasi')
        with self.assertRaises(session.SessionRevoked):
            session.verify('siswa')
        self.assertIsNone(session.get_user())
        session.set_user(user('siswa'))
        with self.assertRaises(session.SessionRevoked):
            session.verify('siswa',allow_pending_student=True)
        session.set_user(pending)
        self.repo.cari_by_id.return_value=user('siswa')
        self.assertEqual(session.verify('siswa',allow_pending_student=True)['status'],'aktif')

    def test_unverified_pending_and_reset_password_are_blocked(self):
        pending=user('siswa',status='menunggu_konfirmasi')
        session.set_user(pending)
        self.repo.cari_by_id.return_value=dict(pending,email_verified=False)
        with self.assertRaises(session.SessionRevoked):
            session.verify('siswa',allow_pending_student=True)
        self.assertIsNone(session.get_user())

    def test_database_error_is_safe_and_distinct(self):
        session.set_user(user())
        self.repo.cari_by_id.side_effect=RuntimeError('private connection details')
        with self.assertRaises(session.SessionUnavailable) as exc:
            session.verify('admin')
        self.assertNotIn('private',str(exc.exception))
        self.assertIsNone(session.get_user())

    def test_late_lookup_cannot_logout_a_new_login(self):
        old=user()
        new=user('tutor',id=12)
        session.set_user(old)
        def lookup(_):
            session.set_user(new)
            return None
        self.repo.cari_by_id.side_effect=lookup
        with self.assertRaises(session.SessionRevoked):
            session.verify('admin',expected_user=old)
        self.assertIs(session.get_user(),new)

    def test_notice_distinguishes_connection_and_revocation(self):
        with patch.object(session_notice,'show_session_notice') as show:
            session_notice.show_session_ended(session.SessionRevoked())
            self.assertEqual(show.call_args.args[0],'SESI BERAKHIR')
            session_notice.show_session_ended(session.SessionUnavailable())
            self.assertEqual(show.call_args.args[0],'SESI TIDAK TERVERIFIKASI')
            self.assertEqual(show.call_args.kwargs['kind'],'warning')


class RoutingTests(unittest.TestCase):
    def setUp(self):
        self.addCleanup(session.logout)

    def controller(self,module,**env):
        path=Path(__file__).resolve().parents[1]/'app/ui'/module
        tree=ast.parse(path.read_text(encoding='utf-8'))
        fn=next(n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name=='jalankan')
        exec(compile(ast.Module(body=[fn],type_ignores=[]),str(path),'exec'),env)
        return env['jalankan']

    def test_revocation_before_ai_dispatch(self):
        # No imports of real CLI, DB, Gemini or SMTP: execute the actual
        # role controllers with only their adapters mocked.
        for role,module in (('admin','menu_admin.py'),('siswa','menu_siswa.py'),('tutor','menu_tutor.py')):
            with self.subTest(role=role):
                current=user(role)
                session.set_user(current)
                nav=Mock()
                nav.choose.return_value='ai'
                nav.run.return_value='ai'
                ai_handler=Mock()
                repo=SimpleNamespace(cari_by_id=Mock(side_effect=(
                    [current,None] if role!='siswa' else [None])))
                view_factory=Mock(return_value=nav)
                env=dict(session=session,AdminDashboardNavigator=view_factory,
                         StudentDashboardNavigator=view_factory,TutorDashboardNavigator=view_factory,
                         _pengguna_siswa=lambda:current,_ambil_pendaftaran=lambda _:[],
                         psycopg=SimpleNamespace(Error=OSError),
                         show_session_notice=Mock(),show_logout=Mock())
                fn=self.controller(module,**env)
                with patch.dict(sys.modules,{'app.repositories':SimpleNamespace(user_repo=repo),
                                             'app.services.ai_service':SimpleNamespace(buka_ai=ai_handler)}):
                    with self.assertRaises(session.SessionRevoked):
                        fn()
                ai_handler.assert_not_called()
                self.assertIsNone(session.get_user())

    def test_login_boundary_notices_and_clears_session_on_revocation(self):
        current=user()
        auth=Mock()
        view=Mock()
        view.run.side_effect=[current,None]
        dashboard=SimpleNamespace(jalankan=Mock(side_effect=session.SessionRevoked()))
        modules={'app.services':SimpleNamespace(auth_service=auth),
                 'app.repositories':SimpleNamespace(user_repo=SimpleNamespace(cari_by_id=Mock())),
                 'app.ui.menu_admin':dashboard}
        fn=self.controller('menu_auth.py',AuthController=Mock(),AuthWorkspace=lambda:view)
        with patch.dict(sys.modules,modules),patch.object(session_notice,'show_session_ended') as notice:
            notice.side_effect=lambda reason:self.assertIsNone(session.get_user())
            fn()
        dashboard.jalankan.assert_called_once_with()
        notice.assert_called_once()
        self.assertIsInstance(notice.call_args.args[0],session.SessionRevoked)
        self.assertIsNone(session.get_user())


class PinnedLiveTests(unittest.IsolatedAsyncioTestCase):
    async def test_old_live_task_does_not_read_under_replacement_session(self):
        old=user('siswa')
        session.set_user(old)
        token=live.EXPECTED_SESSION.set(old)
        loader=Mock()
        replacement=user('siswa',id=22)
        session.set_user(replacement)
        try:
            with self.assertRaises(session.SessionRevoked):
                await live.quiet(loader)
            loader.assert_not_called()
            self.assertIs(session.get_user(),replacement)
        finally:
            live.EXPECTED_SESSION.reset(token)
            session.logout()


class LoaderTests(unittest.TestCase):
    def test_initial_and_manual_loads_do_not_read_protected_rows(self):
        for role,loader in (('admin',lambda:load_snapshot()),
                 ('siswa',lambda:_loader(user('siswa'),[])),
                 ('tutor',lambda:_load(user('tutor')))):
            with self.subTest(role=role):
                current=user(role)
                session.set_user(current)
                fake=SimpleNamespace(
                    user_repo=SimpleNamespace(cari_by_id=Mock(return_value=user(role,status='nonaktif'))),
                    admin_dashboard_repo=SimpleNamespace(ringkasan_admin=Mock(),jadwal_hari_ini_admin=Mock()),
                    student_dashboard_repo=SimpleNamespace(ringkasan_siswa=Mock()),
                    tutor_dashboard_repo=SimpleNamespace(ringkasan_tutor=Mock(),jadwal_mingguan_tutor=Mock()))
                with patch.dict(sys.modules,{'app.repositories':fake}):
                    with self.assertRaises(session.SessionRevoked):
                        loader()
                    with self.assertRaises(session.SessionRevoked):
                        loader()
                fake.admin_dashboard_repo.ringkasan_admin.assert_not_called()
                fake.student_dashboard_repo.ringkasan_siswa.assert_not_called()
                fake.tutor_dashboard_repo.ringkasan_tutor.assert_not_called()
                self.assertIsNone(session.get_user())


class RealScreenTests(unittest.TestCase):
    def setUp(self):
        self.addCleanup(session.logout)
        env=patch.dict(os.environ,{'SIBIMA_LIVE_INTERVAL':'0','SIBIMA_NO_REALTIME':'1'})
        env.start()
        self.addCleanup(env.stop)

    def run_screen(self,role,cls,flow,drive=None,*,pending=False,interval=.06):
        current=user(role,status='menunggu_konfirmasi' if pending else 'aktif')
        session.set_user(current)
        state={'row':dict(current)}
        repo=SimpleNamespace(user_repo=SimpleNamespace(cari_by_id=lambda _:state['row']))
        with patch.dict(sys.modules,{'app.repositories':repo}), patch.object(session_gate,'CHECK_INTERVAL',interval), create_pipe_input() as inp:
            w=cls('QA Demo',input=inp,output=Output(24,80),motion_enabled=False,
                  protect_session=True,allow_pending_student=pending)
            async def start(view):
                if drive is not None:
                    async def controller():
                        try:
                            await drive(view,inp,state)
                        except Exception as exc:
                            if not view.app.is_done:
                                view.app.exit(exception=exc)
                    view.app.create_background_task(controller())
                return await flow(view,state)
            return w.run(start)

    def test_initial_gate_before_controller(self):
        for role,cls in ROLES:
            with self.subTest(role=role), create_pipe_input() as inp:
                session.set_user(user(role))
                fake=SimpleNamespace(user_repo=SimpleNamespace(cari_by_id=Mock(return_value=None)))
                w=cls('QA Demo',input=inp,output=Output(24,80),motion_enabled=False,protect_session=True)
                controller=Mock()
                with patch.dict(sys.modules,{'app.repositories':fake}):
                    with self.assertRaises(session.SessionRevoked):w.run(controller)
                controller.assert_not_called()
                self.assertIsNone(session.get_user())

    def test_idle_watchdog_revokes_every_role_even_with_realtime_off(self):
        for role,cls in ROLES:
            async def flow(w,state):return await page(w)
            async def drive(w,inp,state):
                await until(lambda:w.mode=='menu')
                state['row']=user(role,status='nonaktif')
            with self.subTest(role=role):
                with self.assertRaises(session.SessionRevoked):
                    self.run_screen(role,cls,flow,drive)
                self.assertIsNone(session.get_user())

    def test_form_submit_rechecked_before_service_even_without_watchdog_tick(self):
        work=Mock()
        for role,cls in ROLES:
            async def flow(w,state):
                data=await w.form('EDIT',[Field('nama','Nama')])
                if data is not None:
                    await w.busy('Simpan',work,data)
            async def drive(w,inp,state):
                await until(lambda:w.mode=='form')
                inp.send_text('draft')
                await until(lambda:w.form_fields['nama'].text=='draft')
                state['row']=user(role,status='nonaktif')
                inp.send_text('\r')
            with self.subTest(role=role):
                with self.assertRaises(session.SessionRevoked):
                    self.run_screen(role,cls,flow,drive,interval=10)
                work.assert_not_called()
                self.assertIsNone(session.get_user())

    def test_pending_approval_wakes_up_even_manual_mode(self):
        async def flow(w,state):return await page(w)
        async def drive(w,inp,state):
            await until(lambda:w.mode=='menu')
            state['row']=user('siswa')
        self.assertEqual(self.run_screen('siswa',StudentWorkspace,flow,drive,pending=True),
                         'refresh')
        self.assertEqual(session.get_user()['status'],'menunggu_konfirmasi')

    def test_no_automatic_retry_when_revoked_during_running_operation(self):
        calls=[]
        async def flow(w,state):
            def mutate():
                calls.append('start')
                time.sleep(.36)
                calls.append('done')
                return 'completed'
            await w.busy('Menyimpan',mutate)
            calls.append('shown')
        async def drive(w,inp,state):
            await until(lambda:w.busy_visible)
            state['row']=user('admin',status='nonaktif')
        with self.assertRaises(session.SessionRevoked):
            self.run_screen('admin',ConfirmationWorkspace,flow,drive)
        self.assertEqual(calls,['start','done'])
        self.assertIsNone(session.get_user())

    def test_manual_admin_dashboard_watchdog(self):
        session.set_user(user())
        # Two successful checks surround initial snapshot; third check is idle watchdog.
        look=Mock(side_effect=[user(),user(),user(status='nonaktif')])
        repo=SimpleNamespace(user_repo=SimpleNamespace(cari_by_id=look),
             admin_dashboard_repo=SimpleNamespace(ringkasan_admin=lambda:SUMMARY,
                                                 jadwal_hari_ini_admin=lambda:SCHEDULE))
        with patch.dict(sys.modules,{'app.repositories':repo}), patch.object(session_gate,'CHECK_INTERVAL',.04), create_pipe_input() as inp:
            w=AdminDashboardWorkspace('Demo',input=inp,output=Output(24,80),motion_enabled=False)
            with self.assertRaises(session.SessionRevoked):
                w.run()
        self.assertIsNone(session.get_user())
        self.assertIsNone(w.snapshot.summary)

    def test_database_unavailable_closes_protected_view(self):
        async def flow(w,state):return await page(w)
        async def drive(w,inp,state):
            await until(lambda:w.mode=='menu')
            # Missing data models a deleted account, not a database outage.
            sys.modules['app.repositories'].user_repo.cari_by_id=Mock(side_effect=RuntimeError('private'))
        with self.assertRaises(session.SessionUnavailable) as exc:
            self.run_screen('admin',ConfirmationWorkspace,flow,drive)
        self.assertNotIn('private',str(exc.exception))
        self.assertIsNone(session.get_user())

if __name__=='__main__':
    unittest.main()
