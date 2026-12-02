---
document_id: sibima-schema-qa002c
judul: Struktur Database 18 Tabel SIBIMA-AI (QA002C)
versi: QA002C-2026-11-27
status: DISETUJUI
role_pembaca: [admin]
rag_indexing_allowed: true
---
# Database dan batas dokumentasi

Berdasarkan sql/schema.sql SIBIMA-AI, database sibima_db memiliki 18 tabel fisik dengan nama Indonesia. Kode Python lama memakai view kompatibilitas berbahasa Inggris (misalnya users, enrollments, invoices); view tidak menambah jumlah tabel fisik. Dokumentasi ini menjelaskan DDL proyek, bukan hasil inspeksi database yang berjalan atau hak akses PostgreSQL aktual. Hanya untuk Admin. Tidak mencantumkan isi akun, kredensial atau data pribadi.

# Pengguna, siswa, tutor dan kode OTP

pengguna: PK id_pengguna; role admin/tutor/siswa; status, verifikasi email, penguncian login dan flag wajib ganti password. id_pengguna_penyetuju adalah FK opsional ke pengguna sendiri. Tidak ada tabel Admin tersendiri. siswa dan tutor memakai id_pengguna sebagai PK serta FK (dengan role) ke pengguna; NIS dan kode tutor unik, nomor HP ada pada tabel profil, bukan pengguna. kode_otp: PK id_otp, FK id_pengguna; tujuan register/reset_password/login dan penghitung percobaan. log_aktivitas: PK id_log, FK id_pengguna, aksi/detail/timestamp.

# Program, ruangan, jadwal dan pertemuan

program_bimbel: PK id_program, nama, harga bulanan, kuota, status buka/tutup dan bobot nilai. ruangan: PK id_ruangan dan kapasitas. jadwal_kelas: PK id_jadwal, FK id_program → program_bimbel, id_tutor → tutor, id_ruangan → ruangan; hari, jam mulai/selesai; exclusion constraint mencegah bentrok tutor atau ruangan untuk jadwal aktif. pertemuan_kelas: PK id_pertemuan, FK id_jadwal, nomor pertemuan dan tanggal; nomor/tanggal unik per jadwal.

# Pendaftaran, kehadiran dan nilai

pendaftaran: PK id_pendaftaran; FK id_siswa, id_program, id_pengguna_pemroses (opsional). Menyelesaikan relasi banyak-ke-banyak siswa dan program; indeks unik kondisional membatasi pendaftaran berjalan pada program sama. kehadiran: PK gabungan (id_pertemuan, id_siswa); FK ke pertemuan dan siswa, id_pendaftaran opsional untuk keterkaitan riwayat. nilai: PK id_nilai; FK id_pendaftaran dan id_tutor_penginput (opsional); jenis, judul, nilai NUMERIC(5,2) dengan CHECK 0–100 dan tanggal.

# Tagihan, pembayaran dan refund

tagihan: PK id_tagihan; FK id_pendaftaran; nomor invoice unik, periode, jumlah, jatuh_tempo dan status. Kombinasi pendaftaran/periode unik, periode tanggal pertama bulan. pembayaran: PK id_pembayaran; FK id_tagihan serta pemroses opsional; jumlah lebih dari nol, status transaksi. pengembalian_pembayaran: PK id_pengembalian, FK id_pembayaran, jumlah lebih dari nol dan status berhasil/gagal. Riwayat invoice, pembayaran dan refund adalah entitas terpisah, bukan kolom status tunggal pada pendaftaran.

# Pengumuman dan target

pengumuman: PK id_pengumuman; FK pembuat wajib, penerima pribadi opsional, program opsional, aktor opsional. Pengumuman massal dapat memiliki penerima pribadi NULL dan menggunakan target_pengumuman. target_pengumuman memakai PK gabungan (id_pengumuman, target_role); target_role NOT NULL dan hanya siswa/tutor. pembacaan_pengumuman memakai PK gabungan (id_pengumuman, id_pengguna); menyimpan read_at dan archived_at untuk masing-masing pengguna. archived_at pada pengumuman global berbeda dengan arsip pribadi.

event_key membantu identifikasi peristiwa notifikasi dan deduplikasi; batch_key mengelompokkan notifikasi dalam satu publikasi kelas. related_type dan related_id adalah konteks jenis dan ID objek terkait, bukan FK generik yang otomatis dijamin oleh PostgreSQL. sumber, kategori, expires_at membedakan tipe dan masa berlaku. id_pengguna_pembuat, id_pengguna_penerima, id_pengguna_aktor adalah hubungan berlainan ke entitas pengguna.

# ENUM (akun, kalender, program)

user_role: admin, tutor, siswa.
user_status: belum_verifikasi, menunggu_konfirmasi, aktif, ditolak, nonaktif.
otp_purpose: register, reset_password, login.
program_status: buka, tutup.
nama_hari: senin, selasa, rabu, kamis, jumat, sabtu, minggu.

# ENUM (pendaftaran, akademik, keuangan)

enrollment_status: menunggu, aktif, ditolak, batal, selesai, menunggu_pembayaran.
session_status: terlaksana, batal, perlu_laporan, selesai.
attendance_status: H, I, S, A.
grade_type: tugas, kuis, uts, uas.
invoice_status: belum_dibayar, lunas, batal.
payment_status: menunggu_pembayaran, menunggu_konfirmasi, lunas, ditolak, gagal, direfund.

# Aturan dan batas akses

DDL menerapkan PK, FK, CHECK, UNIQUE dan constraint jadwal. Otorisasi bisnis memakai sesi/role dan repository termasuk pemeriksaan kepemilikan; tidak semua aturan bisnis berasal dari constraint SQL. H+4 adalah akses kelas terkunci dari logika repository, bukan enum tambahan. AI memakai read-only dan scope user; tidak boleh memaparkan schema internal kepada Siswa. Data aktual harus dibaca lewat alat sesuai izin, bukan disimpulkan dari dokumen ini.
