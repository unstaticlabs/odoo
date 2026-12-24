"""Session files under concurrent requests, with every interleaving explicit.

``SessionStore`` is an Odoo core patch (see ``docs/product/fork-overview.md``).
Its tests live here because the qualification runs the product add-on suites.
"""

import time
from tempfile import TemporaryDirectory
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
        other = self._load(successor.sid)
        other.sid = sid[:STORED_SESSION_BYTES] + self.store.generate_key()[STORED_SESSION_BYTES:]
        other["create_time"] = time.time()
        self.store.save(other)

        logout(successor)
        self.store.rotate(successor, None)

        for old_sid in (sid, other.sid):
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
        older = self._load(second)
        older.sid = second[:STORED_SESSION_BYTES] + self.store.generate_key()[STORED_SESSION_BYTES:]
        older["create_time"] -= 1
        self.store.save(older)
        self.clock.tick(SESSION_DELETION_TIMER + 1)

        self.store.delete_old_sessions(self._load(second))

        self.assertTrue(self._load(first).login is None)
        self.assertTrue(self._load(older.sid).login is None)
        self.assertSignedIn(second)

    def test_revocation_removes_every_file(self):
        first = self._signed_in()
        self.clock.tick(SESSION_ROTATION_INTERVAL + 1)
        second = self._rotate(first)
        identifier = first[:STORED_SESSION_BYTES]
        self.store.delete_from_identifiers([identifier])
        self.assertEqual(
            self.store.get_missing_session_identifiers([identifier]), {identifier},
        )
        self.assertSignedOut(first)
        self.assertSignedOut(second)
