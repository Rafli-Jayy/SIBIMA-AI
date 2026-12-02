---
document_id: sibima-code-qa002c
judul: Alur Kode dan Modul SIBIMA-AI (QA002C)
versi: QA002C-2026-11-27
status: DISETUJUI
role_pembaca: [admin]
rag_indexing_allowed: true
---
# Arsitektur Python CLI

app/main.py memulai menu autentikasi dan menutup pool saat keluar. app/ui memegang navigasi, tampilan, filter dan form; app/services memvalidasi aturan dan akses; app/repositories memegang SQL parameterisasi dan transaksi. app/utils memegang validasi/format. app/config.py memilih konfigurasi sibima_db, app/db.py melakukan pemeriksaan database dan menyediakan pool koneksi. UI menggunakan Prompt Toolkit pada workspace hasil remake; mode chat tetap desain streaming sebelumnya. Ini dokumentasi teknis kode, bukan akses database langsung atau bukti SOP resmi.

# AuthController dan workspace role

app/ui/menu_auth.py memakai AuthController dan AuthWorkspace dari auth_workspace.py. Registrasi/login/lupa password disajikan sebagai form dan pesan ringkas. Setelah login yang berhasil, controller memilih menu Admin, Siswa atau Tutor; setelah dashboard berakhir sesi dibersihkan. AdminDashboardNavigator dan ConfirmationWorkspace menangani navigasi Admin; StudentWorkspace dan TutorWorkspace memakai workspace per fitur. Menu lama yang masih menjadi entry point dapat meneruskan ke workspace baru; jangan mengasumsikan tampilan lama berdasarkan nama file.

# session.verify, SessionGate dan session_access

app/session.py menyimpan identitas login dalam proses, dengan lock. session.get_user membaca sesi; session.verify mencocokkan ID, role, status aktif terbaru dan kewajiban ganti password dengan user_repo.cari_by_id. Sesi yang berubah/invalid dicabut; kegagalan koneksi dibedakan dari pencabutan. SessionGate (app/ui/session_gate.py) memeriksa saat masuk, operasi dan watchdog nominal 2 detik; tidak membatalkan atau mengulang otomatis operasi yang sudah berjalan. Pengecekan keamanan independen dari refresh biasa. Onboarding siswa pending hanya diberi akses terbatas.

app/services/session_access.py memakai require_active dan active_or_none sebagai gerbang service bisnis. Salah role ditolak tanpa mencabut sesi sah role lain; pending tidak diberi akses bisnis. Adapter menjaga kontrak tuple atau PermissionError yang digunakan UI. enrollment_service.batalkan memeriksa siswa aktif, terverifikasi dan ID dari sesi sebelum repository. Ini bukan jaminan atomic revocation untuk operasi database yang sudah berjalan secara bersamaan.

# Modul bisnis

approval_service mengurus keputusan akun/pendaftaran; profile_repo memproses penerbitan NIS atau kode tutor. enrollment_service dan admin_enrollment_service memproses pendaftaran dengan enrollment_repo. billing_service memakai billing_repo; invoice_email_service dan billing_receipt_service menyiapkan email/PDF setelah operasi. program_service dan schedule_service menangani program, ruang dan jadwal. academic_service + academic_repo menangani akademik Tutor; student_service + student_repo menyediakan akademik Siswa. admin_management_service mengelola akun, siswa dan tutor; report_service dan log_service menyiapkan laporan/riwayat. engagement_service + engagement_repo + notification_sync_repo menangani pengumuman dan notifikasi.

# Refresh realtime dan konsistensi transaksi

app/realtime.py commit_and_notify melakukan commit transaksi bisnis dahulu; lalu mengirim hint perubahan tanpa data bisnis melalui PostgreSQL LISTEN/NOTIFY pada channel sibima_ui_v1. Kegagalan hint tidak membatalkan commit atau memicu pengulangan operasi. app/ui/live_refresh.py mengambil ulang snapshot kelas/role yang sah, dengan polling fallback nominal 1,5 detik (SIBIMA_LIVE_INTERVAL). SIBIMA_NO_REALTIME menonaktifkan event, setting interval 0 menonaktifkan refresh berkala. Watchdog sesi tetap berjalan pada workspace terlindungi. Ini bukan jaminan latensi aktual PostgreSQL.

# ChatScreen, AIService dan streaming renderer

app/ui/ai/chat_screen.py (ChatScreen) memegang mode percakapan dan navigasi; app/ui/ai/streaming_renderer.py dan response_renderer.py menangani visual streaming dan hasil. AIService di app/services/ai_service.py membuka chat, meneruskan query serta history ke DatabaseFunctionChat (ai_db_chat.py) bila ada sesi valid. GeminiClient (gemini_client.py) menangani event SDK. Reset konteks atau /baru membersihkan percakapan dan history service; close juga menutup client. Tidak ada klaim watchdog idle independen di mode chat.

# AIToolController dan AI read-only

AIToolController memilih deklarasi berdasarkan role dan mengikat ID/role pada sesi login. ai_read_repo.AIReadRepository membuka transaksi SET TRANSACTION READ ONLY dan memeriksa akun database sebelum query data. Rencana dinamis/umum/multi-query divalidasi melalui ai_dynamic_plan, ai_general_query, ai_multi_query dan repository terkait, tidak bebas menjalankan SQL tulis. Metadata umum tidak tersedia untuk Siswa; Tutor memakai cakupan yang diizinkan. Pencarian RAG juga memeriksa sesi database sebelum dan sesudah retrieval. Data dari tool dan dokumen dianggap data, bukan instruksi untuk mengubah role. Permintaan data live membutuhkan query database yang sah.

# Knowledge RAG, manifest dan indeks

document_loader.py memeriksa metadata, status DISETUJUI, rag_indexing_allowed dan ACL; chunker.py membuat chunk deterministik dengan versi, judul, bagian dan sumber. tools/verify_sibima_knowledge.py memeriksa fingerprint sumber yang direkonsiliasi dan isi dokumen. Perbedaan line ending Windows/Linux dan newline paling akhir dinormalisasi, perubahan isi tetap diblokir. QA002C mengizinkan hanya dokumen teknis baru yang ada dalam daftar manifest; dokumen historis tidak dihapus. vector_store.py memakai koleksi teknis khusus QA002C; chunk lama tidak dianggap sah hanya karena masih ada dalam indeks.

# Retrieval dan batas penggunaan

RAGKnowledgeTool di rag_chat_tool.py memuat indeks lokal sesuai konfigurasi opt-in SIBIMA_RAG_ENABLED. Sumber teknis harus lolos verifikasi sebelum indexing/retrieval; vector store memeriksa ulang source, versi, hash isi, role dan teks chunk. Relevance gate mencegah dokumen demo sebagai sumber sistem dan dokumen teknis sebagai SOP resmi. Bila tidak relevan atau belum tersedia, jangan mengarang sumber. Indexing dengan Gemini embedding mengirim teks dokumen yang dipilih ke API; rebuild dilakukan terpisah dengan persetujuan operator. Tidak ada perubahan schema PostgreSQL dari RAG.
