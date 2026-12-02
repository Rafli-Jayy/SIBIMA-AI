---
document_id: sibima-flow-qa002c
judul: Alur Sistem SIBIMA-AI (QA002C)
versi: QA002C-2026-11-27
status: DISETUJUI
role_pembaca: [admin]
rag_indexing_allowed: true
---
# Ruang lingkup

Dokumentasi teknis implementasi SIBIMA-AI setelah UI010, QA002A dan QA002B. Bukan SOP resmi atau data operasional aktual. Hanya Admin. Untuk jumlah, tagihan, nilai, jadwal atau status akun aktual, gunakan alat database berizin; dokumen ini tidak membuktikan data tersebut.

# Registrasi, login dan persetujuan akun

Registrasi untuk Siswa/Tutor membuat akun dengan verifikasi email melalui kode OTP. Status akun: belum_verifikasi → menunggu_konfirmasi → aktif setelah admin menyetujui; admin dapat menolak. NIS siswa atau kode tutor diterbitkan pada persetujuan akun, terpisah dari pendaftaran program. Siswa menunggu konfirmasi dapat masuk ke alur terbatas; Tutor menunggu tidak bisa masuk dashboard penuh. Login memeriksa password, verifikasi email, status dan penguncian sementara. Password sementara yang direset admin wajib diganti sebelum dashboard.

Sumber: app/services/auth_service.py, approval_service.py; app/repositories/profile_repo.py; app/ui/menu_auth.py, menu_siswa.py.

# Sesi dan hak akses

Admin mengelola akun, program, ruangan, jadwal, pendaftaran, tagihan, pengumuman dan laporan. Tutor mengelola kelas yang ditugaskan, pertemuan, kehadiran, nilai dan materi. Siswa mengakses data dan pendaftaran miliknya. QA002A memeriksa akun/role sebelum dashboard, navigasi dan operasi workspace. QA002B memeriksa kembali di service bisnis; akun tidak aktif, hilang, ganti role atau wajib ganti password ditolak sebelum akses bisnis. Kegagalan verifikasi koneksi menutup sesi. Onboarding terbatas bukan izin service penuh.

Sumber: app/session.py, app/ui/session_gate.py, app/services/session_access.py.

# Pendaftaran program bimbel

Siswa aktif dan terverifikasi memilih program buka dengan kuota tersedia. Program berbayar membuat pendaftaran menunggu_pembayaran dan invoice awal otomatis; program gratis langsung menunggu keputusan admin. Pendaftaran berjalan pada program sama (menunggu_pembayaran, menunggu, aktif) tidak boleh diduplikasi. Riwayat batal/ditolak tidak serta-merta melarang pendaftaran baru.

Pembayaran lunas mengubah menunggu_pembayaran menjadi menunggu, bukan langsung aktif. Admin menyetujui pendaftaran siap diproses setelah syarat pembayaran terpenuhi. Status aktif baru diberikan melalui keputusan admin. Lunas dan aktif adalah fakta berbeda.

Sumber: app/services/enrollment_service.py, approval_service.py; app/repositories/enrollment_repo.py, billing_repo.py.

# Pembatalan dan refund

Siswa hanya dapat membatalkan pendaftaran miliknya yang menunggu pembayaran atau persetujuan, dan tidak memiliki invoice lunas. Repository membatalkan tagihan belum dibayar yang terkait sesuai transaksi. Admin dapat membatalkan pendaftaran menunggu atau aktif melalui service admin; pembayaran lunas yang terkait direfund penuh melalui pencatatan simulasi dalam satu transaksi. Pembayaran dan refund adalah simulasi, bukan transfer uang nyata. Keberhasilan email/PDF tidak menentukan apakah transaksi database telah berhasil.

Sumber: app/repositories/enrollment_repo.py (batalkan_milik_siswa, batalkan_admin); app/services/admin_enrollment_service.py.

# Tagihan bulanan dan toleransi H+3

