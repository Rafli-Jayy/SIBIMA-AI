"""Session watchdog independent of data refresh and animations."""
from __future__ import annotations

import asyncio
from threading import Lock
from app import session

CHECK_INTERVAL = 2.0


class SessionGate:
    def __init__(self, role, *, allow_pending_student=False):
        self.user = session.get_user()
        self.role = role
        self.pending = allow_pending_student
        self._lock = Lock()
        self._failure = None

    def check(self):
        # Foreground checks and the watchdog must not race two validations
        # for the same identity or reinterpret a DB failure as a revoked account.
        with self._lock:
            if self._failure is not None:
                kind, message = self._failure
                raise kind(message)
            try:
                return session.verify(self.role, expected_user=self.user,
                                      allow_pending_student=self.pending)
            except session.SessionError as exc:
                self._failure = (type(exc), str(exc))
                raise

    async def verify(self):
        return await asyncio.to_thread(self.check)

    async def watch(self, *, busy, end, approved=None):
        """Only one sequential check; never interrupt an ongoing operation."""
        while True:
            await asyncio.sleep(CHECK_INTERVAL)
            if busy():
                continue
            try:
                actual = await self.verify()
            except session.SessionError as exc:
                # A mutation could have started while verification was in
                # progress. Its own guarded busy call will check before/after.
                if busy():
                    continue
                end(exc)
                return
            if not busy() and self.pending and actual.get('status') == 'aktif' and approved:
                if approved():
                    return
