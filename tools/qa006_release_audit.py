"""QA006 release audit: offline regressions + local, read-only readiness checks.

No source/data edits, API calls, SMTP, DB connections, index rebuild, Git
staging/commit/push, or package installation. The release audit does not replace
the earlier live probes or interactive multi-user business acceptance tests.
"""
from __future__ import annotations

import argparse
from contextlib import redirect_stdout, redirect_stderr
import importlib.metadata as metadata
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys
from types import ModuleType
import unittest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.qa003_live import Report, CheckFailed, require, TABLES, VIEWS
from tools.verify_sibima_knowledge import fingerprint, verify

UI_MODULES = (
    'test_ui001_auth_remake', 'test_ui001_auth_unified', 'test_ui002_admin_workspace',
    'test_ui003a_confirmation', 'test_ui003b_enrollment', 'test_ui003c_billing',
    'test_ui003d_priority', 'test_ui004_data_users', 'test_ui005_academic',
    'test_ui006_hotfix', 'test_ui006_reporting', 'test_ui007_student_features',
    'test_ui007a_student_workspace', 'test_ui008_tutor_features', 'test_ui009_live_refresh',
    'test_ui009b_realtime', 'test_ui010_polish',
)
QA_MODULES = (
    'test_qa002a_session', 'test_qa002b_business', 'test_qa002c_rag_integrity',
    'test_qa003_live', 'test_qa004_live', 'test_qa005_ui_stress', 'test_qa006_release_audit',
)
# Reviewed compatibility SQL from the QA003–QA005 source baseline. Normalized
# LF/final-newline hashing handles Windows transport; no hash rewriting.
COMPAT_SHA256 = '02f433f0e56defe42d4664414a9a1872a9de9100b33dbbfeca86923981b7af0c'
WORKER_TAG = 'QA006_RESULT='


class QAReport(Report):
    def finish(self):
        print('Ringkasan QA006: ' + ', '.join(f'{n} {state}' for state, n in self.counts.items()))
        return int(bool(self.counts['TEMUAN'] or self.counts['ERROR']))


def source_check(root=ROOT):
    paths = sorted(p for folder in ('app','tools','tests') for p in (root/folder).rglob('*.py')
                   if '__pycache__' not in p.parts)
    require(bool(paths) and (root/'app/main.py').is_file(), 'Source entry point tidak lengkap.')
    issues = 0
    for path in paths:
        try:
            # Compile bytes in memory only: never import test/demo modules.
            if path.is_symlink() or root.resolve() not in path.resolve().parents:
                raise ValueError
            compile(path.read_bytes(), str(path.relative_to(root)), 'exec')
        except (OSError, SyntaxError, ValueError):
            issues += 1
    require(not issues, f'{issues} file Python gagal kompilasi atau path tidak aman.')
    return f'{len(paths)} file Python dapat dikompilasi (tanpa import)'


def schema_check(root=ROOT):
    base = root/'sql/schema.sql'
    compat = root/'sql/02_kompatibilitas_dan_operasional.sql'
    require(base.is_file() and compat.is_file(), 'DDL utama/lapisan kompatibilitas tidak ditemukan.')
    physical = set(re.findall(r'(?im)^\s*CREATE\s+TABLE\s+(?:public\.)?([a-z_][a-z0-9_]*)\s*\(',base.read_text(encoding='utf-8-sig')))
    views = set(re.findall(r'(?im)^\s*CREATE\s+(?:OR\s+REPLACE\s+)?VIEW\s+(?:public\.)?([a-z_][a-z0-9_]*)\s+AS\b',compat.read_text(encoding='utf-8-sig')))
    require(physical == set(TABLES), 'Daftar 18 tabel fisik berbeda dari kontrak QA003.')
    require(set(VIEWS) <= views, 'View kompatibilitas tidak lengkap.')
    require(fingerprint(compat)==COMPAT_SHA256,
            'Isi SQL kompatibilitas berbeda dari baseline QA003; review sebelum rilis.')
    return '18 tabel fisik, 18 view kompatibilitas; DDL kompatibilitas cocok baseline'


def check_manifest():
    ok, differences = verify()
    require(ok, f'{len(differences)} source/dokumen knowledge belum cocok.')
    return '139 sumber + 3 dokumen; ACL Admin dan fingerprint terverifikasi'


