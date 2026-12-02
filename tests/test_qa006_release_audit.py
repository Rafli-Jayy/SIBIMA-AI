"""Audit runner tests; read-only checks against fixtures; never live I/O."""
from pathlib import Path
import json
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from tools import qa006_release_audit as qa


def settings(**overrides):
    params=dict(DB_TARGET='local',DB_CONFIG={'dbname':'sibima_db','host':'localhost','port':5432,
                                             'user':'demo','password':'TEST-secret'},
                OTP_MODE='simulasi',OTP_EXPIRE_MINUTES=5,OTP_MAX_ATTEMPTS=3,
                MAX_LOGIN_ATTEMPTS=3,LOCK_MINUTES=5,
                GEMINI_API_KEY='TEST-api-secret',GEMINI_MODEL='test-model',
                GEMINI_THINKING_LEVEL='medium',GEMINI_MAX_ATTEMPTS=3,GEMINI_TIMEOUT_SECONDS=60,
                SMTP_HOST='',SMTP_USER='',SMTP_PASSWORD='',SMTP_PORT=587)
    params.update(overrides)
    return SimpleNamespace(**params)


class ReleaseAuditTests(unittest.TestCase):
    def test_source_compilation_never_executes(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)
            (root/'app').mkdir()
            path=root/'app/main.py'
            path.write_text("raise RuntimeError('must not run')\n",encoding='utf-8')
            self.assertIn('1 file',qa.source_check(root))
            path.write_text('def broken(\n',encoding='utf-8')
            with self.assertRaises(qa.CheckFailed):
                qa.source_check(root)

    def test_manifest_and_schema_baseline(self):
        self.assertIn('139 sumber',qa.check_manifest())
        self.assertIn('18 tabel',qa.schema_check())

    def test_changed_compat_sql_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)
            (root/'sql').mkdir()
            for name in ('schema.sql','02_kompatibilitas_dan_operasional.sql'):
                (root/'sql'/name).write_bytes((qa.ROOT/'sql'/name).read_bytes())
            path=root/'sql/02_kompatibilitas_dan_operasional.sql'
            path.write_bytes(path.read_bytes()+b'\n-- changed\n')
            with self.assertRaises(qa.CheckFailed):
                qa.schema_check(root)

    def test_readiness_validation_no_secrets(self):
        text=qa.check_settings(settings())
        self.assertNotIn('TEST-secret',text)
        self.assertNotIn('TEST-api-secret',text)
        for config in (settings(DB_TARGET='supabase'),settings(GEMINI_API_KEY=''),
                       settings(MAX_LOGIN_ATTEMPTS=0),settings(GEMINI_TIMEOUT_SECONDS=301),
                       settings(OTP_MODE='email')):
            with self.assertRaises(qa.CheckFailed) as ctx:
                qa.check_settings(config)
            self.assertNotIn('TEST-',str(ctx.exception))

    def test_git_filename_risks(self):
        secret,generated=qa.tracked_risks(['.env','.env.example','sub/.ENV.local',
            'private.key','app/main.py','bukti/payment.pdf','knowledge/index_verified/chroma.sqlite3',
            'app/__pycache__/x.pyc','.venv/foo','requirements.txt',
            'bukti/.gitkeep','laporan/.gitkeep'])
        self.assertEqual(secret,['.env','sub/.ENV.local','private.key'])
        self.assertEqual(generated, ['bukti/payment.pdf','knowledge/index_verified/chroma.sqlite3',
                                     'app/__pycache__/x.pyc','.venv/foo'])
        # Only placeholders in the output directories are exempt. Cache and
        # index paths remain flagged, even if a placeholder is present.
        self.assertEqual(qa.tracked_risks(['knowledge/index_verified/.gitkeep',
                                          'app/__pycache__/.gitkeep'])[1],
                         ['knowledge/index_verified/.gitkeep','app/__pycache__/.gitkeep'])

    def test_dependency_check_detects_missing_and_wrong_version(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)
            (root/'requirements.txt').write_text('demo>=2,<3\n',encoding='utf-8')
            with patch.object(qa.metadata,'version',return_value='2.5'):
                self.assertIn('1 paket',qa.dependency_check(root))
            with patch.object(qa.metadata,'version',return_value='1.0'):
                with self.assertRaises(qa.CheckFailed):
                    qa.dependency_check(root)
            with patch.object(qa.metadata,'version',side_effect=qa.metadata.PackageNotFoundError('demo')):
                with self.assertRaises(qa.CheckFailed):
                    qa.dependency_check(root)

    def test_child_parse_fails_closed(self):
        good=dict(total=20,failed=0,errors=0,skipped=0,cases=[])
        self.assertEqual(qa.parse_worker(qa.WORKER_TAG+json.dumps(good),20),good)
        for value in ('',qa.WORKER_TAG+json.dumps(dict(good,total=19)),
                      qa.WORKER_TAG+json.dumps(dict(good,failed=-1)),
                      qa.WORKER_TAG+json.dumps(dict(good,errors=21))):
            with self.assertRaises(qa.CheckFailed):
                qa.parse_worker(value,20)

    def test_child_skip_not_reported_as_pass(self):
        summary=dict(total=20,failed=0,errors=0,skipped=1,cases=['test_known','unsafe text'])
        result=Mock(stdout=qa.WORKER_TAG+json.dumps(summary),returncode=1)
        with patch.object(qa.subprocess,'run',return_value=result):
            with self.assertRaises(qa.CheckFailed) as ctx:
                qa.run_group('qa',20)
        self.assertIn('skip 1',str(ctx.exception))
        self.assertNotIn('unsafe text',str(ctx.exception))

    def test_blockpool_never_connects(self):
        with self.assertRaises(RuntimeError):
            qa.BlockPool().connection()


if __name__=='__main__':
    unittest.main()
