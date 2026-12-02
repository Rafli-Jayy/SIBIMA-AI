"""QA003 live diagnostics for sibima_db, no persistent data or schema changes.

Default: database/schema probes, two real LISTEN connections, two SELECT
readers and one publisher. Only a private transient NOTIFY channel is used.
Optional --roles: interactive read-only authentication of operator-owned demo
accounts; no changes to lockout, last_login, data, or password.
No API, SMTP, or dumps. No connection secrets or row contents are printed.
"""
from __future__ import annotations

import argparse
import asyncio
from contextlib import contextmanager, ExitStack
from getpass import getpass, GetPassWarning
from math import ceil
import os
from pathlib import Path
import statistics
import sys
from time import perf_counter
from unittest.mock import patch
from uuid import uuid4
import warnings

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app import realtime, session
from app.ui import live_refresh as live

TABLES = (
    'pengguna', 'siswa', 'tutor', 'kode_otp', 'program_bimbel', 'ruangan',
    'jadwal_kelas', 'pertemuan_kelas', 'kehadiran', 'nilai', 'pendaftaran',
    'tagihan', 'pembayaran', 'pengembalian_pembayaran', 'pengumuman',
    'target_pengumuman', 'pembacaan_pengumuman', 'log_aktivitas',
)
VIEWS = (
    'users', 'students', 'tutors', 'otp_codes', 'programs', 'rooms',
    'schedules', 'class_sessions', 'attendances', 'grades', 'enrollments',
    'invoices', 'payments', 'payment_refunds', 'announcements',
    'announcement_targets', 'announcement_reads', 'activity_logs',
)
ROLE_PROBES = {
    'admin': 'get_admin_overview',
    'tutor': 'get_my_teaching_schedule',
    'siswa': 'get_my_invoices',
}


class CheckFailed(RuntimeError):
    """Only fixed, non-sensitive descriptions should be used."""


def require(condition, message):
    if not condition:
        raise CheckFailed(message)


def connect_factory():
    """Do not import app.db: it would start the application's shared pool."""
    import psycopg
    from app.config import DB_CONFIG, DB_TARGET
    require(DB_TARGET == 'local' and DB_CONFIG.get('dbname') == 'sibima_db',
            'Database tujuan harus sibima_db (local).')
    require(all(DB_CONFIG.get(k) for k in ('host', 'port', 'dbname', 'user', 'password')),
            'Konfigurasi database belum lengkap.')
    settings = {key: value for key, value in DB_CONFIG.items() if value not in (None, '')}

    def connect(*, read_only=True, autocommit=True):
        conn = psycopg.connect(**settings, autocommit=True, connect_timeout=5)
        try:
            require(conn.execute('SELECT current_database()').fetchone()[0] == 'sibima_db',
                    'Database server bukan sibima_db.')
            conn.execute("SET statement_timeout = '5000ms'")
            if read_only:
                conn.execute('SET default_transaction_read_only = on')
                require(conn.execute('SHOW transaction_read_only').fetchone()[0] == 'on',
                        'Koneksi read-only gagal.')
            conn.autocommit = autocommit
            return conn
        except BaseException:
            conn.close()
            raise

    return connect


def check_schema(connect):
    with connect() as conn:
        schema = conn.execute(
            "SELECT table_name, table_type FROM information_schema.tables "
            "WHERE table_schema = 'public' AND table_name = ANY(%s)",
            (list(TABLES + VIEWS),),
        ).fetchall()
        kinds = dict(schema)
        tables = sum(kinds.get(name) == 'BASE TABLE' for name in TABLES)
        views = sum(kinds.get(name) == 'VIEW' for name in VIEWS)
        require(tables == len(TABLES) and views == len(VIEWS),
                f'Schema tidak lengkap: {tables}/{len(TABLES)} tabel, {views}/{len(VIEWS)} view kompatibilitas.')
        return tables, views


def measure_ping(connect, samples=10):
    elapsed = []
    with connect() as conn:
        for _ in range(samples):
            start = perf_counter()
            require(conn.execute('SELECT 1').fetchone() == (1,), 'SELECT probe gagal.')
            elapsed.append((perf_counter() - start) * 1000)
    return summarize(elapsed)


