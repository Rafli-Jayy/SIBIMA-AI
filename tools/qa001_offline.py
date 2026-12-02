"""QA001: isolated smoke/audit runner. No real DB, SMTP, API, or file writes.

Run from project root: python tools/qa001_offline.py
Exit 0 on passing all checks; exit 1 on a finding or test failure.
Repository/SMTP boundaries are deliberately simulated, not proof of SQL behavior.
"""
from __future__ import annotations

import asyncio
from contextlib import contextmanager
from decimal import Decimal
import hashlib
import json
import os
from pathlib import Path
import statistics
import sys
from time import monotonic
from types import ModuleType, SimpleNamespace as NS
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'tests'))

from app import session
from app.repositories import ai_read_repo
from app.services import ai_tool_controller as ai
from app.services.ai_dynamic_plan import validate_role_dynamic_plan
from app.repositories.ai_dynamic_repo import compile_query

RESULTS = []
def check(name, fn):
    try:
        detail = fn()
        RESULTS.append((name, 'LULUS'))
        print(f'[LULUS] {name}' + (f' | {detail}' if detail else ''))
    except AssertionError as exc:
        RESULTS.append((name, 'TEMUAN'))
        print(f'[TEMUAN] {name}: {exc or "hasil tidak sesuai"}')
    except Exception as exc:
        RESULTS.append((name, 'ERROR'))
        print(f'[ERROR] {name}: {type(exc).__name__}: {exc}')
    finally:
        session.logout()

def require(condition, message):
    if not condition:
        raise AssertionError(message)

def denied(fn, *args):
    try:
        fn(*args)
    except PermissionError:
        return
    raise AssertionError('Operasi yang tidak diizinkan diterima.')

def account(id, role, **kw):
    return {'id':id,'role':role,'status':'aktif','email_verified':True,
            'username':f'qa{id}','nama_lengkap':f'Demo {id}',
            'email':f'qa{id}@example.invalid', **kw}

def fake_module(name, **attrs):
    """Only called inside this standalone process, before service imports."""
    import importlib
    module = ModuleType(name)
    module.__dict__.update(attrs)
    package, _, key = name.rpartition('.')
    parent = importlib.import_module(package)
    setattr(parent, key, module)
    sys.modules[name] = module
    return module

def ai_permissions():
    general = {ai.GENERAL_SCHEMA_TOOL, ai.GENERAL_QUERY_TOOL, ai.MULTI_QUERY_TOOL}
    names = {}
    for role in ('admin','tutor','siswa'):
        session.set_user(account(1,role))
        ctrl = ai.AIToolController(role,repo=Mock(),rag_tool=None)
        names[role] = {d['name'] for d in ctrl.declarations()}
    require(names['siswa'].isdisjoint(general), 'Metadata internal ditawarkan kepada Siswa.')
    require(general <= names['admin'] and general <= names['tutor'], 'Tool petugas hilang.')
    session.set_user(account(1,'siswa'))
    repo = Mock()
    ctrl = ai.AIToolController('siswa',repo=repo,rag_tool=None)
    for name in sorted((names['admin'] | names['tutor']) - names['siswa']):
        denied(ctrl.execute,name,{})
    require(not repo.execute.called,'Tool lintas-role mencapai repository.')
    return f'{len(names["admin"])} Admin, {len(names["tutor"])} Tutor, {len(names["siswa"])} Siswa'

def ai_scope_and_revocation():
    session.set_user(account(7,'siswa'))
    repo = Mock()
    ctrl = ai.AIToolController('siswa',repo=repo,rag_tool=None)
    ctrl.execute('get_my_invoices',{})
    repo.execute.assert_called_once_with(7,'siswa','get_my_invoices',{})
    repo.reset_mock()
    try:
        ctrl.execute('get_my_invoices',{'user_id':9})
    except ValueError:
        pass
    else:
        raise AssertionError('ID siswa dapat diganti lewat argumen.')
    session.logout()
    denied(ctrl.execute,'get_my_invoices',{})
    require(not repo.execute.called,'Sesi/logout masih mengakses data.')
    for role,domain,metric in (('tutor','pendaftaran','siswa_unik'),
                               ('siswa','tagihan','nominal_belum_lunas')):
        plan=validate_role_dynamic_plan({'domain':domain,'metrik':metric,
                                        'kelompok':[],'filter':{}},role)
        sql,params,*_=compile_query(plan,role=role,user_id=71)
        require(71 in params and '71' not in sql, 'Scope tidak menggunakan parameter identitas.')
    return 'identitas dari sesi; bukan argumen model'

