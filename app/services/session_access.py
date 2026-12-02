"""Otorisasi service bisnis, memakai pemeriksaan DB yang sama dengan QA002A.

Pemeriksaan UI tidak menggantikan batas otorisasi ini. Setiap panggilan service
memvalidasi identitas, role dan status akun sebelum mengakses data bisnis.
"""
from app import session

_UNSET = object()
_ROLES = ("admin", "siswa", "tutor")


def require_active(role: str, *, expected_user=_UNSET, expected_id=None) -> dict:
    """Kembalikan akun aktif terbaru; gagal tanpa menyentuh data bisnis."""
    current = session.get_user()
    # Salah memilih fitur bukan alasan untuk mencabut sesi sah role lain.
    if role not in _ROLES or not isinstance(current, dict) or current.get("role") != role:
        raise PermissionError("Akses ditolak. Login dengan peran yang sesuai.")
    if expected_user is not _UNSET and current is not expected_user:
        raise PermissionError("Sesi telah berubah. Silakan login kembali.")
    # Siswa pending tetap bisa berada di onboarding terbatas, bukan service bisnis.
    if current.get("status") == "menunggu_konfirmasi":
        raise PermissionError("Akun belum aktif. Tunggu persetujuan admin.")
    try:
        return session.verify(role, expected_user=current, expected_id=expected_id)
    except session.SessionUnavailable:
        # Pertahankan kontrak PermissionError untuk service/UI lama.
        raise PermissionError("Status akun tidak dapat diverifikasi. Silakan login kembali.") from None
    except session.SessionRevoked:
        raise PermissionError("Sesi berakhir. Silakan login kembali.") from None


def active_or_none(role: str):
    """Adapter untuk service lama yang mengembalikan tuple (berhasil, pesan)."""
    try:
        return require_active(role)
    except PermissionError:
        return None