def summarize(values):
    require(bool(values), 'Tidak ada sampel.')
    ordered = sorted(values)
    return {'samples': len(ordered), 'median': statistics.median(ordered),
            'p95': ordered[ceil(len(ordered) * .95) - 1], 'max': ordered[-1]}


async def until(predicate, timeout, message):
    deadline = perf_counter() + timeout
    while not predicate():
        if perf_counter() >= deadline:
            raise CheckFailed(message)
        await asyncio.sleep(.005)


async def measure_realtime(connect, *, events=20, timeout=5., fallback=1.5):
    """Uses the installed publisher, listener and poll functions with real DB.

    The serial is a local probe parameter passed into SELECT, not an entity
    written into PostgreSQL. This measures commit/hint/wakeup/query/callback,
    NOT a complete dashboard rendering or a saved business transaction.
    """
    require(1 <= events <= 50 and timeout > 0 and fallback > 0, 'Parameter probe tidak valid.')
    channel = 'sibima_qa003_' + uuid4().hex
    signals = [realtime.ChangeSignal(), realtime.ChangeSignal()]
    received = [[], []]
    timings = [[], []]
    errors = []
    tasks = []
    marker = 0
    listener_pids = []
    with ExitStack() as stack:
        # Process-local override only; other app terminals still use sibima_ui_v1.
        stack.enter_context(patch.object(realtime, 'CHANNEL', channel))
        stack.enter_context(patch.dict(os.environ, {'SIBIMA_NO_REALTIME': '0'}))
        writer = stack.enter_context(connect(read_only=False, autocommit=False))
        readers = [stack.enter_context(connect()) for _ in signals]

        def listener_connect():
            conn = connect()
            listener_pids.append(conn.info.backend_pid)
            return conn

        async def read(index):
            value = marker
            def snapshot():
                row = readers[index].execute('SELECT %s::integer, current_database()', (value,)).fetchone()
                require(row == (value, 'sibima_db'), 'Probe snapshot tidak sesuai.')
                return value
            return await asyncio.to_thread(snapshot)

        def apply(index, value):
            received[index].append((value, signals[index].version, perf_counter()))

        try:
            for signal in signals:
                tasks.append(asyncio.create_task(realtime.listen_changes(signal, connect=listener_connect)))
            await until(lambda: all(s.listener_connected for s in signals),
                        max(12., timeout), 'Dua listener PostgreSQL belum terhubung.')
            pids = [writer.info.backend_pid, *(conn.info.backend_pid for conn in readers), *listener_pids]
            require(len(pids) == 5 and len(set(pids)) == 5,
                    'Probe membutuhkan lima backend PostgreSQL independen.')
            for signal in signals:
                signal.wake.clear()

            # Validate that an aborted transaction never sends a notification.
            initial = [s.version for s in signals]
            writer.execute('SELECT pg_notify(%s, %s)', (channel, 'rollback-probe'))
            writer.rollback()
            await asyncio.sleep(.55)
            require([s.version for s in signals] == initial,
                    'Event rollback diterima atau listener reconnect.')
            require(all(s.listener_connected for s in signals), 'Listener terputus saat probe rollback.')

            # The fallback is intentionally longer than the event timeout: a
            # polling-only update cannot masquerade as a successful NOTIFY.
            for i, signal in enumerate(signals):
                tasks.append(asyncio.create_task(live.poll(
                    lambda i=i: read(i), lambda value, i=i: apply(i, value),
                    errors.append, lambda: True, delay=max(30., timeout*3), wake=signal.wake)))
            await asyncio.sleep(0)
            for value in range(1, events + 1):
                marker = value
                before = [s.version for s in signals]
                started = perf_counter()
                def publish():
                    writer.execute('SELECT 1')
                    realtime.commit_and_notify(writer)
                await asyncio.to_thread(publish)
                await until(
                    lambda: bool(errors) or all(
                        rows and rows[-1][0] == value and rows[-1][1] > before[i]
                        for i, rows in enumerate(received)),
                    timeout, f'Event ke-{value} tidak mencapai kedua pembaca sebelum timeout.')
                require(not errors, 'Pembacaan ulang gagal.')
                require(len(listener_pids) == 2 and all(s.listener_connected for s in signals),
                        'Listener reconnect/terputus selama pengukuran.')
                for i, rows in enumerate(received):
                    timings[i].append((rows[-1][2] - started) * 1000)

            # A separate real SELECT through polling, with NO event sent.
            marker = events + 1
            fallback_start = perf_counter()
            fallback_seen = []
            task = asyncio.create_task(live.poll(
                lambda: read(0), lambda value: fallback_seen.append((value, perf_counter())),
                errors.append, lambda: not fallback_seen, delay=fallback, wake=None))
            tasks.append(task)
            await until(lambda: bool(fallback_seen) or bool(errors), fallback + timeout,
                        'Polling fallback tidak menyelesaikan pembacaan ulang.')
            require(not errors and fallback_seen[0][0] == marker, 'Snapshot fallback gagal.')
            fallback_ms = (fallback_seen[0][1] - fallback_start) * 1000
            return {'events': events, 'listeners': 2,
                    'listener_1': summarize(timings[0]), 'listener_2': summarize(timings[1]),
                    'combined': summarize(timings[0] + timings[1]),
                    'fallback_ms': fallback_ms}
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            # A reader may still be finishing a bounded SELECT; cancellation
            # never causes a business write or notification retry.