def gemini_mock_stream():
    from app.services.ai_db_chat import DatabaseFunctionChat
    from app.services.gemini_client import GeminiClient,GeminiOptions
    session.set_user(account(7,'siswa'))
    repo=Mock()
    repo.execute.return_value={'data':[{'status':'lunas'}],'jumlah_ditampilkan':1}
    controller=ai.AIToolController('siswa',repo=repo)
    def event(t,**kw):return NS(event_type=t,**kw)
    step=NS(type='thought',signature='qa-thought')
    calls=[event('step.start',index=0,step=step),event('step.stop',index=0,step=step),
           event('step.start',index=1,step=NS(type='function_call',id='qa-1',name='get_my_invoices')),
           event('step.delta',index=1,delta=NS(type='arguments',partial_arguments='{}')),
           event('step.stop',index=1),
           event('interaction.requires_action',interaction=NS(status='requires_action'))]
    answer=[event('step.start',index=0,step=NS(type='model_output')),
            event('step.delta',index=0,delta=NS(type='text',text='Tagihan sudah lunas.')),
            event('step.stop',index=0,step=NS(type='model_output',content=[{'type':'text','text':'Tagihan sudah lunas.'}])),
            event('interaction.completed',interaction=NS(status='completed'))]
    sdk=Mock()
    sdk.interactions.create.side_effect=[iter(calls),iter(answer)]
    gemini=GeminiClient(GeminiOptions(api_key='fake'),client=sdk)
    result=list(DatabaseFunctionChat(gemini,controller).stream([], 'Tagihan saya?', 'QA'))
    require(result and result[-1].kind=='completed' and 'Tagihan sudah lunas' in result[-1].payload['content'],
            'Streaming function-call tidak menghasilkan jawaban final.')
    repo.execute.assert_called_once_with(7,'siswa','get_my_invoices',{})
    require(sdk.interactions.create.call_count==2,'Urutan tool-response tidak sesuai.')
    require(all(x.kwargs.get('store') is False for x in sdk.interactions.create.call_args_list),
            'Server store tidak dinonaktifkan.')
    repo.reset_mock()
    sdk.reset_mock()
    result=list(DatabaseFunctionChat(gemini,controller).stream([], 'Sebutkan semua tabel database SIBIMA', 'QA'))
    require(result[-1].kind=='completed' and not sdk.interactions.create.called and not repo.execute.called,
            'Permintaan metadata siswa tidak diblokir sebelum API.')
    return '2 putaran function-call; hasil streaming dan penolakan metadata offline'

def prepare_boundaries():
    # Prevent any real external I/O through imports in the tested services.
    driver=ModuleType('psycopg')
    driver.Error=type('Error',(Exception,),{})
    rows=ModuleType('psycopg.rows')
    rows.dict_row=object()
    driver.rows=rows
    sys.modules['psycopg']=driver
    sys.modules['psycopg.rows']=rows
    fake_module('app.db',pool=None)
    for name in ('user_repo','enrollment_repo','profile_repo','onboarding_repo',
                 'billing_repo','academic_repo','admin_dashboard_repo',
                 'student_dashboard_repo','tutor_dashboard_repo'):
        fake_module('app.repositories.'+name)
    for name in ('email_service','invoice_email_service','billing_receipt_service',
                 'activation_confirmation_service','student_service','engagement_service'):
        fake_module('app.services.'+name)

def ai_readonly_db_guard():
    calls=[]
    class Cursor:
        def execute(self,sql,args=()):
            calls.append((sql,args))
        def fetchone(self):
            return {'role':'siswa','status':'nonaktif'}
    class Conn:
        @contextmanager
        def transaction(self):yield
        @contextmanager
        def cursor(self,**kw):yield Cursor()
    class Pool:
        @contextmanager
        def connection(self,**kw):yield Conn()
    denied(ai_read_repo.AIReadRepository(pool=Pool()).execute,
           7,'siswa','get_my_invoices',{})
    require(len(calls)==3,'Query data berjalan setelah status nonaktif.')
    require(calls[0][0]=='SET TRANSACTION READ ONLY','Transaksi AI tidak read-only.')
    require(calls[-1][1]==(7,),'Validasi DB tidak memakai ID sesi.')
    return 'akun dicabut ditolak sebelum SELECT data'