Admin membuat invoice bulan berjalan bagi pendaftaran aktif berbayar. Satu periode per pendaftaran, invoice baru tidak diduplikasi. Tagihan yang lewat jatuh tempo dilaporkan sebagai terlambat. Akses akademik pendaftaran aktif dikunci jika invoice berbayar belum lunas melewati tiga hari kalender penuh setelah jatuh tempo (mulai H+4); H+3 masih toleransi. Penguncian akses Lite bukan perubahan status pendaftaran menjadi ditangguhkan. Akses akun untuk pembayaran tetap diperlukan. Akademik mengikuti enrollment terbaru yang aktif atau selesai, dan aturan tunggakan.

Sumber: app/repositories/billing_repo.py, class_access_sql.py, student_repo.py; app/services/billing_service.py.

# Akademik, pertemuan dan kehadiran

Jadwal rutin menghubungkan program, tutor, ruangan, hari dan jam. Tutor mengelola pertemuan sesuai penugasannya; catatan presensi memakai status H (hadir), I (izin), S (sakit), A (alpa). Pertemuan yang belum dilaporkan tidak boleh disamakan dengan alpa. Tutor dapat menangani pertemuan tertunda. Nilai jenis tugas, kuis, UTS atau UAS, dalam rentang 0 sampai 100; bobot program menentukan nilai akhir. Hanya data kelas yang diizinkan boleh ditampilkan; siswa melihat riwayat akademik dan materi sesuai akses kelas.

Sumber: app/services/academic_service.py, student_service.py; app/repositories/academic_repo.py, student_repo.py; sql/schema.sql.

# Pengumuman dan notifikasi

Admin membuat pengumuman bagi Siswa dan/atau Tutor; arsip admin adalah arsip pengumuman global. Tutor membuat pengumuman khusus kelas yang ditugaskan, dengan masa berlaku. Sistem juga membentuk notifikasi pribadi terkait peristiwa. Membaca atau mengarsipkan notifikasi pribadi hanya memengaruhi pengguna penerima itu, bukan pengumuman global. Notifikasi yang tidak dilaporkan pada pertemuan tidak menandai siswa alpa secara otomatis.

Sumber: app/services/engagement_service.py; app/repositories/engagement_repo.py, notification_sync_repo.py.

# Navigasi terkini

Dashboard Admin mengelompokkan Prioritas (Pusat Konfirmasi, Pendaftaran, Pembayaran), Data Pengguna (Manajemen Akun, Data Siswa, Data Tutor), Akademik (Program dan Ruang, Jadwal), Laporan & Komunikasi (Laporan, Komunikasi, Log Aktivitas, SIBIMA-AI). Siswa mempunyai Katalog Program, Kelas Saya, Jadwal Saya, Absensi, Nilai & Rapor, Tagihan & Pembayaran, Catatan Materi, Notifikasi, SIBIMA-AI dan Profil Saya. Tutor mempunyai Jadwal & Detail Kelas, Kelas dan Siswa, Absensi, Nilai, Catatan Materi, Notifikasi, Pengumuman Kelas, Pertemuan Tertunda, SIBIMA-AI dan Profil Saya. Dashboard memakai data aktual dan workspace terbatas ukuran layar.

Sumber: app/ui/admin_navigation.py, student_workspace.py, tutor_workspace.py.

# Asisten dan batas pengetahuan

SIBIMA-AI memakai Gemini streaming dan function calling untuk menjawab pertanyaan; repository AI meminta transaksi PostgreSQL READ ONLY. Role dan identitas berasal dari sesi, bukan dari parameter model. Siswa tidak ditawari tool metadata database umum. Dokumen RAG teknis hanya Admin dan menjelaskan snapshot kode, bukan fakta live, bukan SOP resmi. Dokumen yang belum disetujui, berubah, atau tidak termasuk manifest baru tidak boleh menjadi sumber. Tidak ada perubahan data oleh AI.