def dependency_check(root=ROOT):
    """Use installed metadata, not package installation or network calls."""
    try:
        from packaging.requirements import Requirement
    except ImportError:
        raise CheckFailed('Dependensi packaging belum tersedia (diperlukan untuk audit versi).') from None
    reqs = []
    for line in (root/'requirements.txt').read_text(encoding='utf-8-sig').splitlines():
        line = line.strip()
        if line and not line.startswith('#'):
            reqs.append(Requirement(line))
    require(bool(reqs),'requirements.txt kosong.')
    missing = []
    mismatched = []
    checked = 0
    for req in reqs:
        if req.marker is not None and not req.marker.evaluate():
            continue
        checked += 1
        try:
            current = metadata.version(req.name)
        except metadata.PackageNotFoundError:
            missing.append(req.name)
            continue
        if not req.specifier.contains(current, prereleases=True):
            mismatched.append(req.name)
        # psycopg's pool is required; binary wheel is a dependency in the
        # declared extra but local libpq implementations also work.
        if req.name.lower() == 'psycopg' and 'pool' in req.extras:
            try:
                metadata.version('psycopg-pool')
            except metadata.PackageNotFoundError:
                missing.append('psycopg-pool')
    require(not missing and not mismatched,
            'Dependensi: '
            + ('belum ada ' + ', '.join(missing) if missing else 'tidak ada yang hilang')
            + ('; versi di luar requirements: ' + ', '.join(mismatched) if mismatched else ''))
    return f'{checked} paket utama sesuai requirements'


def check_settings(cfg):
    require(cfg.DB_TARGET == 'local' and cfg.DB_CONFIG.get('dbname') == 'sibima_db',
            'Target database harus local/sibima_db.')
    for key in ('host','port','user','password'):
        require(bool(str(cfg.DB_CONFIG.get(key) or '').strip()), 'Konfigurasi DB belum lengkap.')
    try:
        valid_port = 1 <= int(cfg.DB_CONFIG['port']) <= 65535
    except (ValueError, TypeError):
        valid_port = False
    require(valid_port, 'DB_PORT tidak valid.')
    require(cfg.OTP_MODE in ('simulasi','email') and cfg.OTP_EXPIRE_MINUTES > 0 and cfg.OTP_MAX_ATTEMPTS > 0,
            'Konfigurasi OTP tidak valid.')
    require(cfg.MAX_LOGIN_ATTEMPTS > 0 and cfg.LOCK_MINUTES > 0, 'Konfigurasi lockout tidak valid.')
    require(bool(cfg.GEMINI_API_KEY.strip()) and bool(cfg.GEMINI_MODEL.strip()),
            'Konfigurasi Gemini belum lengkap.')
    require(cfg.GEMINI_THINKING_LEVEL in ('low','medium','high') and
            1 <= cfg.GEMINI_MAX_ATTEMPTS <= 3 and 10 <= cfg.GEMINI_TIMEOUT_SECONDS <= 300,
            'Konfigurasi batas Gemini tidak valid.')
    if cfg.OTP_MODE == 'email':
        require(bool(cfg.SMTP_HOST and cfg.SMTP_USER and cfg.SMTP_PASSWORD)
                and 1 <= cfg.SMTP_PORT <= 65535, 'OTP email aktif tetapi konfigurasi SMTP belum lengkap.')
    return 'DB local/sibima_db; OTP/login/Gemini tersedia (nilai rahasia disembunyikan)'


def config_check():
    try:
        from app import config
    except Exception:
        raise CheckFailed('app.config gagal dimuat; periksa .env dan target sibima_db.') from None
    return check_settings(config)


def index_check():
    from app.services.rag.rag_chat_tool import _configured_path, rag_enabled
    source = _configured_path(os.getenv('SIBIMA_RAG_SOURCE_ROOT'),'knowledge/verified')
    index = _configured_path(os.getenv('SIBIMA_RAG_INDEX_DIR'),'knowledge/index_verified')
    require(source == (ROOT/'knowledge/verified').resolve() and source not in index.parents and source != index,
            'Sumber RAG harus verified dan indeks berada di folder terpisah.')
    require(index.is_dir() and (index/'chroma.sqlite3').is_file(),
            'File indeks verified belum ditemukan. Jalankan tools/rebuild_verified_index.py --build bila diperlukan.')
    state = 'aktif' if rag_enabled() else 'opt-in belum aktif di proses ini'
    return f'File indeks ada; RAG {state} (isi vector tidak dibuka/diubah)'


