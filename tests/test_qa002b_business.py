"""Regression tests of real service entry points with fake I/O.

No database, SMTP, AI, credentials, or actual user data is needed.
Run: python -m unittest discover -s tests -p test_qa002b_business.py -q
"""
from datetime import date
from decimal import Decimal
import importlib.util
from pathlib import Path
import sys
from types import ModuleType
import unittest
from unittest.mock import Mock, patch
from tempfile import TemporaryDirectory

import app
from app import session
from app import services, utils
from app.services import session_access


# service, role, function, args. Public business entry points, not just helpers.
CASES = {
    "admin": {
        "approval": {
            "setujui_akun": (21,), "tolak_akun": (21, "Alasan pengujian"),
            "setujui_enrollment": (51,), "tolak_enrollment": (51, "Alasan pengujian"),
        },
        "admin_enrollment": {
            "daftar_pendaftaran": (), "detail_pendaftaran": (51,),
            "pindahkan_pendaftaran": (51, 11), "batalkan_pendaftaran": (51, "Alasan pengujian"),
        },
        "admin_management": {
            "daftar_akun": (), "ubah_status_akun": (21, "nonaktif"), "buka_kunci_akun": (21,),
            "reset_password_akun": (21,), "daftar_siswa": (), "detail_siswa": (21,),
            "ubah_siswa": (21, {}), "daftar_tutor": (), "detail_tutor": (31,),
            "jadwal_tutor": (31,), "ubah_tutor": (31, {}),
        },
        "program": {
            "buat_program": ({},), "ubah_program": (11, {}), "buat_ruang": ("A", 10),
            "ubah_ruang": (11, {}),
        },
        "schedule": {
            "opsi_program": (), "opsi_tutor": (), "opsi_ruang": (), "daftar_jadwal": (),
            "detail_jadwal": (11,), "buat_jadwal": ({},), "ubah_jadwal": (11, {}),
            "nonaktifkan_jadwal": (11,),
        },
        "billing": {
            "buat_tagihan_bulanan": (), "daftar_tagihan_admin": (),
            "riwayat_pembayaran_admin": (), "bukti_pembayaran_admin": (71,),
            "buat_bukti_pembayaran_pdf": (71,), "kirim_bukti_pembayaran_email": (71,),
        },
        "engagement": {
            "buat_pengumuman": ("Judul", "Isi", ["siswa"]), "daftar_pengumuman_admin": (),
            "detail_pengumuman_admin": (81,), "arsipkan_pengumuman_admin": (81,),
        },
        "report": {
            "daftar_jenis_laporan": (), "ambil_laporan": ("pemasukan",),
            "ekspor_csv": ("pemasukan",), "ekspor_excel": ("pemasukan",),
        },
        "log": {"aktivitas_terbaru": (), "filter_aktivitas": ()},
    },
    "siswa": {
        "enrollment": {"daftar_program": (7, 11), "batalkan": (51,)},
        "billing": {
            "daftar_tagihan_saya": (), "bayar_simulasi": (61,), "riwayat_pembayaran_saya": (),
            "bukti_pembayaran_saya": (71,), "buat_bukti_pembayaran_pdf": (71,),
            "kirim_bukti_pembayaran_email": (71,),
        },
        "student": {
            "kelas_saya": (), "program_akademik": (), "jadwal_saya": (),
            "pertemuan_saya": (11,), "rekap_absensi": (), "riwayat_absensi": (),
            "ringkasan_nilai": (), "detail_nilai": (11,), "catatan_materi": (11,),
            "profil_saya": (), "ubah_profil": ({"jenjang": None, "sekolah": None,
                "no_hp": None, "nama_wali": None},),
            "ganti_password": ("lama", "baru12345"),
        },
        "engagement": {"pengumuman_terbaru_siswa": (3,)},
    },
    "tutor": {
        "academic": {
            "jadwal": (), "program_tutor": (), "daftar_siswa": (11,),
            "detail_siswa": (11, 21), "daftar_pertemuan": (),
            "pertemuan_per_jadwal": (11,), "buka_pertemuan": (11,),
            "siapkan_pertemuan": (11,), "ringkasan_pertemuan": (31,),
            "selesaikan_pertemuan": (31,), "batalkan_pertemuan": (31, "Alasan pengujian"),
            "daftar_absensi": (31,), "simpan_absensi": (31, []), "rekap_absensi": (11,),
            "input_nilai": (11, 21, "tugas", 90), "nilai_kelas": (11,),
            "daftar_nilai": (11,), "ubah_nilai": (41, "tugas", 90),
            "simpan_catatan": (31, "Topik", "Ringkasan"), "daftar_catatan": (),
        },
        "tutor": {
            "profil": (), "ubah_profil": ("Matematika", ""),
            "ganti_password": ("lama", "baru12345", "baru12345"),
        },
        "engagement": {
            "daftar_program_pengumuman_tutor": (), "buat_pengumuman_tutor": (11, "Judul", "Isi"),
            "daftar_pengumuman_tutor": (), "akhiri_pengumuman_tutor": ("batch-test",),
            "daftar_pertemuan_tertunda_tutor": (), "buka_pertemuan_terlewat_tutor": (11, date(2026, 1, 1)),
        },
    },
}
for role in ("siswa", "tutor"):
    CASES[role]["engagement"].update({
        "daftar_notifikasi": (role,), "jumlah_notifikasi_belum_dibaca": (role,),
        "buka_notifikasi": (role, 81), "sinkronisasi_notifikasi": (role,),
        "daftar_notifikasi_filter": (role,), "buka_notifikasi_arsip": (role, 81),
        "arsipkan_notifikasi_pribadi": (role, 81), "tandai_semua_dibaca": (role,),
    })


