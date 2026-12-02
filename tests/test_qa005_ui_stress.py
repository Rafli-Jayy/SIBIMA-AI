"""QA005: synthetic UI stress; no PostgreSQL, Gemini, email or persistent writes.

Uses real prompt_toolkit applications, a mutable virtual terminal, and captured
Rich output where installed. Times are local rendering/loop timings, not end to
end latency or Windows console/pixel measurements. No strict hardware-specific
performance limit; functional timeouts only catch hangs.
"""
from __future__ import annotations

import asyncio
from collections import Counter
from dataclasses import replace
from datetime import date, time
from importlib.util import find_spec
from io import StringIO
import os
import statistics
from time import perf_counter
import unittest
from unittest.mock import patch

from prompt_toolkit.data_structures import Size
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output import DummyOutput
from prompt_toolkit.utils import get_cwidth

from app import realtime, session
from app.ui import admin_workspace as admin, admin_confirmation as shared
from app.ui import admin_reporting, student_workspace as student, tutor_workspace as tutor
from app.ui import student_features as sf, student_notifications, tutor_communication
from app.ui import live_refresh as live
from app.ui.auth_workspace import AuthWorkspace, Field, bounded_lines
from app.ui.ai.navigation import AINavigation

WIDTHS = (24, 38, 64, 80, 100, 160)
BUDGETS = (1, 4, 10, 25, 42)
LONG = 'Nama sangat panjang ' + ('漢字 É e\u0301 ' * 40) + '\x1b[31m\x00'
TAIL = 'AKHIR-QA005'
BODY = ('Paragraf materi pembelajaran yang panjang. ' * 4 + '\n\n') * 20 + TAIL
DAY = date(2026, 11, 27)
ADMIN_SUMMARY = {key: 999999 for key, _ in admin.STAT_KEYS + admin.TOTAL_KEYS + admin.ATTENTION_KEYS + admin.PRIORITY_KEYS}
ADMIN_SNAP = admin.Snapshot(ADMIN_SUMMARY,[dict(jam_mulai='08:00',jam_selesai='09:30',
                                               program=LONG,tutor=LONG,ruang=LONG)])
ENROLL = dict(enrollment_id=1,program_id=1,nama_program=LONG,status='aktif',akses_terkunci=False)
STUDENT_SNAP = student.StudentSnapshot([ENROLL],
    dict(tagihan_belum_lunas=1,jumlah_tagihan=250000,tagihan_terlambat=0),
    [dict(program_id=1,hari='jumat',jam_mulai=time(9),jam_selesai=time(10),
          nama_program=LONG,nama_tutor=LONG,nama_ruang=LONG)],
    [dict(enrollment_id=1,hadir=4,total_pertemuan=5)],
    [dict(enrollment_id=1,nilai_akhir=90)], 15, True, DAY)
TUTOR_SNAP = tutor.TutorSnapshot(dict(program_diampu=1,jadwal_aktif=1,siswa_aktif=99,sesi_perlu_laporan=1),
    [dict(id=1,program_id=1,nama_program=LONG,nama_ruang=LONG,hari='jumat',hari_ini=True,
          jam_mulai=time(9),jam_selesai=time(10),jumlah_siswa=99,status_sesi_hari_ini='perlu_laporan')], 15, True)
ANNOUNCE = dict(id=1,judul=LONG,isi=BODY,target_roles=['siswa','tutor'],nama_pembuat=LONG,
                sumber='admin',kategori='pengumuman',nama_program=LONG,jumlah_penerima=50)
CASES = (
    ('Admin dashboard', lambda w,b:admin.info_pages(ADMIN_SNAP,w,b,set())),
    ('Admin prioritas', lambda w,b:admin.priority_pages(ADMIN_SNAP,w,b,set())),
    ('Admin kosong', lambda w,b:admin.info_pages(admin.Snapshot(dict.fromkeys(ADMIN_SUMMARY,0),[]),w,b,set())),
    ('Admin gagal baca', lambda w,b:admin.info_pages(admin.Snapshot(None,None),w,b,set())),
    ('Siswa dashboard',lambda w,b:student.dashboard_pages(STUDENT_SNAP,w,b)),
    ('Siswa kosong',lambda w,b:student.dashboard_pages(replace(STUDENT_SNAP,enrollments=[],schedules=[],attendance=[],grades=[]),w,b)),
    ('Siswa gagal baca',lambda w,b:student.dashboard_pages(replace(STUDENT_SNAP,stats=None,schedules=None,attendance=None,grades=None,unread=None,sync_ok=False),w,b)),
    ('Siswa onboarding',lambda w,b:student.onboarding_pages([dict(ENROLL,status='menunggu_konfirmasi')],w,b)),
    ('Tutor dashboard',lambda w,b:tutor.dashboard_pages(TUTOR_SNAP,w,b)),
    ('Tutor kosong',lambda w,b:tutor.dashboard_pages(tutor.TutorSnapshot(dict.fromkeys(TUTOR_SNAP.stats,0),[],0,True),w,b)),
    ('Tutor gagal baca',lambda w,b:tutor.dashboard_pages(tutor.TutorSnapshot(None,None,None,False),w,b)),
    ('Detail Admin',lambda w,b:admin_reporting.announcement_pages(ANNOUNCE,w,b)),
    ('Notifikasi Siswa',lambda w,b:student_notifications.notification_pages(ANNOUNCE,w,b)),
    ('Pengumuman Tutor',lambda w,b:tutor_communication.announcement_pages(ANNOUNCE,w,b)),
    ('Hasil peringatan',lambda w,b:shared.result_pages(LONG,w,b,'warning')),
    ('Empty state',lambda w,b:[shared.empty_state_rows(w,b,'Arsip','Belum ada data.')]),
    ('Unavailable',lambda w,b:[shared.empty_state_rows(w,b,'Arsip','Tidak tersedia.',unavailable=True)]),
)


