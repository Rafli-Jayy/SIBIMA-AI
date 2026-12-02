"""UI-010 rendering, keyboard and transition regressions (without a real DB)."""
import asyncio
import os
import time
import unittest
from unittest.mock import patch

from prompt_toolkit.input import create_pipe_input
from app.ui import live_refresh as live
from app.ui.admin_confirmation import ConfirmationWorkspace, empty_state_rows, result_pages
from app.ui.admin_workspace import line, width_of
from app.ui.auth_workspace import AuthWorkspace, Field
from app.ui.session_notice import SessionNoticeWorkspace
from app.ui.student_features import StudentFeatureWorkspace
from app.ui.tutor_workspace import TutorWorkspace
from test_ui002_admin_workspace import Output, screen, text_of
from test_ui009_live_refresh import until, render


class LayoutTests(unittest.TestCase):
    def test_status_cards_fit_and_do_not_infer_outcomes(self):
        for width in (20, 38, 64, 100):
            for budget in (1, 3, 5, 12):
                for kind in ('success', 'error', 'warning', 'info'):
                    pages = result_pages('Satu data diproses. '+('文字 panjang '*20)+'\x1b[31m', width, budget, kind)
                    for page in pages:
                        self.assertLessEqual(len(page), budget)
                        self.assertTrue(all(width_of(row) <= width for row in page))
                        self.assertNotIn('\x1b', text_of(page))
                        self.assertNotIn('Keputusan tersimpan', text_of(page))
        self.assertIn('BERHASIL', text_of(result_pages('OK', 100, 8, 'success')[0]))
        self.assertIn('PERHATIAN', text_of(result_pages('Tinjau', 100, 8, 'warning')[0]))

    def test_empty_and_unavailable_are_different(self):
        for width in (20, 38, 100):
            for budget in (1, 5, 12):
                rows = empty_state_rows(width,budget,'Arsip','Tidak ada pengumuman.')
                denied = empty_state_rows(width,budget,'Arsip','Data tidak tersedia.',unavailable=True)
                for data in (rows,denied):
                    self.assertLessEqual(len(data),budget)
                    self.assertTrue(all(width_of(r)<=width for r in data))
                self.assertNotIn('0 data',text_of(denied))
        self.assertIn('0 data',text_of(empty_state_rows(100,12,'Arsip','Tidak ada pengumuman.')))
        self.assertIn('DATA TIDAK TERSEDIA',text_of(empty_state_rows(100,12,'Arsip','Data tidak tersedia.',unavailable=True)))

    def test_short_status_keeps_error_and_escape(self):
        for width in (26,38,80,100):
            for status in ('Data lama · koneksi tertunda','Data tidak tersedia · R/Esc',
                           'Live · Event · 10:00:00'):
                text = live.footer_hint(status,width,filter_action=True)
                self.assertLessEqual(width_of([('',text)]),width)
                self.assertIn('Esc',text)
                self.assertIn(status.split(' · ')[0],text)