def service_flow():
    from app.repositories import user_repo,profile_repo,enrollment_repo,billing_repo,academic_repo
    from app.services import approval_service,enrollment_service,billing_service,academic_service
    from app.services import email_service,invoice_email_service,activation_confirmation_service
    users={1:account(1,'admin'),2:account(2,'siswa',status='menunggu_konfirmasi'),
           3:account(3,'tutor')}
    user_repo.cari_by_id=lambda id:users.get(id)
    state={'enrollment':None,'paid':False,'value':None}
    def approve(**kw):
        require(kw=={'user_id':2,'approved_by':1,'status':'aktif'},'Argumen approval salah.')
        users[2]['status']='aktif'
        return {'identitas':'QA-001'}
    profile_repo.proses_persetujuan_akun=approve
    email_service.kirim_notifikasi_status=Mock(side_effect=RuntimeError('simulated SMTP failure'))
    session.set_user(users[2])
    require(not enrollment_service.daftar_program(2,11)[0],'Akun pending bisa mendaftar.')
    session.set_user(users[1])
    require(approval_service.setujui_akun(2)[0],'SMTP failure mengubah hasil approval.')
    require(users[2]['status']=='aktif','Akun belum aktif setelah approval.')
    def enroll(**kw):
        require(kw=={'student_id':2,'program_id':11},'Enrollment salah identitas.')
        state['enrollment']='menunggu_pembayaran'
        return {'berhasil':True,'invoice':{'no_invoice':'QA-INV','jumlah':100000}}
    enrollment_repo.buat_enrollment=enroll
    invoice_email_service.kirim_email_invoice_pendaftaran=Mock(side_effect=RuntimeError('SMTP'))
    session.set_user(users[2])
    require(not enrollment_service.daftar_program(99,11)[0],'Siswa bisa mendaftarkan ID lain.')
    require(enrollment_service.daftar_program(2,11)[0],'Email gagal membatalkan pendaftaran.')
    def approve_class(**kw):
        require(kw=={'enrollment_id':51,'processed_by':1,'keputusan':'disetujui'},
                'Keputusan enrollment memakai identitas salah.')
        if not state['paid']:
            return {'berhasil':False,'pesan':'Belum lunas'}
        state['enrollment']='aktif'
        return {'berhasil':True,'nama_program':'Demo','student_id':2}
    enrollment_repo.proses_keputusan_admin=approve_class
    session.set_user(users[1])
    require(not approval_service.setujui_enrollment(51)[0],'Penolakan repository diabaikan.')
    session.set_user(users[2])
    def pay(student_id,invoice_id):
        require((student_id,invoice_id)==(2,61),'Pembayaran salah identitas.')
        state.update(paid=True,enrollment='menunggu')
        return {'payment_status':'lunas','payment_id':71}
    billing_repo.proses_simulasi_pembayaran=pay
    with patch.object(billing_service,'kirim_bukti_pembayaran_email',side_effect=RuntimeError('SMTP')):
        receipt=billing_service.bayar_simulasi(61)
    require(receipt['payment_status']=='lunas' and receipt['email_sent'] is False,
            'Gagal email mengubah hasil pembayaran.')
    session.set_user(users[1])
    enrollment_repo.detail_admin=lambda eid:{'status':'aktif','nis':'QA-001'}
    activation_confirmation_service.buat_pdf_konfirmasi_aktivasi=Mock(side_effect=RuntimeError('PDF'))
    require(approval_service.setujui_enrollment(51)[0],'Gagal PDF membatalkan aktivasi.')
    require(state['enrollment']=='aktif','Aktivasi tidak tercatat pada model simulasi.')
    academic_repo.tambah_nilai=Mock(return_value=81)
    session.set_user(users[2])
    require(not academic_service.input_nilai(11,2,'tugas',90)[0],'Siswa bisa menginput nilai.')
    session.set_user(users[3])
    require(not academic_service.input_nilai(11,2,'tugas',101)[0],'Nilai 101 diterima.')
    require(academic_service.input_nilai(11,2,'tugas',90)[0],'Nilai valid gagal.')
    args,kw=academic_repo.tambah_nilai.call_args
    require(args==(3,11,2) and kw['nilai']==Decimal('90.00'),'Nilai tidak memakai ID Tutor sesi.')
    return 'Approval → invoice → simulasi bayar → approval kelas → nilai; repository dan SMTP palsu'