def tracked_risks(paths):
    """Filename-only safeguards; never read staged secrets or Git history."""
    secret, generated = [], []
    for path in paths:
        p = PurePosixPath(path.lower())
        name = p.name
        if ((name == '.env' or name.startswith('.env.')) and name not in
                ('.env.example','.env.sample','.env.template','.env.dist')
                or p.suffix in ('.pem','.key','.pfx','.p12')
                or name in ('id_rsa','id_ed25519','credentials.json','service_account.json')):
            secret.append(path)
        if (any(part in ('.venv','__pycache__') for part in p.parts) or
                p.parts and p.parts[0] in ('bukti','laporan') and name != '.gitkeep' or
                len(p.parts)>1 and p.parts[0]=='knowledge' and p.parts[1].startswith('index')):
            generated.append(path)
    return secret,generated


def git_check(root=ROOT):
    # --cached examines current index, not committed history or untracked data.
    try:
        run = subprocess.run(['git','ls-files','--cached','-z'],cwd=root,
                             capture_output=True,timeout=10,check=False)
    except (FileNotFoundError, subprocess.TimeoutExpired):
        raise CheckFailed('Git belum tersedia atau pemeriksaan melebihi batas waktu.') from None
    require(run.returncode == 0, 'Folder proyek bukan working tree Git.')
    paths = run.stdout.decode('utf-8',errors='replace').split('\0')
    secret, generated = tracked_risks([p for p in paths if p])
    ignored = subprocess.run(['git','check-ignore','-q','--','.env'],cwd=root,
                             capture_output=True,timeout=10,check=False)
    require(not secret and not generated and ignored.returncode==0,
            f'Perlu review Git: {len(secret)} file berpotensi rahasia, {len(generated)} file keluaran/cache terlacak; '
            + ('.env sudah di-ignore.' if ignored.returncode==0 else '.env belum di-ignore.'))
    return '.env di-ignore; tidak ada file berpotensi rahasia/keluaran yang terlacak (cek nama file saja)'


class BlockPool:
    def connection(self,*_args,**_kwargs):
        raise RuntimeError('QA006 offline: koneksi DB diblokir.')


def offline_guard():
    """Child process only. No production pool or .env credentials for tests."""
    prefixes=('DB_', 'SUPABASE_', 'SMTP_', 'GEMINI_', 'SIBIMA_', 'OTP_')
    for key in tuple(os.environ):
        if key.startswith(prefixes) or key in ('MAX_LOGIN_ATTEMPTS','LOCK_MINUTES','PAYMENT_SIMULATION_SUCCESS_RATE'):
            os.environ.pop(key,None)
    os.environ.update(DB_TARGET='local',DB_NAME='sibima_db',DB_HOST='invalid.invalid',
                      DB_PORT='1',DB_USER='qa_offline',DB_PASSWORD='qa_offline',
                      GEMINI_API_KEY='',SMTP_HOST='',SMTP_USER='',SMTP_PASSWORD='',
                      SIBIMA_RAG_ENABLED='false',SIBIMA_NO_REALTIME='0')
    import dotenv
    dotenv.load_dotenv=lambda *_args,**_kwargs:False
    db=ModuleType('app.db')
    db.pool=BlockPool()
    db.conninfo=''
    db.tutup_pool=lambda:None
    sys.modules['app.db']=db
    from app import realtime
    def blocked(*_args,**_kwargs):
        raise RuntimeError('QA006 offline: I/O diblokir.')
    realtime._default_connect=blocked
    # Additional direct-connection guards when drivers are installed. Tests
    # can inject doubles as before. No provider/SMTP traffic from QA.
    import smtplib
    smtplib.SMTP=blocked
    smtplib.SMTP_SSL=blocked
    try:
        import psycopg
        psycopg.connect=blocked
    except ImportError:
        pass
    try:
        from google import genai
        genai.Client=blocked
    except ImportError:
        pass


