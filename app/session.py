"""Sesi login in-process; database tetap sumber status dan role yang sah."""
from threading import RLock

_user = None
_lock = RLock()
_UNSET = object()


class SessionError(Exception):
    """A protected screen must stop; do not continue serving cached data."""


class SessionRevoked(SessionError, PermissionError):
    """The authenticated identity is missing, replaced, or no longer allowed."""


class SessionUnavailable(SessionError):
    """The account cannot be verified (not a claim that it was disabled)."""


def set_user(user):
    """user: dict baris tabel users (minimal id, username, nama_lengkap, role)."""
    global _user
    with _lock:
        _user = user


def get_user():
    with _lock:
        return _user


def logout():
    set_user(None)


def sudah_login():
    return get_user() is not None


def punya_role(*role):
    """Contoh: punya_role('admin') atau punya_role('tutor', 'admin')."""
    user = get_user()
    return user is not None and user["role"] in role


def _clear_if_current(user):
    # A late response from a previous login must never clear a newer login.
    global _user
    with _lock:
        if _user is user:
            _user = None


def _revoke(user):
    _clear_if_current(user)
    raise SessionRevoked("Sesi tidak lagi berlaku.")


def verify(role=None, *, expected_user=_UNSET, expected_id=None, allow_pending_student=False):
    """Read latest account status before protected work; never trust cached role/status.

    Pending verified students may access only their onboarding screen. The
    caller must explicitly opt in; an active session cannot downgrade to it.
    A connection problem blocks access but is distinguished from revocation.
    """
    user = get_user()
    if expected_user is not _UNSET and user is not expected_user:
        raise SessionRevoked("Sesi telah berubah.")
    if not isinstance(user, dict) or type(user.get("id")) is not int or user["id"] <= 0:
        _revoke(user)
    expected_role = role if role is not None else user.get("role")
    if expected_role not in ("admin", "siswa", "tutor") or user.get("role") != expected_role:
        _revoke(user)
    if expected_id is not None and user["id"] != expected_id:
        raise SessionRevoked("Identitas sesi telah berubah.")
    pending_at_login = (allow_pending_student and expected_role == "siswa"
                        and user.get("status") == "menunggu_konfirmasi")
    if user.get("status") != "aktif" and not pending_at_login:
        _revoke(user)
    # No DB import for auth-only and dependency-injected tests.
    try:
        from app.repositories import user_repo
        actual = user_repo.cari_by_id(user["id"])
    except Exception:
        # No SQL, connection string, or server details in UI errors.
        if get_user() is not user:
            raise SessionRevoked("Sesi telah berubah.") from None
        _clear_if_current(user)
        raise SessionUnavailable("Status sesi tidak dapat diverifikasi.") from None
    if get_user() is not user:
        raise SessionRevoked("Sesi telah berubah.")
    if (not isinstance(actual, dict) or actual.get("id") != user["id"]
            or actual.get("role") != expected_role or actual.get("must_change_password")):
        _revoke(user)
    if actual.get("status") == "aktif":
        return actual
    if (pending_at_login and actual.get("status") == "menunggu_konfirmasi"
            and actual.get("email_verified")):
        return actual
    _revoke(user)
