"""QA002C offline integrity, ACL, stale index, and live-session boundary tests."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re
import shutil
import tempfile
import unittest
from unittest.mock import Mock, patch
from types import SimpleNamespace

from app import session
from app.services.rag import document_loader as loader, vector_store as vs
from app.services.rag.rag_chat_tool import RAGKnowledgeTool
from app.services.rag.chunker import chunk_document
from app.services.rag.relevance import is_relevant
from app.services.ai_tool_controller import AIToolController, TOOL_NAME
from tools import verify_sibima_knowledge as audit


class MemoryCollection:
    def __init__(self, metadata):
        self.metadata = metadata
        self.rows = {}

    def get(self, where, include):
        ids = [key for key, row in self.rows.items()
               if row[1].get('document_id') == where['document_id']]
        return {'ids': ids, 'metadatas': [self.rows[key][1] for key in ids]}

    def upsert(self, ids, documents, embeddings, metadatas):
        for key, text, meta in zip(ids, documents, metadatas):
            self.rows[key] = (text, meta)

    def delete(self, ids):
        for key in ids:
            self.rows.pop(key, None)

    def count(self):
        return len(self.rows)

    def query(self, **kwargs):
        # Return even unauthorized rows to test the store's independent re-check.
        rows = list(self.rows.items())
        return {'ids': [[k for k, _ in rows]],
                'documents': [[v[0] for _, v in rows]],
                'metadatas': [[v[1] for _, v in rows]],
                'distances': [[0.1 for _ in rows]]}


class MemoryClient:
    def __init__(self):
        self.collections = {}

    def get_or_create_collection(self, name, metadata, **kwargs):
        return self.collections.setdefault(name, MemoryCollection(metadata))

    def get_collection(self, name, **kwargs):
        return self.collections[name]


def account(role='admin', **kwargs):
    return {'id': 7, 'role': role, 'status': 'aktif', **kwargs}


class IntegrityTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.source = self.root / 'knowledge/verified'
        self.source.mkdir(parents=True)
        self.manifest = self.source / 'source_manifest.json'
        original = json.loads(audit.MANIFEST.read_text(encoding='utf-8'))
        for name in original['source_sha256']:
            target = self.root / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(audit.ROOT / name, target)
        for name in (*audit.DOCUMENTS, 'source_manifest.json'):
            shutil.copyfile(audit.MANIFEST.parent / name, self.source / name)
        patcher = patch.object(vs, 'VERIFIED_ROOT', self.source)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.client = MemoryClient()
        self.embedder = SimpleNamespace(identity='offline', dimension=2,
                                        embed_documents=Mock(side_effect=lambda texts: [[1., 0.] for _ in texts]),
                                        embed_query=Mock(return_value=[1., 0.]))
        self.store = vs.KnowledgeVectorStore(source_root=self.source, index_dir=self.root/'knowledge/index',
                                             embedder=self.embedder, client=self.client)

    def add_old(self, root=None):
        root = root or self.source
        root.mkdir(parents=True, exist_ok=True)
        path = root/'old.md'
        path.write_text('''---
document_id: sibima-flow-old
judul: Alur lama SIBIMA
versi: lama
status: DISETUJUI
role_pembaca: [admin]
rag_indexing_allowed: true
---
# Alur pendaftaran
Pendaftaran menjadi aktif tanpa pemeriksaan.
''', encoding='utf-8')
        return path

    def test_verified_documents_and_source_count(self):
        ok, errs = audit.verify(self.root)
        self.assertTrue(ok, errs)
        manifest = json.loads(self.manifest.read_text())
        self.assertEqual(len(manifest['source_sha256']), 139)
        for name in audit.DOCUMENTS:
            doc = loader.load_document(self.source/name, role='admin')
            self.assertEqual(doc.allowed_roles, frozenset({'admin'}))
            self.assertLessEqual(max(len(c.text) for c in chunk_document(doc)), 1000)
            for role in ('siswa', 'tutor'):
                with self.assertRaises(loader.DocumentAccessError):
                    loader.load_document(self.source/name, role=role)

    def test_windows_line_endings_and_final_newline(self):
        paths = (self.root/'app/session.py', self.source/audit.DOCUMENTS[0])
        # Normalize the fixture first: a Windows checkout can already be CRLF.
        originals = {
            path: path.read_bytes().replace(b'\r\n', b'\n').rstrip(b'\n')
            for path in paths
        }
        for ending in (b'\n', b'\r\n'):
            for trailing in (0, 1, 2):
                with self.subTest(ending=ending, trailing=trailing):
                    for path, data in originals.items():
                        path.write_bytes((data + b'\n' * trailing).replace(b'\n', ending))
                    ok, errors = audit.verify(self.root)
                    self.assertTrue(ok, errors)

    def test_double_cr_is_not_a_valid_line_ending(self):
        path = self.root/'app/session.py'
        data = path.read_bytes().replace(b'\r\n', b'\n')
        path.write_bytes(data.replace(b'\n', b'\r\r\n', 1))
        ok, errors = audit.verify(self.root)
        self.assertFalse(ok)
        self.assertIn('app/session.py', errors)

    def test_source_change_blocks_index_and_cached_search(self):
        self.store.index_document(self.source/audit.DOCUMENTS[0])
        p = self.root/'app/session.py'
        p.write_bytes(p.read_bytes()+b'\n# unreviewed source\n')
        self.embedder.embed_documents.reset_mock()
        with self.assertRaises(vs.IndexAccessError):
            self.store.index_document(self.source/audit.DOCUMENTS[1])
        with self.assertRaises(vs.IndexAccessError):
            self.store.search('alur pendaftaran', role='admin')
        self.embedder.embed_query.assert_not_called()
        self.embedder.embed_documents.assert_not_called()

    def test_missing_source_and_manifest_path_override(self):
        (self.root/'app/session.py').unlink()
        ok, errors = audit.verify(self.root)
        self.assertFalse(ok)
        self.assertIn('app/session.py', errors)

    def test_doc_content_modified(self):
        p = self.source/audit.DOCUMENTS[0]
        p.write_bytes(p.read_bytes()+b'\nUnofficial rule\n')
        self.assertFalse(audit.verify(self.root)[0])

    def test_acl_tamper_even_with_rehashed_document(self):
        p = self.source/audit.DOCUMENTS[0]
        p.write_text(p.read_text().replace('[admin]', '[admin, siswa]'))
        data = json.loads(self.manifest.read_text())
        data['document_sha256'][p.name] = audit.fingerprint(p)
        self.manifest.write_text(json.dumps(data))
        self.assertFalse(audit.verify(self.root)[0])

    def test_draft_not_indexable_even_with_updated_hash(self):
        p = self.source/audit.DOCUMENTS[0]
        p.write_text(p.read_text().replace('status: DISETUJUI','status: DRAF_BELUM_DISETUJUI')
                     .replace('rag_indexing_allowed: true', 'rag_indexing_allowed: false'))
        data = json.loads(self.manifest.read_text())
        data['document_sha256'][p.name] = audit.fingerprint(p)
        self.manifest.write_text(json.dumps(data))
        self.assertFalse(audit.verify(self.root)[0])

    def test_manifest_missing_entry_not_valid(self):
        data = json.loads(self.manifest.read_text())
        data['source_sha256'].pop('app/session.py')
        self.manifest.write_text(json.dumps(data))
        self.assertFalse(audit.verify(self.root)[0])

    def test_old_document_preserved_but_not_indexable(self):
        old = self.add_old()
        self.assertTrue(audit.verify(self.root)[0])
        with self.assertRaises(vs.IndexAccessError):
            self.store.index_document(old)
        self.embedder.embed_documents.assert_not_called()
        self.assertTrue(old.is_file())

    def test_legacy_collection_not_used(self):
        self.client.get_or_create_collection(vs.COLLECTION_NAME,
            metadata={'schema': vs.SCHEMA, 'embedder_id': 'offline', 'dim': 2})
        self.store.index_document(self.source/audit.DOCUMENTS[0])
        self.assertIn(vs.VERIFIED_COLLECTION_NAME, self.client.collections)
        self.assertEqual(self.client.collections[vs.COLLECTION_NAME].count(), 0)

    def test_non_admin_does_not_embed_or_query(self):
        self.store.index_document(self.source/audit.DOCUMENTS[0])
        for role in ('siswa', 'tutor'):
            self.assertEqual(self.store.search('alur pendaftaran', role=role), [])
        self.embedder.embed_query.assert_not_called()

    def test_positive_admin_retrieval_and_modified_chunk(self):
        self.store.index_document(self.source/audit.DOCUMENTS[0])
        hits = self.store.search('alur pendaftaran SIBIMA', role='admin')
        self.assertTrue(hits)
        self.assertTrue(all(h.document_id == 'sibima-flow-qa002c' for h in hits))
        col = self.client.collections[vs.VERIFIED_COLLECTION_NAME]
        for key, (_, metadata) in list(col.rows.items()):
            col.rows[key] = ('Pendaftaran otomatis aktif tanpa pembayaran.', metadata)
        self.assertEqual(self.store.search('alur pendaftaran SIBIMA', role='admin'), [])

    def test_injected_old_rows_rejected_even_if_content_matches_old_doc(self):
        path = self.add_old()
        self.store.index_document(self.source/audit.DOCUMENTS[0])
        col = self.client.collections[vs.VERIFIED_COLLECTION_NAME]
        col.rows.clear()
        doc = loader.load_document(path)
        chunk = chunk_document(doc)[0]
        col.rows[chunk.chunk_id] = (chunk.text, {
            'document_id': doc.document_id, 'document_version': doc.version,
            'relative_source': path.name, 'content_sha256': hashlib.sha256(doc.text.encode()).hexdigest(),
            'allow_admin': True, 'allow_siswa': False, 'allow_tutor': False,
        })
        self.assertEqual(self.store.search('alur pendaftaran SIBIMA', role='admin'), [])

    def test_technical_doc_cannot_bypass_manifest_in_other_directory(self):
        other = self.root/'knowledge/demo'
        path = self.add_old(other)
        store = vs.KnowledgeVectorStore(source_root=other, index_dir=self.root/'index-demo',
                                        embedder=self.embedder, client=self.client)
        with self.assertRaises(vs.IndexAccessError):
            store.index_document(path)

    def test_no_sop_or_live_metrics_claim(self):
        self.assertFalse(is_relevant('SOP resmi SIBIMA', 'sibima-flow-qa002c', 'Alur SIBIMA'))
        self.assertFalse(is_relevant('berapa jumlah siswa aktif', 'sibima-flow-qa002c', 'Alur SIBIMA'))
        self.assertTrue(is_relevant('alur pendaftaran SIBIMA', 'sibima-flow-qa002c', 'Alur SIBIMA'))

    def test_schema_document_matches_all_18_tables_and_enums(self):
        ddl = (self.root/'sql/schema.sql').read_text()
        doc = loader.load_document(self.source/audit.DOCUMENTS[2]).text
        tables = re.findall(r'^CREATE TABLE (\w+) \(', ddl, re.M)
        self.assertEqual(len(tables), 18)
        for name in tables:
            self.assertRegex(doc, rf'\b{name}\b')
        for name, values in re.findall(r'CREATE TYPE (\w+) AS ENUM \((.*?)\);', ddl, re.S):
            self.assertIn(name, doc)
            for value in re.findall(r"'([^']+)'", values):
                self.assertIn(value, doc)


class RAGSessionTests(unittest.TestCase):
    def setUp(self):
        self.addCleanup(session.logout)
        self.current = account()
        session.set_user(self.current)
        self.rag = Mock()
        self.controller = AIToolController('admin', repo=Mock(), rag_tool=self.rag)

    def test_account_check_before_and_after_retrieval(self):
        with patch.object(session, 'verify', return_value=self.current) as verify:
            self.controller.execute(TOOL_NAME, {'query':'alur pendaftaran'})
        self.assertEqual(verify.call_count, 2)
        verify.assert_called_with('admin', expected_user=self.current, expected_id=7)
        self.rag.search.assert_called_once_with('alur pendaftaran', role='admin')

    def test_revocation_before_search(self):
        with patch.object(session, 'verify', side_effect=session.SessionRevoked):
            with self.assertRaises(PermissionError):
                self.controller.execute(TOOL_NAME, {'query':'alur pendaftaran'})
        self.rag.search.assert_not_called()

    def test_revocation_during_search_discards_result(self):
        with patch.object(session, 'verify', side_effect=[self.current, session.SessionRevoked()]):
            with self.assertRaises(PermissionError):
                self.controller.execute(TOOL_NAME, {'query':'alur pendaftaran'})
        self.rag.search.assert_called_once()

    def test_default_technical_tool_short_circuits_non_admin(self):
        store = Mock()
        tool = RAGKnowledgeTool(store=store)
        for role in ('siswa', 'tutor'):
            self.assertEqual(tool.search('alur pendaftaran', role=role)['status'], 'no_matches')
        store.search.assert_not_called()


if __name__ == '__main__':
    unittest.main()
