"""QA003 runner unit tests; no live connection, credentials or provider calls."""
from __future__ import annotations

import asyncio
from contextlib import contextmanager, redirect_stdout
from io import StringIO
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from app import realtime, session
from tools import qa003_live as qa
from test_ui009b_realtime import Bus, CommitConn


class Result:
    def __init__(self, row=None, rows=None):
        self.row, self.rows = row, rows

    def fetchone(self):
        return self.row

    def fetchall(self):
        return self.rows


class FakeDB:
    """Model I/O boundaries; not a PostgreSQL emulator."""
    def __init__(self, *, suppress=False):
        self.bus = Bus()
        self.connections = []
        self.commands = []
        self.suppress = suppress

    def connect(self, *, read_only=True, autocommit=True):
        pid = len(self.connections) + 1
        db = self

        class Conn(CommitConn):
            def __init__(self):
                super().__init__(None if db.suppress else db.bus)
                self.info = SimpleNamespace(backend_pid=pid)
                self.listener = None
                self.closed = False

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                self.closed = True
                if self.listener is not None:
                    self.listener.__exit__(*_args)

            @contextmanager
            def cursor(self):
                yield self

            def fetchone(self):
                return ('sibima_db',)

            def notifies(self, **kwargs):
                yield from self.listener.notifies(**kwargs)

            def rollback(self):
                self.pending = None

            def execute(self, sql, params=None):
                db.commands.append((sql, params))
                if sql.startswith('LISTEN '):
                    self.listener = db.bus.connect()
                    self.listener.execute(sql)
                    return Result()
                if sql == 'SELECT current_database()':
                    return Result(('sibima_db',))
                if sql == 'SELECT 1':
                    return Result((1,))
                if sql == 'SELECT %s::integer, current_database()':
                    return Result((params[0], 'sibima_db'))
                if sql.startswith('SELECT pg_notify'):
                    super().execute(sql, params)
                    return Result()
                if 'information_schema.tables' in sql:
                    return Result(rows=[(name, 'BASE TABLE') for name in qa.TABLES]
                                  + [(name, 'VIEW') for name in qa.VIEWS])
                raise AssertionError('Unexpected statement')

        conn = Conn()
        self.connections.append(conn)
        return conn


class RunnerTests(unittest.TestCase):
    def test_summary_math(self):
        self.assertEqual(qa.summarize([1, 9, 2, 8]), {'samples':4, 'median':5., 'p95':9, 'max':9})
        with self.assertRaises(qa.CheckFailed):
            qa.summarize([])

    def test_schema_and_ping(self):
        db = FakeDB()
        self.assertEqual(qa.check_schema(db.connect), (18, 18))
        self.assertEqual(qa.measure_ping(db.connect, 3)['samples'], 3)
        self.assertTrue(all(c.closed for c in db.connections))

    def test_schema_requires_correct_relation_types(self):
        conn = Mock()
        conn.__enter__ = Mock(return_value=conn)
        conn.__exit__ = Mock(return_value=False)
        conn.execute.return_value = Result(rows=[(name, 'VIEW') for name in qa.TABLES + qa.VIEWS])
        with self.assertRaises(qa.CheckFailed):
            qa.check_schema(lambda: conn)

    def test_connection_guard_with_wrong_database(self):
        config = SimpleNamespace(DB_TARGET='local', DB_CONFIG={
            'host':'localhost', 'port':'5432', 'dbname':'sibima_db',
            'user':'test', 'password':'unused',
        })
        conn = Mock()
        conn.execute.return_value = Result(('other_db',))
        driver = SimpleNamespace(connect=Mock(return_value=conn))
        with patch.dict(sys.modules, {'psycopg':driver, 'app.config':config}):
            factory = qa.connect_factory()
            with self.assertRaises(qa.CheckFailed):
                factory()
        conn.close.assert_called_once()
        conn.execute.assert_called_once_with('SELECT current_database()')

    def test_report_redacts_exception_message(self):
        report = qa.Report()
        stream = StringIO()
        with redirect_stdout(stream):
            report.check('Probe', Mock(side_effect=RuntimeError('SECRET-CONNECTION-DETAILS')))
            self.assertEqual(report.finish(), 1)
        self.assertNotIn('SECRET-CONNECTION-DETAILS', stream.getvalue())
        self.assertIn('RuntimeError', stream.getvalue())

    def test_demo_auth_rejects_bad_or_locked_account(self):
        conn = FakeDB().connect()
        conn.execute = Mock(return_value=Result((7, 'siswa', 'aktif', True, False, False, 'dummy')))
        verify = Mock(return_value=True)
        with self.assertRaises(qa.CheckFailed):
            qa.verify_demo_login(lambda:conn, 'siswa','demo','bad',verify_password=verify)
        verify.assert_not_called()
        conn.execute.return_value = Result((7,'siswa','aktif',True,False,True,'dummy'))
        verify.return_value = False
        with self.assertRaises(qa.CheckFailed):
            qa.verify_demo_login(lambda:conn, 'siswa','demo','bad',verify_password=verify)
        verify.return_value = True
        self.assertEqual(qa.verify_demo_login(lambda:conn,'siswa','demo','good',verify_password=verify),
                         {'id':7,'role':'siswa','status':'aktif','email_verified':True})
        self.assertTrue(all(c.args[0].startswith('SELECT ') for c in conn.execute.call_args_list))
        self.assertTrue(all(c.args[1] == ('demo',) for c in conn.execute.call_args_list))

    def test_readonly_pool_requests_default_safe_connection(self):
        factory = Mock(return_value=FakeDB().connect())
        with qa.ReadOnlyPool(factory).connection(timeout=5) as conn:
            self.assertFalse(conn.closed)
        self.assertTrue(conn.closed)
        factory.assert_called_once_with()


class RealtimeTests(unittest.IsolatedAsyncioTestCase):
    async def test_two_listeners_and_fallback(self):
        db = FakeDB()
        original_channel = realtime.CHANNEL
        result = await qa.measure_realtime(db.connect, events=3, timeout=1, fallback=.02)
        self.assertEqual(result['combined']['samples'], 6)
        self.assertEqual(result['listeners'], 2)
        self.assertEqual(result['events'], 3)
        self.assertGreaterEqual(result['fallback_ms'], 15)
        self.assertEqual(len(db.connections), 5)
        self.assertTrue(all(c.closed for c in db.connections))
        self.assertEqual(realtime.CHANNEL, original_channel)
        notified = [params for sql, params in db.commands if sql.startswith('SELECT pg_notify')]
        self.assertEqual(len(notified), 4)  # 1 rollback + 3 committed hints
        self.assertTrue(all(p[0].startswith('sibima_qa003_') for p in notified))
        self.assertTrue(all(p[0] != original_channel for p in notified))
        self.assertTrue(all(sql.startswith(('SELECT ', 'LISTEN ')) for sql, _ in db.commands))

    async def test_no_events_cannot_pass_via_fallback(self):
        db = FakeDB(suppress=True)
        with self.assertRaisesRegex(qa.CheckFailed, 'Event ke-1'):
            await qa.measure_realtime(db.connect, events=1, timeout=.15, fallback=.02)
        self.assertTrue(all(c.closed for c in db.connections))


if __name__ == '__main__':
    unittest.main()
