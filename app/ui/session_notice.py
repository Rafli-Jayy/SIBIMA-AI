"""Role-neutral session screens; the caller owns all session decisions."""
from .auth_workspace import AuthWorkspace, fit_line


class SessionNoticeWorkspace(AuthWorkspace):
    def _header_height(self):
        return 2 if self.app.output.get_size().rows>=12 else 1

    def _header(self):
        width=self.app.output.get_size().columns
        if self._header_height()==1:
            return [('class:brand',fit_line('S I B I M A',width))]
        return [('class:brand','S I B I M A\n'),
                ('class:rule','─'*max(1,min(100,width-2)))]


def show_session_notice(title, message, *, kind='error', auto=False):
    async def flow(view):
        await view.message(title,message,kind=kind,auto=auto,
                           action_label='Kembali sekarang' if auto else 'Kembali',
                           auto_when_static=True)
    return SessionNoticeWorkspace().run(flow)


def show_logout():
    # Called only after session.logout() returns successfully.
    return show_session_notice('LOGOUT BERHASIL','Sesi telah ditutup dengan aman. Kembali ke menu utama.',
                               kind='success',auto=True)


def show_session_ended(reason):
    from app import session
    if isinstance(reason,session.SessionUnavailable):
        return show_session_notice('SESI TIDAK TERVERIFIKASI',
            'Koneksi bermasalah. Silakan login kembali.',kind='warning')
    return show_session_notice('SESI BERAKHIR',
        'Akses akun telah berubah. Silakan login kembali.',kind='warning')