class RealScreenTests(unittest.TestCase):
    def run_screen(self, flow, drive, cls=AuthWorkspace, *, rows=24, columns=80, live_enabled=False):
        with patch.dict(os.environ,{'SIBIMA_LIVE_INTERVAL':'1.5' if live_enabled else '0'}), create_pipe_input() as inp:
            args=('Demo',) if issubclass(cls,ConfirmationWorkspace) else ()
            view=cls(*args,input=inp,output=Output(rows,columns),motion_enabled=False)
            async def start(w):
                task=asyncio.create_task(flow(w))
                driver=asyncio.create_task(drive(w,inp))
                try:
                    await asyncio.wait_for(asyncio.gather(task,driver),8)
                    return task.result()
                finally:
                    task.cancel()
                    driver.cancel()
                    await asyncio.gather(task,driver,return_exceptions=True)
            return view.run(start)

    def test_fast_busy_does_not_show_spinner(self):
        async def flow(w):
            with patch.object(w,'_prepare',wraps=w._prepare) as prepare:
                result=await w.busy('Cepat',lambda:42)
                self.assertFalse(w.busy_visible)
                prepare.assert_not_called()
                return result
        async def drive(w,inp): pass
        self.assertEqual(self.run_screen(flow,drive),42)

    def test_slow_busy_cannot_be_submitted_twice_or_skipped(self):
        calls=[]
        def operation():
            calls.append(1)
            time.sleep(.45)
            return 'done'
        async def flow(w):
            return await w.busy('Memproses',operation)
        async def drive(w,inp):
            await until(lambda:w.busy_visible)
            await asyncio.sleep(.04)
            self.assertIn('MOHON TUNGGU','\n'.join(screen(w)))
            inp.send_text('x\r\x1b\t\r')
            await asyncio.sleep(.1)
            self.assertEqual(w.mode,'busy')
        self.assertEqual(self.run_screen(flow,drive),'done')
        self.assertEqual(calls,[1])

    def test_narrow_form_keyboard(self):
        async def flow(w):
            return await w.form('LOGIN PENGGUNA',[Field('user','Username'),Field('pass','Password',secret=True)],submit_label='Masuk')
        async def drive(w,inp):
            await until(lambda:w.mode=='form')
            inp.send_text('demo')
            await until(lambda:w.form_fields['user'].text=='demo')
            inp.send_text('\t')
            await until(lambda:w.app.layout.has_focus(w.form_fields['pass']))
            inp.send_text('123456')
            await until(lambda:w.form_fields['pass'].text=='123456')
            inp.send_text('\x1b[Z')
            await until(lambda:w.app.layout.has_focus(w.form_fields['user']))
            await asyncio.sleep(.05)
            self.assertNotIn('Window too small','\n'.join(screen(w)))
            self.assertNotIn('123456','\n'.join(screen(w)))
            inp.send_text('\t')
            await until(lambda:w.app.layout.has_focus(w.form_fields['pass']))
            inp.send_text('\r')
        self.assertEqual(self.run_screen(flow,drive,rows=11,columns=24),{'user':'demo','pass':'123456'})

    def test_short_menu_scrolls_to_selected_item(self):
        async def flow(w):
            return await w.menu('PILIH MENU',[(i,'Pilihan '+str(i)) for i in range(12)])
        async def drive(w,inp):
            await until(lambda:w.mode=='menu')
            inp.send_text('\x1b[A')
            await until(lambda:w.index==11)
            await asyncio.sleep(.08)
            shown='\n'.join(screen(w))
            self.assertIn('Pilihan 11',shown)
            self.assertNotIn('Window too small',shown)
            inp.send_text('\r')
        self.assertEqual(self.run_screen(flow,drive,rows=10,columns=24),11)

    def test_logout_visible_in_static_mode_and_enter_skips(self):
        async def flow(w):
            await w.message('LOGOUT BERHASIL','Sesi telah ditutup dengan aman.',kind='success',auto=True,
                            action_label='Kembali sekarang',auto_when_static=True)
            return True
        async def drive(w,inp):
            await until(lambda:w.mode=='success')
            await asyncio.sleep(.06)
            display='\n'.join(screen(w))
            self.assertIn('LOGOUT BERHASIL',display)
            self.assertIn('Kembali sekarang',display)
            inp.send_text('\r')
        self.assertTrue(self.run_screen(flow,drive,SessionNoticeWorkspace))

    def test_shared_result_details_for_roles(self):
        for cls in (ConfirmationWorkspace,StudentFeatureWorkspace,TutorWorkspace):
            with self.subTest(cls=cls):
                async def flow(w):
                    await w.result('HASIL','Pesan awal. '+('rincian '*25)+'TOKEN-AKHIR',kind='warning')
                async def drive(w,inp):
                    await until(lambda:w.mode=='menu')
                    await asyncio.sleep(.05)
                    self.assertIn('PERHATIAN','\n'.join(screen(w)))
                    inp.send_text('\x1b[A\r')
                    await until(lambda:w.title=='DETAIL HASIL' and w.mode=='menu')
                    await asyncio.sleep(.06)
                    self.assertIn('TOKEN-AKHIR','\n'.join(screen(w)))
                    inp.send_text('\r')
                    await until(lambda:w.title=='HASIL' and w.mode=='menu')
                    inp.send_text('\r')
                self.run_screen(flow,drive,cls,rows=30,columns=100)

    def test_r_stays_on_dashboard_with_explicit_refresh(self):
        state={'value':1,'calls':0}
        def build(value):
            return [('read',str(value)),('refresh','Muat ulang'),('back','Kembali')],lambda w,b:[[line(str(value),w,'title')]]
        async def load():
            state['calls']+=1
            return state['value']
        async def flow(w):
            return await live.page(w,'DATA',1,build,load,default='read')
        async def drive(w,inp):
            await until(lambda:state['calls']>=1)
            state['value']=2
            inp.send_text('r')
            await until(lambda:w.choices[0]==('read','2'))
            self.assertEqual(w.choices[w.index][0],'read')
            self.assertEqual(w.title,'DATA')
            inp.send_text('\x1b[B\r')
        self.assertEqual(self.run_screen(flow,drive,ConfirmationWorkspace,live_enabled=True),('refresh',2))

    def test_access_discard_is_not_false_empty(self):
        rows=[{'id':1}]
        state={'ok':False}
        async def load():
            if not state['ok']:raise live.Unavailable(discard=True)
            return [{'id':2}]
        async def flow(w):
            return await live.table(w,'DATA',rows,load,key='id',renderer=render)
        async def drive(w,inp):
            await until(lambda:w.live_discard)
            display=text_of(w._table_rows())
            self.assertIn('DATA TIDAK TERSEDIA',display)
            self.assertNotIn('0 data',display)
            state['ok']=True
            inp.send_text('r')
            await until(lambda:not w.live_discard)
            inp.send_text('\r')
            await until(lambda:not w.live_reselect)
            inp.send_text('\r')
        self.assertEqual(self.run_screen(flow,drive,ConfirmationWorkspace,live_enabled=True),2)
