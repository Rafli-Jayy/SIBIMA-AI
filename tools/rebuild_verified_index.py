"""Plan or build the approved QA002C index; never delete the legacy index."""
from __future__ import annotations

import argparse
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from tools.verify_sibima_knowledge import DOCUMENTS, verify
from app.services.rag.document_loader import load_document
from app.services.rag.chunker import chunk_document


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--build', action='store_true',
                        help='Kirim tiga dokumen teknis ke Gemini Embedding dan buat indeks lokal.')
    args = parser.parse_args()
    ok, errors = verify()
    if not ok:
        print('BLOKIR: knowledge tidak cocok. Jalankan tools/verify_sibima_knowledge.py.')
        return 2
    source = ROOT / 'knowledge/verified'
    paths = [source / name for name in DOCUMENTS]
    total = sum(len(chunk_document(load_document(p, role='admin'))) for p in paths)
    print(f'Dokumen Admin: {len(paths)}; chunk: {total}.')
    if not args.build:
        print('Dry run: tanpa API/DB atau perubahan indeks. Gunakan --build untuk membuat indeks.')
        return 0

    try:
        import os
        from app.config import GEMINI_API_KEY
        from app.services.rag.rag_chat_tool import _configured_path
        from app.services.rag.embedding_client import GeminiEmbedder
        from app.services.rag.vector_store import KnowledgeVectorStore
        configured_source = _configured_path(os.getenv('SIBIMA_RAG_SOURCE_ROOT'), 'knowledge/verified')
        if configured_source != source.resolve():
            print('BLOKIR: SIBIMA_RAG_SOURCE_ROOT harus menunjuk knowledge/verified.')
            return 2
        index = _configured_path(os.getenv('SIBIMA_RAG_INDEX_DIR'), 'knowledge/index_verified')
        store = KnowledgeVectorStore(source_root=source, index_dir=index,
                                     embedder=GeminiEmbedder(api_key=GEMINI_API_KEY))
        indexed = sum(store.index_document(path) for path in paths)
        print(f'OK: {indexed} chunk QA002C terindeks. Indeks lama tidak dihapus.')
        return 0
    except Exception as exc:
        print(f'Indexing belum selesai ({type(exc).__name__}). Periksa dependensi, key dan kuota.')
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