def account(role="siswa", **overrides):
    return {"id": 7, "role": role, "status": "aktif", "email_verified": True,
            "username": "qa_demo", "must_change_password": False, **overrides}


class BusinessSecurityTests(unittest.TestCase):
    def use_patch(self, patcher):
        patcher.start()
        self.addCleanup(patcher.stop)

    def setUp(self):
        self.addCleanup(session.logout)
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base_dir = Path(tmp.name)
        self.repositories = ModuleType("app.repositories")
        names = (
            "academic_repo", "admin_management_repo", "billing_repo", "engagement_repo",
            "enrollment_repo", "log_repo", "notification_sync_repo", "onboarding_repo",
            "profile_repo", "program_repo", "report_repo", "schedule_repo", "student_repo",
            "tutor_repo", "user_repo",
        )
        self.repos = {name: Mock(name=name) for name in names}
        self.repos["schedule_repo"].HARI_VALID = ("senin", "selasa", "rabu", "kamis", "jumat", "sabtu", "minggu")
        self.repositories.__dict__.update(self.repos)
        self.user_repo = self.repos["user_repo"]
        external = ("auth_service", "email_service", "invoice_email_service",
                    "billing_receipt_service", "activation_confirmation_service")
        self.external = {name: Mock(name=name) for name in external}
        stub_driver = ModuleType("psycopg")
        stub_driver.Error = type("Error", (Exception,), {})
        self.db_error = stub_driver.Error
        config = ModuleType("app.config")
        config.BASE_DIR = self.base_dir
        replacements = {"app.repositories": self.repositories, "psycopg": stub_driver,
                        "app.config": config, "app.utils.security": Mock(),
                        "app.utils.validators": Mock()}
        replacements.update({"app.repositories."+name: obj for name, obj in self.repos.items()})
        replacements.update({"app.services."+name: obj for name, obj in self.external.items()})
        self.use_patch(patch.dict(sys.modules, replacements))
        self.use_patch(patch.object(app, "repositories", self.repositories, create=True))
        for name, obj in self.external.items():
            self.use_patch(patch.object(services, name, obj, create=True))
        self.use_patch(patch.object(utils, "security", replacements["app.utils.security"], create=True))
        self.use_patch(patch.object(utils, "validators", replacements["app.utils.validators"], create=True))
        self.modules = {}
        for module_name in sorted({m for role in CASES.values() for m in role}):
            # Import the actual source with fake repository and external I/O
            # rather than replacing the service under test.
            path = Path(__file__).resolve().parents[1] / "app" / "services" / (module_name+"_service.py")
            spec = importlib.util.spec_from_file_location("_qa002b_"+module_name, path)
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            self.modules[module_name] = module

    def reset_boundaries(self):
        for obj in (*self.repos.values(), *self.external.values()):
            obj.reset_mock()
        self.user_repo.cari_by_id.side_effect = None

    def no_business_io(self):
        for name, obj in self.repos.items():
            if name == "user_repo":
                # Account lookup is authorized; no other user read/write.
                for call in obj.method_calls:
                    self.assertEqual(call[0], "cari_by_id", call)
            else:
                self.assertEqual(obj.mock_calls, [], name)
        for obj in self.external.values():
            self.assertEqual(obj.mock_calls, [])
        self.assertEqual(list(self.base_dir.iterdir()), [])

    def denied(self, method, args):
        try:
            result = method(*args)
        except PermissionError:
            return
        self.assertIsInstance(result, tuple, (method.__name__, result))
        self.assertIs(result[0], False, (method.__name__, result))

    def matrix(self, case):
        for role, modules in CASES.items():
            for module, operations in modules.items():
                for name, args in operations.items():
                    with self.subTest(role=role, module=module, method=name, condition=case):
                        self.reset_boundaries()
                        current = account(role)
                        actual = account(role)
                        if case == "no_session":
                            current = None
                        elif case == "wrong_role":
                            current = account("tutor" if role == "admin" or name in ("buat_bukti_pembayaran_pdf", "kirim_bukti_pembayaran_email") else "admin")
                        elif case == "nonaktif":
                            actual["status"] = "nonaktif"
                        elif case == "deleted":
                            actual = None
                        elif case == "changed_role":
                            actual["role"] = "tutor" if role == "admin" else "admin"
                        elif case == "password_reset":
                            actual["must_change_password"] = True
                        elif case == "wrong_identity":
                            actual["id"] = 99
                        elif case == "pending":
                            current["status"] = "menunggu_konfirmasi"
                            actual["status"] = "menunggu_konfirmasi"
                        session.set_user(current)
                        self.user_repo.cari_by_id.return_value = actual
                        if case == "db_offline":
                            self.user_repo.cari_by_id.side_effect = RuntimeError("simulated private DB details")
                        self.denied(getattr(self.modules[module], name), args)
                        self.no_business_io()
                        if case in ("no_session", "wrong_role", "pending"):
                            self.user_repo.cari_by_id.assert_not_called()
                        else:
                            self.user_repo.cari_by_id.assert_called_once_with(7)
                            self.assertIsNone(session.get_user())
                        if case in ("wrong_role", "pending"):
                            self.assertIs(session.get_user(), current)

    def test_nonactive_all_business_entry_points(self):
        self.matrix("nonaktif")

    def test_deleted_all_business_entry_points(self):
        self.matrix("deleted")

    def test_changed_role_all_business_entry_points(self):
        self.matrix("changed_role")

    def test_password_reset_all_business_entry_points(self):
        self.matrix("password_reset")

    def test_wrong_identity_all_business_entry_points(self):
        self.matrix("wrong_identity")

    def test_db_unavailable_all_business_entry_points(self):
        self.matrix("db_offline")

    def test_no_session_all_business_entry_points(self):
        self.matrix("no_session")

    def test_wrong_role_all_business_entry_points(self):
        # Shared receipt endpoints legitimately accept admin OR siswa, so
        # use tutor when testing them from either role.
        self.matrix("wrong_role")

    def test_pending_all_business_entry_points(self):
        self.matrix("pending")

    def login(self, role="siswa"):
        self.reset_boundaries()
        session.set_user(account(role))
        self.user_repo.cari_by_id.return_value = account(role)

    def test_cancel_active_uses_session_owner(self):
        self.login()
        repo = self.repos["enrollment_repo"]
        repo.batalkan_milik_siswa.return_value = True
        self.assertTrue(self.modules["enrollment"].batalkan(51)[0])
        repo.batalkan_milik_siswa.assert_called_once_with(enrollment_id=51, student_id=7)
        repo.reset_mock()
        repo.batalkan_milik_siswa.return_value = False
        self.assertFalse(self.modules["enrollment"].batalkan(51)[0])
        repo.batalkan_milik_siswa.assert_called_once_with(enrollment_id=51, student_id=7)

    def test_cancel_checks_email_and_valid_id(self):
        self.login()
        self.user_repo.cari_by_id.return_value = account(email_verified=False)
        self.assertFalse(self.modules["enrollment"].batalkan(51)[0])
        self.no_business_io()
        self.reset_boundaries()
        self.assertFalse(self.modules["enrollment"].batalkan(True)[0])
        self.user_repo.cari_by_id.assert_not_called()

    def test_registration_free_and_foreign_id(self):
        self.login()
        repo = self.repos["enrollment_repo"]
        repo.buat_enrollment.return_value = {"berhasil": True, "invoice": None}
        self.assertFalse(self.modules["enrollment"].daftar_program(99, 11)[0])
        self.no_business_io()
        self.assertTrue(self.modules["enrollment"].daftar_program(7, 11)[0])
        repo.buat_enrollment.assert_called_once_with(student_id=7, program_id=11)

    def test_active_payment_and_failed_email_does_not_change_result(self):
        self.login()
        repo = self.repos["billing_repo"]
        repo.proses_simulasi_pembayaran.return_value = {"payment_status": "lunas", "payment_id": 71}
        self.modules["billing"].kirim_bukti_pembayaran_email = Mock(side_effect=RuntimeError)
        result = self.modules["billing"].bayar_simulasi(61)
        repo.proses_simulasi_pembayaran.assert_called_once_with(7, 61)
        self.assertEqual(result["payment_status"], "lunas")
        self.assertFalse(result["email_sent"])

    def test_active_grade_uses_tutor_identity(self):
        self.login("tutor")
        repo = self.repos["academic_repo"]
        repo.tambah_nilai.return_value = 91
        self.assertTrue(self.modules["academic"].input_nilai(11, 21, "tugas", 90)[0])
        args, kw = repo.tambah_nilai.call_args
        self.assertEqual(args, (7, 11, 21))
        self.assertEqual(kw["nilai"], Decimal("90.00"))

    def test_active_admin_can_create_announcement(self):
        self.login("admin")
        repo = self.repos["engagement_repo"]
        repo.buat_pengumuman.return_value = {"id": 81}
        result = self.modules["engagement"].buat_pengumuman("Judul", "Isi", ["siswa"])
        self.assertEqual(result, {"id": 81})
        repo.buat_pengumuman.assert_called_once_with("Judul", "Isi", 7, ["siswa"])

    def test_active_personal_notification_is_scoped(self):
        self.login()
        repo = self.repos["engagement_repo"]
        repo.arsipkan_notifikasi_pribadi.return_value = True
        self.modules["engagement"].arsipkan_notifikasi_pribadi("siswa", 81)
        repo.arsipkan_notifikasi_pribadi.assert_called_once_with(7, "siswa", 81)

    def test_admin_cannot_use_personal_notification_service(self):
        self.login("admin")
        with self.assertRaises(PermissionError):
            self.modules["engagement"].arsipkan_notifikasi_pribadi("admin", 81)
        self.no_business_io()
        self.user_repo.cari_by_id.assert_not_called()

    def test_active_student_receipt_ownership(self):
        self.login()
        repo = self.repos["billing_repo"]
        repo.ambil_bukti_pembayaran.return_value = None
        with self.assertRaises(LookupError):
            self.modules["billing"].buat_bukti_pembayaran_pdf(71)
        repo.ambil_bukti_pembayaran.assert_called_once_with(71, student_id=7)
        self.external["billing_receipt_service"].buat_pdf_bukti.assert_not_called()

    def test_late_lookup_cannot_authorize_new_login(self):
        self.login()
        replacement = account(id=99)
        def lookup(_id):
            session.set_user(replacement)
            return account()
        self.user_repo.cari_by_id.side_effect = lookup
        self.assertFalse(self.modules["enrollment"].batalkan(51)[0])
        self.no_business_io()
        self.assertIs(session.get_user(), replacement)

    def test_unavailable_error_does_not_include_db_details(self):
        self.login()
        self.user_repo.cari_by_id.side_effect = self.db_error("private details")
        with self.assertRaises(PermissionError) as caught:
            session_access.require_active("siswa")
        self.assertNotIn("private", str(caught.exception))
        self.assertIsNone(session.get_user())


if __name__ == "__main__":
    unittest.main()