def worker(group):
    offline_guard()
    sys.path.insert(0,str(ROOT/'tests'))
    if group == 'smoke':
        from tools import qa001_offline as smoke
        # Do not relay arbitrary exception details from old QA scripts.
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            smoke.RESULTS.clear()
            rc=smoke.main()
        result={'total':len(smoke.RESULTS),
                'failed':sum(state=='TEMUAN' for _,state in smoke.RESULTS),
                'errors':sum(state=='ERROR' for _,state in smoke.RESULTS),'skipped':0,'cases':[]}
        if rc and not (result['failed'] or result['errors']):
            result['errors']=1
    else:
        modules=UI_MODULES if group=='ui' else QA_MODULES
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            suite=unittest.defaultTestLoader.loadTestsFromNames(modules)
            outcome=unittest.TextTestRunner(stream=io.StringIO(),verbosity=0).run(suite)
        result={'total':outcome.testsRun,'failed':len(outcome.failures),'errors':len(outcome.errors),
                'skipped':len(outcome.skipped),'cases':[
                    test.id() for test,_ in outcome.failures + outcome.errors + outcome.skipped][:12]}
    print(WORKER_TAG+json.dumps(result))
    return int(bool(result['failed'] or result['errors'] or result['skipped']))


def parse_worker(output, minimum):
    lines=[line[len(WORKER_TAG):] for line in output.splitlines() if line.startswith(WORKER_TAG)]
    require(len(lines)==1,'Ringkasan child process tidak tersedia.')
    try:
        result=json.loads(lines[0])
        nums=[result[k] for k in ('total','failed','errors','skipped')]
        cases=result['cases']
        if not all(type(n) is int and n>=0 for n in nums) or sum(nums[1:])>nums[0] or not isinstance(cases,list):
            raise ValueError
    except (KeyError, TypeError, ValueError):
        raise CheckFailed('Ringkasan child process tidak valid.') from None
    require(nums[0]>=minimum,'Jumlah pengujian di bawah baseline; tes mungkin hilang.')
    return result


def run_group(group,minimum):
    started=subprocess.run([sys.executable,str(Path(__file__).resolve()),'--worker',group],
                           cwd=ROOT,capture_output=True,text=True,encoding='utf-8',
                           errors='replace',timeout=240,check=False,
                           env={**os.environ,'PYTHONIOENCODING':'utf-8','PYTHONDONTWRITEBYTECODE':'1'})
    result=parse_worker(started.stdout,minimum)
    failed=result['failed']+result['errors']+result['skipped']
    if failed or started.returncode:
        # Include only safe test identifiers, not traceback, env or row contents.
        names=[n for n in result['cases'] if isinstance(n,str) and
               re.fullmatch(r'[A-Za-z0-9_.]{1,170}',n)]
        raise CheckFailed(f'{result["total"]} tes; gagal {result["failed"]}, error {result["errors"]}, skip {result["skipped"]}'
                          + ('; cek '+', '.join(names) if names else ''))
    return f'{result["total"]} tes lulus; tanpa koneksi eksternal'


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    mode=parser.add_mutually_exclusive_group()
    mode.add_argument('--offline-only',action='store_true',help='Lewati konfigurasi lokal/indeks/Git/dependensi.')
    mode.add_argument('--local-only',action='store_true',help='Ulangi hanya persiapan lokal tanpa suite regresi.')
    mode.add_argument('--worker',choices=('smoke','ui','qa'),help=argparse.SUPPRESS)
    args=parser.parse_args(argv)
    if args.worker:
        return worker(args.worker)
    report=QAReport()
    print('QA006 FINAL RELEASE AUDIT · read-only · tanpa DB/API/SMTP/Git push',flush=True)
    if args.local_only:
        report.emit('SKIP','Source dan regresi','--local-only')
    else:
        report.check('Source syntax',source_check)
        report.check('Kontrak schema',schema_check)
        report.check('Integritas knowledge',check_manifest)
        report.check('QA001 offline',lambda:run_group('smoke',9))
        report.check('Regresi UI001–UI010',lambda:run_group('ui',260))
        report.check('Regresi QA002–QA006',lambda:run_group('qa',101))
    if args.offline_only:
        report.emit('SKIP','Kesiapan lokal','--offline-only')
    else:
        report.check('Dependensi terpasang',dependency_check)
        config_ok=report.check('Konfigurasi .env',config_check)
        if config_ok:
            report.check('Kesiapan indeks RAG',index_check)
        else:
            report.emit('SKIP','Kesiapan indeks RAG','konfigurasi belum lolos')
        report.check('Higiene file Git',git_check)
    print('Catatan: tidak menguji kembali API/DB live, tidak menjalankan seluruh pytest lama, '
          'dan belum menggantikan UAT bisnis multi-terminal/SMTP.')
    return report.finish()


if __name__=='__main__':
    raise SystemExit(main())