def revoked_dashboard():
    from app.repositories import user_repo,admin_dashboard_repo,tutor_dashboard_repo,student_dashboard_repo
    from app.services import engagement_service,student_service
    from app.ui.admin_workspace import load_snapshot
    from app.ui.tutor_workspace import _load
    from app.ui.student_workspace import _loader
    denied_roles=[]
    for role in ('admin','tutor','siswa'):
        session.set_user(account(10,role))
        user_repo.cari_by_id=Mock(return_value=account(10,role,status='nonaktif'))
        admin_dashboard_repo.ringkasan_admin=Mock(return_value={})
        admin_dashboard_repo.jadwal_hari_ini_admin=Mock(return_value=[])
        tutor_dashboard_repo.ringkasan_tutor=Mock(return_value={})
        tutor_dashboard_repo.jadwal_mingguan_tutor=Mock(return_value=[])
        student_dashboard_repo.ringkasan_siswa=Mock(return_value={})
        student_service.jadwal_saya=Mock(return_value=(True,[]))
        student_service.rekap_absensi=Mock(return_value=(True,[]))
        student_service.ringkasan_nilai=Mock(return_value=(True,[]))
        engagement_service.sinkronisasi_notifikasi=Mock(return_value=None)
        engagement_service.jumlah_notifikasi_belum_dibaca=Mock(return_value=0)
        try:
            if role=='admin':load_snapshot()
            elif role=='tutor':_load(session.get_user())
            else:_loader(session.get_user(),[])
        except PermissionError:
            pass
        except Exception as exc:
            from app.ui.live_refresh import AccessChanged
            if not isinstance(exc,AccessChanged):raise
        reads=(admin_dashboard_repo.ringkasan_admin.called or tutor_dashboard_repo.ringkasan_tutor.called
               or student_dashboard_repo.ringkasan_siswa.called)
        if reads:denied_roles.append(role)
    require(not denied_roles,'Snapshot awal masih membaca data: '+', '.join(denied_roles))

def revoked_cancel():
    from app.repositories import user_repo,enrollment_repo
    from app.services import enrollment_service
    session.set_user(account(2,'siswa'))
    user_repo.cari_by_id=Mock(return_value=account(2,'siswa',status='nonaktif'))
    enrollment_repo.batalkan_milik_siswa=Mock(return_value=True)
    ok,_=enrollment_service.batalkan(51)
    require(not ok and not enrollment_repo.batalkan_milik_siswa.called,
            'Sesi siswa nonaktif masih mencapai repository pembatalan.')

def rag_manifest():
    from tools.verify_sibima_knowledge import verify, DOCUMENTS
    ok, differences = verify(project_root=ROOT)
    require(ok, f'{len(differences)} berbeda/hilang; jalankan python tools/verify_sibima_knowledge.py.')
    return f'{len(DOCUMENTS)} dokumen baru; sumber dan ACL terverifikasi (bukan uji embedding live).'


def event_benchmark():
    from app import realtime
    from app.ui import live_refresh as live
    from test_ui009b_realtime import Bus, CommitConn
    from test_ui009_live_refresh import until
    async def benchmark():
        bus=Bus()
        sigs=[realtime.ChangeSignal(),realtime.ChangeSignal()]
        listeners=[asyncio.create_task(realtime.listen_changes(s,connect=bus.connect)) for s in sigs]
        polls=[]
        samples=[]
        state={'value':0}
        async def load():return state['value']
        seen=[[],[]]
        def fail(exc):raise exc
        try:
            await until(lambda:all(s.listener_connected for s in sigs))
            for s in sigs:s.wake.clear()
            for i,s in enumerate(sigs):
                polls.append(asyncio.create_task(live.poll(load,seen[i].append,fail,
                                     lambda:True,delay=5,wake=s.wake)))
            for value in range(1,21):
                start=monotonic()
                state['value']=value
                await asyncio.to_thread(realtime.commit_and_notify,CommitConn(bus))
                await until(lambda:all(rows and rows[-1]==value for rows in seen),timeout=2)
                samples.append((monotonic()-start)*1000)
            return samples
        finally:
            for t in polls+listeners:t.cancel()
            await asyncio.gather(*polls,*listeners,return_exceptions=True)
    with patch.dict(os.environ,{'SIBIMA_NO_REALTIME':'0'}):
        samples=asyncio.run(benchmark())
    return f'20 event/2 listener simulasi; median {statistics.median(samples):.1f} ms, max {max(samples):.1f} ms (bukan latensi PostgreSQL)'

def main():
    os.environ['SIBIMA_RAG_ENABLED']='false'
    prepare_boundaries()
    for name,fn in (
        ('AI: matriks role',ai_permissions),
        ('AI: identitas, scope dan logout',ai_scope_and_revocation),
        ('AI: READ ONLY dan status DB',ai_readonly_db_guard),
        ('AI: alur streaming Gemini simulasi',gemini_mock_stream),
        ('Service: alur lintas peran',service_flow),
        ('Realtime: 20 perubahan dua listener',event_benchmark),
        ('Dashboard: akun nonaktif pada load awal',revoked_dashboard),
        ('Pendaftaran: pembatalan akun nonaktif',revoked_cancel),
        ('RAG: integritas manifest knowledge',rag_manifest),
    ):check(name,fn)
    counts={s:sum(t==s for _,t in RESULTS) for s in ('LULUS','TEMUAN','ERROR')}
    print('Ringkasan QA001:',', '.join(f'{n} {s}' for s,n in counts.items()))
    return int(bool(counts['TEMUAN'] or counts['ERROR']))

if __name__=='__main__':
    raise SystemExit(main())
