"""Dashboard dan navigasi Tutor UI-008."""
from app import session
from app.ui.session_notice import show_logout, show_session_notice
from app.ui.tutor_workspace import TutorDashboardNavigator
from app.ui import tutor_academic, tutor_communication


def jalankan():
    navigator=TutorDashboardNavigator()
    while True:
        pengguna=session.get_user()
        if not pengguna or pengguna.get('role')!='tutor':
            show_session_notice('AKSES DITOLAK','Silakan login sebagai Tutor.')
            return
        pengguna=session.verify('tutor')
        pilihan=navigator.run(pengguna)
        if pilihan=='refresh':
            continue
        if pilihan is None or pilihan=='logout':
            session.logout()
            show_logout()
            return
        session.verify('tutor')  # gate every dispatch, even in manual mode
        if pilihan == "ai":
            from app.services.ai_service import buka_ai
            buka_ai("tutor")
        elif pilihan=='notifikasi':
            tujuan=tutor_communication.notifikasi()
            if tujuan=='tertunda':
                tutor_communication.tertunda()
            elif tujuan:
                tutor_academic.jalankan_modul(tujuan)
        elif pilihan=='pengumuman_tutor':
            tutor_communication.pengumuman()
        elif pilihan=='tertunda':
            tutor_communication.tertunda()
        else:
            tutor_academic.jalankan_modul(pilihan)
