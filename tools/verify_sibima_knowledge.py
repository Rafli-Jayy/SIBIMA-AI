"""QA002C: verify reviewed technical knowledge against the installed source.

Read only. Never regenerate approval or fingerprints from unreviewed files.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
MANIFEST = ROOT / 'knowledge/verified/source_manifest.json'
FORMAT = 'sibima-qa002c-v2'
HASH_MODE = 'sha256-lf-final-newline'
DOCUMENTS = (
    'QA002C_01_ALUR_SISTEM.md',
    'QA002C_02_ALUR_KODE.md',
    'QA002C_03_DATABASE.md',
)
DOCUMENT_IDS = ('sibima-flow-qa002c', 'sibima-code-qa002c', 'sibima-schema-qa002c')
REQUIRED_SOURCES = frozenset({
    'app/session.py', 'app/realtime.py', 'app/ui/session_gate.py',
    'app/ui/admin_navigation.py', 'app/ui/student_workspace.py',
    'app/ui/tutor_workspace.py', 'app/services/session_access.py',
    'app/services/enrollment_service.py', 'app/services/ai_tool_controller.py',
    'app/services/rag/document_loader.py', 'app/services/rag/vector_store.py',
    'app/services/rag/rag_chat_tool.py', 'sql/schema.sql',
    'tools/verify_sibima_knowledge.py',
})


def fingerprint(path: Path) -> str:
    """Only transport-level CRLF/LF and terminal blank-line differences are ignored."""
    data = path.read_bytes().replace(b'\r\n', b'\n').rstrip(b'\n') + b'\n'
    return hashlib.sha256(data).hexdigest()


def _digest_valid(value):
    return isinstance(value, str) and re.fullmatch(r'[a-f0-9]{64}', value) is not None


def _safe_path(root: Path, name: str) -> Path:
    if (not isinstance(name, str) or not name or '\\' in name or ':' in name
            or PurePosixPath(name).is_absolute() or '..' in PurePosixPath(name).parts
            or PurePosixPath(name).as_posix() != name):
        raise ValueError('Path tidak valid.')
    path = root / name
    if path.resolve() != path.absolute() or not path.is_file():
        raise ValueError('File hilang atau symbolic link ditolak.')
    return path


def verify(project_root: Path = ROOT, manifest_path: Path | None = None) -> tuple[bool, list[str]]:
    root = Path(project_root).resolve()
    manifest_path = Path(manifest_path) if manifest_path else root / 'knowledge/verified/source_manifest.json'
    try:
        if manifest_path.is_symlink() or not manifest_path.is_file():
            raise ValueError
        data = json.loads(manifest_path.read_text(encoding='utf-8-sig'))
        expected = data['source_sha256']
        docs = data['document_sha256']
        if (data.get('format') != FORMAT or data.get('hash_mode') != HASH_MODE
                or not isinstance(expected, dict)
                or len(expected) != 139
                or not REQUIRED_SOURCES.issubset(expected)
                or data.get('documents') != list(DOCUMENTS)
                or not isinstance(docs, dict) or set(docs) != set(DOCUMENTS)):
            raise ValueError
        if data.get('database_ddl_sha256') != expected.get('sql/schema.sql'):
            raise ValueError
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return False, ['Manifest QA002C hilang atau tidak valid.']

    mismatches = []
    for name, digest in expected.items():
        try:
            if not (isinstance(name, str) and
                    (name.startswith('app/') and name.endswith('.py')
                     or name in {'sql/schema.sql', 'tools/verify_sibima_knowledge.py',
                                 'tools/rebuild_verified_index.py'})):
                raise ValueError
            if not _digest_valid(digest) or fingerprint(_safe_path(root, name)) != digest:
                raise ValueError
        except (OSError, ValueError, TypeError):
            mismatches.append(name if isinstance(name, str) else 'Entri source tidak valid.')

    from app.services.rag.document_loader import load_document
    for name, doc_id in zip(DOCUMENTS, DOCUMENT_IDS):
        try:
            path = _safe_path(root, 'knowledge/verified/' + name)
            if not _digest_valid(docs[name]) or fingerprint(path) != docs[name]:
                raise ValueError
            doc = load_document(path, role='admin')
            if (doc.document_id != doc_id or doc.version != 'QA002C-2026-11-27'
                    or doc.allowed_roles != frozenset({'admin'})
                    or doc.status != 'DISETUJUI' or not doc.indexing_allowed):
                raise ValueError
        except Exception:
            mismatches.append('Dokumen knowledge tidak sah: ' + name)
    return not mismatches, mismatches


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--quiet', action='store_true')
    args = parser.parse_args()
    ok, errors = verify()
    if ok:
        if not args.quiet:
            print('OK: source dan 3 dokumen QA002C cocok; knowledge teknis khusus Admin.')
        return 0
    print(f'BLOKIR INDEXING/RETRIEVAL: {len(errors)} sumber atau dokumen tidak cocok.')
    for error in errors:
        print(' -', error)
    print('Review perbedaan source; jangan memperbarui hash tanpa rekonsiliasi.')
    return 2


if __name__ == '__main__':
    raise SystemExit(main())