class ReadOnlyPool:
    def __init__(self, connect):
        self.connect = connect

    @contextmanager
    def connection(self, **_kwargs):
        with self.connect() as conn:
            yield conn


def verify_demo_login(connect, role, username, password, *, verify_password):
    """Local QA authentication only; no normal login side effects."""
    with connect() as conn:
        row = conn.execute(
            "SELECT id, role::text, status::text, email_verified, must_change_password, "
            "(locked_until IS NULL OR locked_until <= now()), password_hash "
            "FROM users WHERE lower(username) = lower(%s)", (username,)).fetchone()
    if (not row or row[1] != role or row[2] != 'aktif'
            or not row[3] or row[4] or not row[5]
            or not verify_password(password, row[6])):
        raise CheckFailed('Kredensial atau status akun demo tidak memenuhi syarat.')
    return {'id': row[0], 'role': role, 'status': 'aktif', 'email_verified': True}


def expect_denied(fn, error=PermissionError):
    try:
        fn()
    except error:
        return
    raise CheckFailed('Operasi yang harus ditolak ternyata diterima.')


def probe_role(connect, identity):
    from app.repositories.ai_read_repo import AIReadRepository
    from app.services.ai_tool_controller import (
        AIToolController, GENERAL_SCHEMA_TOOL, GENERAL_QUERY_TOOL, MULTI_QUERY_TOOL,
    )
    role = identity['role']
    repo = AIReadRepository(pool=ReadOnlyPool(connect))
    session.set_user(identity)
    try:
        controller = AIToolController(role, repo=repo, rag_tool=False)
        result = controller.execute('get_my_identity', {})
        rows = result.get('data', [])
        require(len(rows) == 1 and rows[0].get('user_id') == identity['id']
                and rows[0].get('role') == role, 'Identitas DB tidak sesuai akun demo.')
        controller.execute(ROLE_PROBES[role], {})
        expect_denied(lambda: controller.execute('get_my_identity', {'user_id': identity['id']}), ValueError)
        wrong = 'tutor' if role == 'admin' else 'admin'
        expect_denied(lambda: repo.execute(identity['id'], wrong, 'get_my_identity', {}))
        if role != 'admin':
            expect_denied(lambda: controller.execute('get_admin_overview', {}))
        if role == 'siswa':
            for name in (GENERAL_SCHEMA_TOOL, GENERAL_QUERY_TOOL, MULTI_QUERY_TOOL):
                expect_denied(lambda name=name: controller.execute(name, {}))
        session.logout()
        expect_denied(lambda: controller.execute('get_my_identity', {}))
    finally:
        session.logout()


