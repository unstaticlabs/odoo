"""Session files under concurrent requests, with every interleaving explicit.

``SessionStore`` is an Odoo core patch (see ``docs/product/fork-overview.md``).
Its tests live here because the qualification runs the product add-on suites.
"""

import os
import subprocess
import sys
import time
from tempfile import TemporaryDirectory
from threading import Thread
from unittest.mock import patch

from freezegun import freeze_time

from odoo.http.session import (
    SESSION_DELETION_TIMER,
    SESSION_ROTATION_INTERVAL,
    STORED_SESSION_BYTES,
    SessionStore,
    logout,
)
from odoo.tests import BaseCase


class TestSessionStoreConcurrency(BaseCase):
    def setUp(self):
        super().setUp()
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.store = SessionStore(path=directory.name)
        clock = freeze_time("2026-01-01 08:00:00")
        self.clock = clock.start()
        self.addCleanup(clock.stop)

    def _signed_in(self):
        """A session as a login leaves it. Without a uid, rotation needs no env."""
        session = self.store.new()
        session.update(login="somebody", create_time=time.time())
        self.store.save(session)
        return session.sid

    def _load(self, sid):
        """Read the session the way an HTTP request does."""
        return self.store.get(sid, keep_sid=True)

    def _rotate(self, sid):
        """One request that rotates; return the sid of its new cookie."""
        session = self._load(sid)
        self.store.delete_old_sessions(session)
        self.store.rotate(session, None, soft=True)
        return session.sid

    def _copy(self, sid, create_time):
        """Store a second session with the same identifier."""
        copy = self.store.new()
        copy.update(self._load(sid), create_time=create_time)
        copy.sid = sid[:STORED_SESSION_BYTES] + copy.sid[STORED_SESSION_BYTES:]
        self.store.save(copy)
        return copy.sid

    def assertNoFile(self, sid):
        identifier = sid[:STORED_SESSION_BYTES]
        self.assertEqual(
            self.store.get_missing_session_identifiers([identifier]), {identifier},
        )

    def assertSignedIn(self, sid):
        session = self._load(sid)
        self.assertEqual(session.login, "somebody")
        self.assertGreater(session.get("deletion_time", float("inf")), time.time())

    def assertSignedOut(self, sid):
        session = self._load(sid)
        self.assertTrue(
            session.login is None or session["deletion_time"] <= time.time(),
        )

    def test_session_stays_readable_during_cleanup(self):
        sid = self._rotate(self._signed_in())
        self.clock.tick(SESSION_DELETION_TIMER + 1)
        cleaning = self._load(sid)
        save = self.store.save

        def read_then_save(session):
            self.assertSignedIn(sid)  # a parallel request reads at this moment
            save(session)

        with patch.object(self.store, "save", side_effect=read_then_save) as saved:
            self.store.delete_old_sessions(cleaning)
        saved.assert_called_once()
        self.assertSignedIn(sid)

    def test_cleanup_keeps_a_rotation_made_by_a_parallel_request(self):
        # The app was closed right after a rotation, so the cleanup is pending.
        sid = self._rotate(self._signed_in())
        self.clock.tick(SESSION_ROTATION_INTERVAL + 1)
        slow = self._load(sid)
        new_sid = self._rotate(sid)

        self.store.delete_old_sessions(slow)

        self.assertSignedIn(new_sid)
        self.store.rotate(slow, None, soft=True)
        self.assertEqual(slow.sid, new_sid, "both responses carry one cookie")

    def test_expired_session_cleanup_keeps_its_successor(self):
        sid = self._rotate(self._signed_in())
        self.clock.tick(SESSION_ROTATION_INTERVAL + 1)
        session = self._load(sid)
        self.store.rotate(session, None, soft=True)  # the cleanup did not run
        self.clock.tick(SESSION_DELETION_TIMER + 1)

        self.store.delete_old_sessions(self._load(sid))

        self.assertSignedOut(sid)
        self.assertSignedIn(session.sid)

    def test_late_save_does_not_undo_a_rotation(self):
        sid = self._signed_in()
        self.clock.tick(SESSION_ROTATION_INTERVAL + 1)
        slow = self._load(sid)
        new_sid = self._rotate(sid)

        slow["debug"] = "1"
        self.store.save(slow)
        self.store.rotate(slow, None, soft=True)

        self.assertEqual(slow.sid, new_sid, "both responses carry one cookie")
        self.clock.tick(SESSION_DELETION_TIMER + 1)
        self.assertSignedOut(sid)
        self.assertSignedIn(new_sid)

    def test_parallel_rotations_make_one_successor(self):
        session = self._load(self._signed_in())
        self.store.rotate(session, None)  # as a sign-in does
        sid = session.sid
        self.clock.tick(SESSION_ROTATION_INTERVAL + 1)
        first, second = self._load(sid), self._load(sid)
        reads = [self._load(sid)]
        get = self.store.get
        self.store.rotate(first, None, soft=True)

        # The second request read the file before the first one wrote to it.
        def early_read(*args, **kwargs):
            return reads.pop() if reads else get(*args, **kwargs)

        with patch.object(self.store, "get", side_effect=early_read):
            self.store.rotate(second, None, soft=True)

        self.assertFalse(reads)
        self.assertEqual(first.sid, second.sid)
        self.assertNotEqual(first.sid, sid)
        self.assertSignedIn(first.sid)

    def test_logout_removes_every_successor(self):
        sid = self._signed_in()
        self.clock.tick(SESSION_ROTATION_INTERVAL + 1)
        successor = self._load(self._rotate(sid))
        successor["uid"] = 1
        self.store.save(successor)
        self.clock.tick(1)
        other = self._copy(successor.sid, time.time())

        logout(successor)
        self.store.rotate(successor, None)

        for old_sid in (sid, other):
            self.assertIsNone(self._load(old_sid).login)
        self.assertIsNone(self._load(successor.sid).login)

    def test_lost_response_recovers_only_during_the_grace_period(self):
        sid = self._signed_in()
        self.clock.tick(SESSION_ROTATION_INTERVAL + 1)
        new_sid = self._rotate(sid)
        self.clock.tick(SESSION_DELETION_TIMER - 1)
        self.assertSignedIn(sid)
        self.assertEqual(self._rotate(sid), new_sid)
        self.clock.tick(2)
        self.assertSignedOut(sid)

    def test_cleanup_removes_every_older_session(self):
        first = self._signed_in()
        self.clock.tick(SESSION_ROTATION_INTERVAL + 1)
        second = self._rotate(first)
        # An older file without an end date must not outlive the rotation.
        older = self._copy(second, time.time() - 1)
        self.clock.tick(SESSION_DELETION_TIMER + 1)

        self.store.delete_old_sessions(self._load(second))

        self.assertTrue(self._load(first).login is None)
        self.assertTrue(self._load(older).login is None)
        self.assertSignedIn(second)

    def test_revocation_removes_every_file(self):
        first = self._signed_in()
        self.clock.tick(SESSION_ROTATION_INTERVAL + 1)
        second = self._rotate(first)
        identifier = first[:STORED_SESSION_BYTES]
        self.store.delete_from_identifiers([identifier])
        self.assertNoFile(first)
        self.assertSignedOut(first)
        self.assertSignedOut(second)

    def _end_by_logout(self, sid):
        session = self._load(sid)
        session.delete_all_sids = True  # what logout() sets for a signed-in user
        session.clear()
        self.store.rotate(session, None)

    def _end_by_revocation(self, sid):
        self.store.delete_from_identifiers([sid[:STORED_SESSION_BYTES]])

    def test_ended_session_stays_ended(self):
        def late_save(session):
            session["debug"] = "1"
            self.store.save(session)

        def late_rotation(session):
            self.store.rotate(session, None, soft=True)

        for end in (self._end_by_logout, self._end_by_revocation):
            for late in (late_save, late_rotation, self.store.delete_old_sessions):
                with self.subTest(end=end.__name__, late=late.__name__):
                    sid = self._rotate(self._signed_in())
                    self.clock.tick(SESSION_ROTATION_INTERVAL + 1)
                    slow = self._load(sid)
                    end(sid)
                    late(slow)
                    self.assertNoFile(sid)
                    self.assertFalse(slow.can_save, "the response has no cookie")
                    self.assertEqual(slow.sid, sid)

    def test_ended_session_does_not_replace_a_new_one(self):
        sid = self._signed_in()
        slow = self._load(sid)
        self._end_by_revocation(sid)
        self.clock.tick(1)
        anonymous = self._load(sid)
        anonymous.update(login=None, create_time=time.time())
        self.store.save(anonymous)

        slow["debug"] = "1"
        self.store.save(slow)

        self.assertIsNone(self._load(sid).login)

    def test_new_session_is_created(self):
        sid = self.store.generate_key()  # a browser can hold an id without a file
        first, second = self._load(sid), self._load(sid)
        first.update(debug="1", create_time=time.time())
        self.store.save(first)
        self.assertEqual(self._load(sid).debug, "1")

        # Two first requests make one session, and both can go on.
        self.clock.tick(1)
        second.update(debug="2", create_time=time.time())
        self.store.save(second)
        first["debug"] = "3"
        self.store.save(first)
        self.assertEqual(self._load(sid).debug, "3")

    def test_delete_without_a_directory(self):
        session = self.store.new()
        with patch("odoo.http.session.os.makedirs", side_effect=PermissionError):
            self.store.delete(session)
            self.store.delete_from_identifiers([session.sid[:STORED_SESSION_BYTES]])

    def test_lock_is_free_after_a_fork(self):
        session = self._load(self._signed_in())
        directory = os.path.dirname(self.store.get_session_path(session.sid))
        with self.store._lock(directory):
            fd = next(
                fd for fd in range(3, 1024)
                if os.path.exists(f"/dev/fd/{fd}")
                and os.path.realpath(f"/proc/self/fd/{fd}") == os.path.realpath(directory)
            )
            copy = os.dup(fd)  # what a forked process keeps
        self.addCleanup(os.close, copy)
        thread = Thread(target=self.store.save, args=(session,), daemon=True)
        thread.start()
        thread.join(5)
        self.assertFalse(thread.is_alive())

    def test_vacuum_removes_only_inactive_sessions(self):
        inactive, active = self._signed_in(), self._signed_in()
        os.utime(self.store.get_session_path(inactive), (time.time() - 11,) * 2)
        os.utime(self.store.get_session_path(active), (time.time() - 9,) * 2)
        self.store.vacuum(max_lifetime=10)
        self.assertNoFile(inactive)
        self.assertSignedIn(active)

    def test_other_process_ends_the_session_during_a_write(self):
        def save(session):
            self.store.save(session)

        def rotate(session):
            self.store.rotate(session, None, soft=True)

        # Another process is deleting the session: it holds the lock.
        script = (
            "import fcntl, os, sys\n"
            "path = sys.argv[1]\n"
            "fd = os.open(os.path.dirname(path), os.O_RDONLY)\n"
            "fcntl.flock(fd, fcntl.LOCK_EX)\n"
            "print('locked', flush=True)\n"
            "sys.stdin.readline()\n"
            "os.unlink(path)\n"
        )
        for write in (save, rotate):
            with self.subTest(write=write.__name__):
                sid = self._signed_in()
                slow = self._load(sid)
                with subprocess.Popen(
                    [sys.executable, "-c", script, self.store.get_session_path(sid)],
                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
                ) as other:
                    self.assertEqual(other.stdout.readline(), "locked\n")
                    thread = Thread(target=write, args=(slow,))
                    thread.start()
                    thread.join(0.3)
                    waited = thread.is_alive()
                    other.stdin.write("\n")
                    other.stdin.flush()
                    thread.join(10)
                self.assertTrue(waited, "the write waits for the other process")
                self.assertFalse(thread.is_alive())
                self.assertNoFile(sid)
