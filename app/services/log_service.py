"""Otorisasi admin untuk membaca log aktivitas."""

from app import session
from app.services.session_access import require_active
from app.repositories import log_repo, user_repo


def _admin_aktif() -> dict:
    return require_active('admin')


def aktivitas_terbaru(limit: int = 100) -> list[dict]:
    _admin_aktif()
    return log_repo.daftar_terbaru(limit=limit)


def filter_aktivitas(pengguna: str | None = None, aksi: str | None = None,
                     limit: int = 200) -> list[dict]:
    _admin_aktif()
    if pengguna is not None and not isinstance(pengguna, str):
        raise ValueError("Filter pengguna harus berupa teks.")
    if aksi is not None and not isinstance(aksi, str):
        raise ValueError("Filter aksi harus berupa teks.")
    pengguna = pengguna.strip() if pengguna else None
    aksi = aksi.strip() if aksi else None
    return log_repo.daftar_terbaru(limit=limit, pengguna=pengguna or None, aksi=aksi or None)