def plain(rows):
    return '\n'.join(''.join(text for _,text in row) for row in rows)


def benchmark(label, values):
    ms = sorted(x * 1000 for x in values)
    q95 = ms[max(0, (len(ms)*95+99)//100-1)]
    print(f'  {label}: {len(ms)} sampel | median {statistics.median(ms):.2f} ms | p95 {q95:.2f} ms | max {ms[-1]:.2f} ms',flush=True)


class VirtualOutput(DummyOutput):
    def __init__(self, rows=36, columns=108):
        self.rows,self.columns = rows,columns

    def get_size(self):
        return Size(rows=self.rows,columns=self.columns)


def display(view):
    screen = view.app.renderer.last_rendered_screen
    if screen is None:
        return ''
    size = view.app.output.get_size()
    return '\n'.join(''.join(screen.data_buffer[y][x].char for x in range(size.columns))
                     for y in range(size.rows))


async def until(predicate, timeout=5):
    async def wait():
        while not predicate():
            await asyncio.sleep(.005)
    await asyncio.wait_for(wait(),timeout)


async def resize(view, rows, columns):
    out = view.app.output
    out.rows,out.columns = rows,columns
    # Simulate resize callback + repaint, not merely calculate at different widths.
    view.app._on_resize()
    view.app.invalidate()
    await asyncio.sleep(.08)


async def no_listener(signal):
    # Actual workspace refresh remains active; no real PostgreSQL listener.
    signal.connected()
    await asyncio.Event().wait()


class Geometry(unittest.TestCase):
    def test_matrix_pages(self):
        timings = []
        for label,render in CASES:
            for w in WIDTHS:
                for b in BUDGETS:
                    with self.subTest(case=label,width=w,budget=b):
                        start=perf_counter()
                        pages=render(w,b)
                        timings.append(perf_counter()-start)
                        self.assertTrue(pages)
                        for page in pages:
                            self.assertLessEqual(len(page),b)
                            self.assertTrue(all(admin.width_of(row)<=w for row in page))
                            self.assertNotIn('\x1b',plain(page))
                            self.assertNotIn('\x00',plain(page))
        benchmark('Geometri sintetis',timings)

    def test_long_document_tail_not_lost(self):
        for label,render in CASES:
            if label not in {'Detail Admin','Notifikasi Siswa','Pengumuman Tutor'}:
                continue
            for w in WIDTHS:
                for b in (4,10,25):
                    with self.subTest(case=label,width=w,budget=b):
                        self.assertIn(TAIL,'\n'.join(plain(p) for p in render(w,b)))

    def test_form_copy_and_empty_state_limits(self):
        for w in WIDTHS:
            msg = bounded_lines(LONG,w,max_lines=2)
            self.assertLessEqual(len(msg.splitlines()),2)
            self.assertTrue(all(get_cwidth(t)<=w for t in msg.splitlines()))
            for b in BUDGETS:
                empty=plain(shared.empty_state_rows(w,b,'Arsip','Belum ada data.'))
                unavailable=plain(shared.empty_state_rows(w,b,'Arsip','Tidak tersedia.',unavailable=True))
                self.assertNotIn('0 data',unavailable)
                self.assertNotEqual(empty,unavailable)

    def test_feature_table_renderers(self):
        from app.ui import admin_users, admin_enrollment, admin_billing, admin_academic
        row = dict(id=1, enrollment_id=1, program_id=1, nama=LONG, nama_lengkap=LONG,
                   username=LONG, nama_program=LONG, nama_siswa=LONG, nama_tutor=LONG,
                   nama_ruang=LONG, judul=LONG, aksi=LONG, detail=LONG,
                   role='siswa', status='aktif', status_akun='aktif', status_pendaftaran='aktif',
                   status_tagihan='belum_dibayar', status_pembayaran='lunas',
                   no_invoice=LONG, jumlah=250000, hari='jumat', jam_mulai=time(9),
                   jam_selesai=time(10), tanggal=DAY, jatuh_tempo=DAY, periode=DAY,
                   kuota=30, siswa_aktif=2, target_roles=['siswa'])
        renderers = (
            admin_users.account_row, admin_enrollment.enrollment_row,
            admin_billing.invoice_row, admin_billing.payment_row,
            admin_academic.program_row, admin_academic.room_row, admin_academic.schedule_row,
            admin_reporting.announcement_row, admin_reporting.log_row,
            student_notifications.notification_table(),
        )
        for render in renderers:
            for w in WIDTHS:
                for item in (None,row):
                    with self.subTest(renderer=render.__name__,width=w,header=item is None):
                        cells=render(w,item,item is not None)
                        self.assertLessEqual(admin.width_of(cells),w)
                        self.assertNotIn('\x1b',plain([cells]))

    def test_table_renderer_long_text_and_selected(self):
        render=sf.table_renderer([sf.column('Nama','name',3),sf.column('Status','status'),
                                  sf.column('Kelas','program',2),sf.column('Tanggal','date',2)])
        for w in WIDTHS:
            for item in (None,dict(name=LONG,status='aktif',program=LONG,date=DAY)):
                for selected in (False,True):
                    row=render(w,item,selected)
                    self.assertLessEqual(admin.width_of(row),w)
                    self.assertNotIn('\x1b',plain([row]))


class RealWorkspace(unittest.TestCase):
    def run_screen(self, cls, flow, drive):
        session.logout()
        with patch.dict(os.environ,{'SIBIMA_LIVE_INTERVAL':'1.5','SIBIMA_NO_REALTIME':'1'}), \
                patch.object(realtime,'listen_changes',no_listener), create_pipe_input() as inp:
            args=('Demo '+LONG,) if issubclass(cls,shared.ConfirmationWorkspace) else ()
            w=cls(*args,input=inp,output=VirtualOutput(),motion_enabled=False)
            async def start(view):
                a=asyncio.create_task(flow(view))
                b=asyncio.create_task(drive(view,inp))
                try:
                    await asyncio.wait_for(asyncio.gather(a,b),20)
                    return a.result()
                finally:
                    a.cancel()
                    b.cancel()
                    await asyncio.gather(a,b,return_exceptions=True)
            try:
                return w.run(start)
            finally:
                session.logout()

    def test_password_focus_and_resize(self):
        async def flow(w):
            return await w.form('LOGIN PENGGUNA',[Field('username','Username'),Field('password','Password',secret=True)],
                                notice='Periksa username dan password.',submit_label='Masuk')
        async def drive(w,inp):
            await until(lambda:w.mode=='form')
            await asyncio.sleep(.06)
            inp.send_text('qa005-user')
            await until(lambda:w.form_fields['username'].text=='qa005-user')
            inp.send_text('\t')
            await until(lambda:w.app.layout.has_focus(w.form_fields['password']))
            inp.send_text('QA005-PRIVATE')
            await until(lambda:w.form_fields['password'].text=='QA005-PRIVATE')
            for rows,cols in ((11,24),(24,64),(42,160),(18,38)):
                await resize(w,rows,cols)
                self.assertTrue(w.app.layout.has_focus(w.form_fields['password']))
                self.assertNotIn('QA005-PRIVATE',display(w))
                self.assertNotIn('Window too small',display(w))
            inp.send_text('\r')
        self.assertEqual(self.run_screen(AuthWorkspace,flow,drive),
                         {'username':'qa005-user','password':'QA005-PRIVATE'})

    def test_large_table_resize_and_stable_selection_3_roles(self):
        timings=[]
        for cls in (shared.ConfirmationWorkspace,sf.StudentFeatureWorkspace,tutor.TutorWorkspace):
            with self.subTest(role=cls.__name__):
                rows=[dict(id=i,name=f'ID{i:04d} '+LONG) for i in range(1,501)]
                data={'rows':rows[:],'loads':0}
                async def load():
                    data['loads']+=1
                    return data['rows'][:]
                def render(width,item=None,selected=False):
                    return admin.line(('❯ ' if selected else '  ')+(item['name'] if item else 'NAMA'),width,'title')
                async def flow(w):
                    return await live.table(w,'DAFTAR DEMO',rows,load,key='id',renderer=render,initial=250)
                async def drive(w,inp):
                    await until(lambda:w.table_active and w.live_wake is not None and w.mode=='menu')
                    for height,width in ((10,24),(18,38),(40,160),(24,64)):
                        await resize(w,height,width)
                        self.assertEqual(w.choices[w.index][0],250)
                        self.assertIn('ID0250',display(w))
                        self.assertNotIn('Window too small',display(w))
                    # Twenty successive read-refresh rounds while the record order changes.
                    for i in range(20):
                        data['rows']=data['rows'][1:]+data['rows'][:1]
                        old=data['loads']
                        start=perf_counter()
                        w.live_wake.set()
                        await until(lambda:data['loads']>old and rows==data['rows'])
                        timings.append(perf_counter()-start)
                        self.assertEqual(w.choices[w.index][0],250)
                    # Remove selected record: Enter acknowledges, does not select a replacement.
                    data['rows']=[r for r in data['rows'] if r['id']!=250]
                    w.live_wake.set()
                    await until(lambda:w.live_reselect)
                    replacement=w.choices[w.index][0]
                    inp.send_text('\r')
                    await until(lambda:not w.live_reselect)
                    self.assertTrue(w.table_active)
                    inp.send_text('\r')
                    data['selected']=replacement
                self.assertEqual(self.run_screen(cls,flow,drive),data['selected'])
        benchmark('Refresh UI virtual (60 putaran; data sintetis)',timings)

    def test_poll_coalesces_and_no_overlap(self):
        async def scenario():
            signal=asyncio.Event()
            counts=Counter()
            results=[]
            async def load():
                counts['active']+=1
                counts['max']=max(counts['max'],counts['active'])
                counts['calls']+=1
                try:
                    await asyncio.sleep(.08)
                    return counts['calls']
                finally:
                    counts['active']-=1
            task=asyncio.create_task(live.poll(load,results.append,lambda exc:None,lambda:True,delay=1.5,wake=signal))
            try:
                for _ in range(5):
                    for _ in range(20):
                        signal.set()
                    await until(lambda:counts['active']==1)
                    await until(lambda:counts['active']==0)
                self.assertEqual(counts['max'],1)
                self.assertEqual(len(results),5)
                self.assertEqual(counts['calls'],5)
            finally:
                task.cancel()
                await asyncio.gather(task,return_exceptions=True)
            self.assertEqual(counts['active'],0)
        asyncio.run(scenario())

    def test_ai_navigation_resize(self):
        options=['Lanjutkan percakapan','Lihat riwayat','Mulai percakapan baru','Bantuan','Keluar dari asisten']
        with create_pipe_input() as inp:
            w=AINavigation('Pilih navigasi',options,default='Bantuan',input=inp,output=VirtualOutput())
            async def drive():
                await asyncio.sleep(.08)
                for height,width in ((10,24),(18,38),(36,120)):
                    await resize(w,height,width)
                    self.assertEqual(w.choices[w.index],'Bantuan')
                    self.assertIn('Bantuan',display(w))
                    self.assertNotIn('Window too small',display(w))
                inp.send_text('\r')
            def start():
                async def guarded():
                    try:
                        await asyncio.wait_for(drive(),10)
                    except Exception as exc:
                        w.app.exit(exception=exc)
                w.app.create_background_task(guarded())
            self.assertEqual(w.app.run(pre_run=start),'Bantuan')


@unittest.skipUnless(find_spec('rich') is not None,'Rich belum tersedia di interpreter pengujian')
class RichChat(unittest.TestCase):
    def test_stream_and_unicode_widths(self):
        from rich.console import Console
        from app.ui.ai.response_renderer import render_chat, render_message
        from app.ui.ai.chat_state import ChatState,Message
        from app.ui.ai.mock_responder import MockEvent
        from app.ui.ai.streaming_renderer import play_stream
        for width in WIDTHS:
            for role in ('admin','tutor','siswa'):
                with self.subTest(width=width,role=role):
                    stream=StringIO()
                    console=Console(file=stream,width=width,force_terminal=False,color_system=None)
                    state=ChatState(role,max_messages=60)
                    for i in range(100):
                        state.add(Message('user' if i%2==0 else 'assistant',LONG))
                    self.assertEqual(len(state.messages),60)
                    console.print(render_chat(state,console_width=width,online=True))
                    console.print(render_message(Message('assistant',BODY),console_width=width))
                    result=play_stream(console,[MockEvent('text_chunk','teks lama'),
                        MockEvent('text_reset',None),MockEvent('text_chunk','Final benar'),
                        MockEvent('completed',{'kind':'markdown','content':'Final benar'})],delay=0,state=state)
                    self.assertEqual(result['content'],'Final benar')
                    output=stream.getvalue()
                    self.assertNotIn('\x1b',output)
                    self.assertIn('SIBIMA AI',output)
                    self.assertTrue(all(get_cwidth(row)<=width for row in output.splitlines()))
                    state.clear()
                    self.assertFalse(state.messages)


if __name__=='__main__':
    unittest.main()
