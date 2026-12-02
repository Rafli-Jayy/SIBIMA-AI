"""QA004: live Gemini streaming + read-only PostgreSQL + optional verified RAG.

Default is an offline manifest preflight. --live explicitly opts in to real
Gemini requests; only scalar counts and approved technical excerpts leave PC.
Use --rag for hybrid DB/RAG and --only ROLE (or rag) to retry one case.
No application code, database records, .env or index rebuilds are performed.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
from getpass import getpass, GetPassWarning
from pathlib import Path
import re
import sys
from time import perf_counter
from types import ModuleType, SimpleNamespace
from unittest.mock import patch
import warnings

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app import session
from tools.qa003_live import (
    CheckFailed, Report, ReadOnlyPool, check_schema, connect_factory,
    require, verify_demo_login,
)
from tools.verify_sibima_knowledge import DOCUMENT_IDS, verify

PROBES = {
    'admin': ('get_admin_overview', 'SELECT COUNT(*) FROM users WHERE role=%s AND status=%s',
              ('siswa', 'aktif'), 'Berapa jumlah akun siswa aktif?'),
    'tutor': ('get_my_teaching_schedule',
              'SELECT LEAST(20, COUNT(*)) FROM schedules s JOIN programs p ON p.id=s.program_id '
              'JOIN rooms r ON r.id=s.room_id WHERE s.tutor_id=%s AND s.aktif=TRUE',
              None, 'Berapa jumlah baris jadwal mengajar saya yang dikembalikan tool (maksimal 20)?'),
    'siswa': ('get_my_invoices',
              'SELECT LEAST(20, COUNT(*)) FROM invoices i JOIN enrollments e ON e.id=i.enrollment_id '
              'JOIN programs p ON p.id=e.program_id WHERE e.student_id=%s',
              None, 'Berapa jumlah baris tagihan saya yang dikembalikan tool (maksimal 20)?'),
}
RAG_QUERY = 'Alur proses pendaftaran SIBIMA setelah pembayaran lunas: menunggu persetujuan Admin atau langsung aktif?'
RAG_TOOL = 'search_knowledge_base'
EXPECTED_PHRASE = 'bukan langsung aktif'
MAX_REQUESTS = 5


class QAReport(Report):
    def finish(self):
        print('Ringkasan QA004: ' + ', '.join(f'{n} {state}' for state, n in self.counts.items()))
        return int(bool(self.counts['TEMUAN'] or self.counts['ERROR']))


def baseline_count(connect, identity):
    _, sql, args, _ = PROBES[identity['role']]
    with connect() as conn:
        value = conn.execute(sql, args if args is not None else (identity['id'],)).fetchone()[0]
    require(type(value) is int and value >= 0, 'Hasil COUNT pembanding tidak valid.')
    return value


def project_count(role, result):
    """Discard all rows/IDs/names before Gemini receives a tool result."""
    rows = result.get('data') if isinstance(result, dict) else None
    require(isinstance(rows, list) and len(rows) <= 20, 'Bentuk data tool tidak sesuai.')
    if role == 'admin':
        require(len(rows) == 1 and isinstance(rows[0], dict), 'Ringkasan Admin tidak valid.')
        count = rows[0].get('siswa_aktif')
    else:
        count = result.get('jumlah_ditampilkan')
        require(type(count) is int and count == len(rows), 'Jumlah baris hasil tool tidak cocok.')
    require(type(count) is int and count >= 0, 'Hitungan tool tidak valid.')
    return count


def verify_rag_result(result):
    require(isinstance(result, dict) and result.get('status') == 'ok',
            'RAG belum menghasilkan kutipan. Periksa indeks verified, embedding, dan kuota.')
    hits = result.get('hasil')
    require(isinstance(hits, list) and 1 <= len(hits) <= 3, 'Jumlah kutipan RAG tidak valid.')
    require(all(isinstance(h, dict) and h.get('document_id') in DOCUMENT_IDS
                and isinstance(h.get('kutipan'), str) for h in hits),
            'RAG mengembalikan sumber di luar tiga dokumen QA002C.')
    require(any(h['document_id'] == DOCUMENT_IDS[0] and EXPECTED_PHRASE in h['kutipan'].casefold()
                for h in hits), 'Kutipan belum membuktikan pembayaran lunas tidak langsung mengaktifkan pendaftaran.')
    return hits


class ProbeController:
    """Narrow QA declarations; real AIToolController still enforces authorization."""
    def __init__(self, controller, *, hybrid=False):
        self.controller = controller
        self.role = controller.role
        self.hybrid = hybrid
        self.rag_tool = controller.rag_tool if hybrid else None
        self.tool_name = PROBES[self.role][0]
        self.counts = []
        self.documents = []
        self.calls = 0
        self.failure = None

    def declarations(self):
        allowed = {self.tool_name, RAG_TOOL} if self.hybrid else {self.tool_name}
        result = [d for d in self.controller.declarations() if d['name'] in allowed]
        require({d['name'] for d in result} == allowed, 'Deklarasi tool QA tidak lengkap.')
        return result

    def execute(self, name, arguments):
        try:
            return self._execute(name, arguments)
        except CheckFailed as exc:
            self.failure = str(exc)
            raise

    def _execute(self, name, arguments):
        self.calls += 1
        require(self.calls <= 5, 'Batas tool QA tercapai.')
        if name == self.tool_name:
            result = self.controller.execute(name, arguments)
            count = project_count(self.role, result)
            self.counts.append(count)
            if self.role == 'admin':
                return {'data': [{'siswa_aktif': count}], 'jumlah_ditampilkan': 1}
            return {'data': [], 'jumlah_ditampilkan': count, 'maksimum_baris': 20,
                    'catatan': 'QA hanya mengirim jumlah baris hasil tool, bukan data pribadi atau total global.'}
        if self.hybrid and name == RAG_TOOL:
            # Query can only be the fixed technical QA topic, not a model-selected
            # file, identity, arbitrary search or raw DB value.
            if not isinstance(arguments, dict) or set(arguments) != {'query'} or not isinstance(arguments['query'], str):
                raise ValueError('Argumen pencarian QA tidak valid.')
            result = self.controller.execute(name, {'query': RAG_QUERY})
            self.documents.extend(verify_rag_result(result))
            return result
        raise PermissionError('Tool di luar cakupan QA004.')


class LimitedInteractions:
    """Forward the real SDK call, enforcing bounded requests and store=False."""
    def __init__(self, real):
        self.real = real
        self.count = 0

    def create(self, **kwargs):
        require(kwargs.get('store') is False, 'Permintaan Gemini mencoba menyimpan sesi.')
        require(self.count < MAX_REQUESTS, 'Batas permintaan Gemini per kasus tercapai.')
        self.count += 1
        return self.real.create(**kwargs)


def prompt_for(role, hybrid=False):
    prompt = PROBES[role][3]
    if hybrid:
        prompt += ' Lalu menurut dokumen alur SIBIMA, apakah pembayaran lunas langsung mengaktifkan pendaftaran?'
        prompt += ' Pakai kedua tool. Baris pertama persis QA004=<angka>; AKTIF=<ya/tidak>.'
    else:
        prompt += ' Pakai tool yang tersedia. Jawab hanya QA004=<angka>.'
    return prompt


def verify_answer(content, expected, hybrid=False):
    require(isinstance(content, str), 'Jawaban final tidak tersedia.')
    first = (content.split('\n\nSumber dokumen yang ditemukan:', 1)[0] if hybrid else content).strip()
    pattern = r'QA004\s*=\s*(\d+)' + (r'\s*;\s*AKTIF\s*=\s*(tidak)' if hybrid else '')
    match = re.fullmatch(pattern, first, flags=re.I)
    require(match is not None, 'Jawaban akhir tidak mengikuti format probe atau fakta dokumen tidak cocok.')
    require(int(match[1]) == expected, 'Angka jawaban Gemini berbeda dari hasil database.')
    if hybrid:
        require('\n\nSumber dokumen yang ditemukan:' in content,
                'Footer sumber dokumen dari aplikasi tidak ada.')


def run_stream(gemini, probe, expected):
    from app.services.ai_db_chat import DatabaseFunctionChat
    from app.services.ai_service import DATABASE_INSTRUCTION, STUDENT_DATABASE_INSTRUCTION, RAG_INSTRUCTION
    instruction = (STUDENT_DATABASE_INSTRUCTION if probe.role == 'siswa' else DATABASE_INSTRUCTION)
    if probe.hybrid:
        instruction += RAG_INSTRUCTION
    instruction += (' QA004 adalah probe format terstruktur. Gunakan hanya tool yang dideklarasikan. '
                    'Bila tool hanya mengembalikan jumlah_ditampilkan, gunakan angka tersebut. '
                    'Ikuti format QA004 yang diminta; jangan sertakan markdown atau narasi tambahan. '
                    'Jangan menebak angka atau mencantumkan identitas. ')
    limit = LimitedInteractions(gemini._client.interactions)
    start = perf_counter()
    final = None
    first_text = None
    with patch.object(gemini, '_client', SimpleNamespace(interactions=limit)):
        for event in DatabaseFunctionChat(gemini, probe).stream([], prompt_for(probe.role, probe.hybrid), instruction):
            if event.kind == 'error':
                if probe.failure is not None:
                    raise CheckFailed(probe.failure)
                # Extract only a recognized HTTP status, never raw model text.
                match = re.search(r'\bhttp=(400|401|403|404|408|429|500|502|503|504)\b', str(event.payload))
                detail = ' (HTTP ' + match[1] + ')' if match else ''
                raise CheckFailed('Streaming/controller Gemini gagal' + detail + '.')
            if event.kind == 'text_chunk' and first_text is None:
                first_text = (perf_counter() - start) * 1000
            if event.kind == 'completed':
                require(final is None, 'Ada lebih dari satu jawaban final.')
                final = event.payload
    require(isinstance(final, dict) and first_text is not None, 'Streaming tidak menghasilkan teks final.')
    require(limit.count >= 2, 'Function calling tidak menjalankan minimal dua putaran Gemini.')
    require(bool(probe.counts) and all(n == expected for n in probe.counts),
            'Tool database tidak dipanggil atau hasilnya berbeda dari COUNT pembanding.')
    if probe.hybrid:
        require(bool(probe.documents), 'Tool knowledge tidak menghasilkan sumber yang membuktikan fakta.')
    verify_answer(final.get('content'), expected, probe.hybrid)
    return f'{limit.count} request API; teks pertama {first_text:.0f} ms; total {(perf_counter()-start)*1000:.0f} ms'


@contextmanager
def readonly_user_repo(pool):
    """Use the actual session.verify -> user_repo path but prevent shared pool startup."""
    from app import repositories
    name = 'app.repositories.user_repo'
    existing = sys.modules.get(name)
    if existing is not None:
        with patch.object(existing, 'pool', pool):
            yield
        return
    # Import the real user_repo with an isolated read-only pool. Restore only
    # these bindings, not all sys.modules (provider imports may occur in QA).
    old_db = sys.modules.get('app.db')
    fake_db = ModuleType('app.db')
    fake_db.pool = pool
    old_attr = getattr(repositories, 'user_repo', None)
    sys.modules['app.db'] = fake_db
    try:
        from app.repositories import user_repo
        yield
    finally:
        sys.modules.pop(name, None)
        if old_attr is None:
            if hasattr(repositories, 'user_repo'):
                delattr(repositories, 'user_repo')
        else:
            repositories.user_repo = old_attr
        if old_db is None:
            sys.modules.pop('app.db', None)
        else:
            sys.modules['app.db'] = old_db


def login_demo(connect, role):
    require(sys.stdin.isatty(), 'Gunakan terminal interaktif untuk input password.')
    from app.utils.security import verifikasi_password
    username = input(f'Username demo {role}: ').strip()
    with warnings.catch_warnings():
        warnings.simplefilter('error', GetPassWarning)
        password = getpass(f'Password login SIBIMA {role}: ')
    try:
        return verify_demo_login(connect, role, username, password, verify_password=verifikasi_password)
    finally:
        del password


def prepare_rag(gemini):
    from app.services.rag.rag_chat_tool import RAGKnowledgeTool
    from app.services.rag.embedding_client import GeminiEmbedder
    from app.services.rag.vector_store import KnowledgeVectorStore
    rag = RAGKnowledgeTool.from_environment()
    require(rag is not None, 'RAG belum aktif (SIBIMA_RAG_ENABLED=true).')
    require(rag.source_root == (ROOT / 'knowledge/verified').resolve(),
            'QA004 hanya menerima knowledge/verified.')
    require(rag.index_dir.is_dir(), 'Indeks verified belum tersedia; jalankan rebuild_verified_index.py --build.')
    # Use the same bounded HTTP configuration as Gemini chat.
    rag._store = KnowledgeVectorStore(source_root=rag.source_root, index_dir=rag.index_dir,
                                     embedder=GeminiEmbedder(api_key='', client=gemini._client))
    return rag


def check_acl(rag):
    for role in ('tutor', 'siswa'):
        result = rag.search(RAG_QUERY, role=role)
        require(result.get('status') == 'no_matches' and result.get('jumlah') == 0
                and not result.get('hasil'), 'Knowledge teknis dapat terbaca role non-Admin.')
    return 'Tutor dan Siswa tidak mendapat kutipan teknis'


def run_case(connect, gemini, identity, *, rag=None):
    from app.repositories.ai_read_repo import AIReadRepository
    from app.services.ai_tool_controller import AIToolController
    pool = ReadOnlyPool(connect)
    expected = baseline_count(connect, identity)
    session.set_user(identity)
    try:
        ctrl = AIToolController(identity['role'], repo=AIReadRepository(pool=pool),
                                rag_tool=rag if rag is not None else False)
        probe = ProbeController(ctrl, hybrid=rag is not None)
        if rag is not None:
            with readonly_user_repo(pool):
                result = run_stream(gemini, probe, expected)
        else:
            result = run_stream(gemini, probe, expected)
        require(baseline_count(connect, identity) == expected,
                'Data pembanding berubah selama tes; ulangi saat data stabil.')
        return 'hitungan cocok dengan SELECT pembanding; ' + result
    finally:
        session.logout()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--live', action='store_true', help='Izin mengirim hitungan demo ke Gemini API.')
    parser.add_argument('--rag', action='store_true', help='Sertakan hybrid DB + dokumen Admin terverifikasi.')
    parser.add_argument('--only', choices=(*PROBES, 'rag'), help='Uji ulang hanya satu role atau RAG.')
    args = parser.parse_args(argv)
    if (args.rag or args.only) and not args.live:
        parser.error('--rag/--only memerlukan --live')
    report = QAReport()
    print('QA004 · Gemini & RAG · database READ ONLY · tanpa perubahan akun / .env')
    if not report.check('Manifest verified', lambda: require(verify()[0], 'Manifest knowledge tidak cocok.') or
                        '3 dokumen teknis sesuai source'):
        report.emit('SKIP', 'Live API', 'manifest harus lulus dahulu')
        return report.finish()
    if not args.live:
        report.emit('SKIP', 'Live API', 'gunakan --live; tambahkan --rag untuk pengujian hybrid')
        return report.finish()
    print('API sungguhan (memakai kuota). Gunakan akun demo milikmu. '
          'Hanya hitungan dan kutipan teknis verified dikirim; password tidak dikirim.', flush=True)
    try:
        connect = connect_factory()
        check_schema(connect)
        from app.config import GEMINI_API_KEY, GEMINI_MODEL, GEMINI_THINKING_LEVEL, GEMINI_TIMEOUT_SECONDS
        from app.services.gemini_client import GeminiClient, GeminiOptions
        gemini = GeminiClient(GeminiOptions(api_key=GEMINI_API_KEY, model=GEMINI_MODEL,
                                            thinking_level=GEMINI_THINKING_LEVEL,
                                            timeout_seconds=GEMINI_TIMEOUT_SECONDS,
                                            max_attempts=1, google_search_enabled=False))
    except Exception as exc:
        report.emit('ERROR', 'Konfigurasi live', type(exc).__name__)
        return report.finish()
    try:
        rag_requested = args.rag or args.only == 'rag'
        rag = None
        if rag_requested:
            def configure():
                nonlocal rag
                rag = prepare_rag(gemini)
                return check_acl(rag)
            if not report.check('RAG konfigurasi & ACL', configure):
                rag = None
        else:
            report.emit('SKIP', 'RAG hybrid', 'tambahkan --rag atau --only rag')
        roles = ([args.only] if args.only in PROBES else
                 ['admin'] if args.only == 'rag' else list(PROBES))
        for role in roles:
            identity = None
            def auth():
                nonlocal identity
                identity = login_demo(connect, role)
                return 'akun demo aktif, terverifikasi, tidak terkunci'
            if not report.check('Validasi akun ' + role, auth):
                report.emit('SKIP', 'Gemini ' + role, 'akun demo belum lolos')
                if role == 'admin' and rag_requested:
                    report.emit('SKIP', 'Hybrid Admin', 'akun demo belum lolos')
                continue
            if args.only != 'rag':
                report.check('Gemini + PostgreSQL ' + role,
                             lambda: run_case(connect, gemini, identity))
            if role == 'admin' and rag_requested:
                if rag is None:
                    report.emit('SKIP', 'Hybrid Admin', 'konfigurasi RAG belum lulus')
                else:
                    report.check('Hybrid Admin: Gemini + PostgreSQL + RAG',
                                 lambda: run_case(connect, gemini, identity, rag=rag))
        if rag_requested and 'admin' not in roles:
            report.emit('SKIP', 'Hybrid Admin', '--only memilih role non-Admin')
    except (KeyboardInterrupt, EOFError):
        report.emit('SKIP', 'Live API', 'dihentikan operator')
    finally:
        session.logout()
        gemini.close()
    print('Catatan: probe angka terbatas; bukan audit seluruh tool, jawaban bebas, atau render UI.')
    return report.finish()


if __name__ == '__main__':
    raise SystemExit(main())