def run_roles(connect, report):
    require(sys.stdin.isatty(), '--roles memerlukan terminal interaktif; password tidak boleh dipipe.')
    from app.utils.security import verifikasi_password
    print('Gunakan akun demo milikmu. Input password disembunyikan; tidak disimpan.')
    for role in ROLE_PROBES:
        def check():
            username = input(f'Username demo {role}: ').strip()
            with warnings.catch_warnings():
                warnings.simplefilter('error', GetPassWarning)
                password = getpass(f'Password demo {role}: ')
            try:
                identity = verify_demo_login(connect, role, username, password,
                                             verify_password=verifikasi_password)
            finally:
                del password
            probe_role(connect, identity)
            return 'identitas, query sah, dan penolakan lintas-role'
        report.check('Role live: ' + role, check)


class Report:
    def __init__(self):
        self.counts = {'LULUS': 0, 'TEMUAN': 0, 'ERROR': 0, 'SKIP': 0}

    def emit(self, status, name, detail=''):
        self.counts[status] += 1
        print(f'[{status}] {name}' + (f' | {detail}' if detail else ''), flush=True)

    def check(self, name, fn):
        try:
            detail = fn()
        except CheckFailed as exc:
            self.emit('TEMUAN', name, str(exc))
            return False
        except Exception as exc:
            # Raw DB exceptions can expose server/credentials/data.
            self.emit('ERROR', name, type(exc).__name__)
            return False
        self.emit('LULUS', name, detail or '')
        return True

    def finish(self):
        print('Ringkasan QA003: ' + ', '.join(f'{n} {state}' for state, n in self.counts.items()))
        return int(bool(self.counts['TEMUAN'] or self.counts['ERROR']))


def format_metrics(stats):
    return (f"{stats['samples']} sampel | median {stats['median']:.1f} ms, "
            f"p95 {stats['p95']:.1f} ms, max {stats['max']:.1f} ms")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--events', type=int, choices=range(1, 51), default=20,
                        metavar='1..50')
    parser.add_argument('--roles', action='store_true', help='Uji role dengan akun demo milik operator.')
    args = parser.parse_args()
    report = Report()
    print('QA003 LIVE · tanpa perubahan tabel, akun, atau data · tanpa API/SMTP')
    try:
        connect = connect_factory()
    except ModuleNotFoundError:
        report.emit('ERROR', 'Konfigurasi PostgreSQL', 'Dependensi belum terpasang di interpreter ini.')
        return report.finish()
    except CheckFailed as exc:
        report.emit('TEMUAN', 'Konfigurasi PostgreSQL', str(exc))
        return report.finish()
    except Exception as exc:
        report.emit('ERROR', 'Konfigurasi PostgreSQL', type(exc).__name__)
        return report.finish()
    if not report.check('Schema dan koneksi read-only', lambda: (
            lambda counts: f'{counts[0]} tabel fisik · {counts[1]} view kompatibilitas'
            )(check_schema(connect))):
        report.emit('SKIP', 'Realtime & role live', 'koneksi/schema belum siap')
        return report.finish()
    report.check('Round trip SELECT 1', lambda: format_metrics(measure_ping(connect)))
    def events():
        stats = asyncio.run(measure_realtime(connect, events=args.events))
        print('  Listener 1:', format_metrics(stats['listener_1']))
        print('  Listener 2:', format_metrics(stats['listener_2']))
        print(f"  Polling fallback: {stats['fallback_ms']:.1f} ms (interval 1500 ms)")
        return f"{stats['events']} event x 2 listener; " + format_metrics(stats['combined'])
    report.check('Commit + NOTIFY + SELECT + callback (live)', events)
    if args.roles:
        try:
            run_roles(connect, report)
        except (KeyboardInterrupt, EOFError):
            report.emit('SKIP', 'Role live', 'dihentikan operator')
        except CheckFailed as exc:
            report.emit('TEMUAN', 'Role live', str(exc))
        except Exception as exc:
            report.emit('ERROR', 'Role live', type(exc).__name__)
    else:
        report.emit('SKIP', 'Role live', 'opsional: jalankan --roles dengan akun demo')
    print('Catatan: bukan latensi render dashboard atau pengujian mutasi bisnis/concurrency.')
    return report.finish()


if __name__ == '__main__':
    raise SystemExit(main())
