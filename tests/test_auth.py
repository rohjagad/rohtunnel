from __future__ import annotations

import sqlite3
import tempfile
import unittest
from pathlib import Path

from rohtunnel.auth import (
    LoginRateLimiter,
    cleanup_expired_sessions,
    create_admin,
    create_session,
    delete_session,
    get_session,
    hash_password,
    verify_csrf,
    verify_password,
)
from rohtunnel.db import init_db


class PasswordTests(unittest.TestCase):
    def test_hash_and_verify(self) -> None:
        stored = hash_password("correct horse battery staple")
        self.assertTrue(stored.startswith("scrypt$"))
        self.assertNotIn("correct horse", stored)
        self.assertTrue(verify_password("correct horse battery staple", stored))
        self.assertFalse(verify_password("wrong password", stored))
        self.assertFalse(verify_password("", stored))

    def test_salted_hashes_differ(self) -> None:
        self.assertNotEqual(hash_password("same-password"), hash_password("same-password"))

    def test_verify_rejects_malformed(self) -> None:
        for bad in ("", "plain", "scrypt$1$2$3", "scrypt$x$8$1$c2FsdA==$aGFzaA==", "scrypt$16384$8$1$!!!$aGFzaA=="):
            self.assertFalse(verify_password("anything", bad))


class AdminSessionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tempdir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tempdir.name) / "store.sqlite3"
        self.conn, _ = init_db(self.db_path)

    def tearDown(self) -> None:
        self.conn.close()
        self.tempdir.cleanup()

    def test_create_admin_validation_and_duplicate(self) -> None:
        admin_id = create_admin(self.conn, "Alice", "password123", role="owner")
        row = self.conn.execute("SELECT * FROM admin_users WHERE id = ?", (admin_id,)).fetchone()
        self.assertEqual(row["username"], "alice")
        self.assertEqual(row["role"], "owner")
        self.assertTrue(row["password_hash"].startswith("scrypt$"))
        with self.assertRaises(ValueError):
            create_admin(self.conn, "alice", "password123")
        with self.assertRaises(ValueError):
            create_admin(self.conn, "ab", "password123")
        with self.assertRaises(ValueError):
            create_admin(self.conn, "bob", "short")
        with self.assertRaises(ValueError):
            create_admin(self.conn, "bob", "password123", role="superuser")

    def test_session_lifecycle(self) -> None:
        admin_id = create_admin(self.conn, "admin", "password123")
        token, csrf = create_session(self.conn, admin_id, ttl_hours=12, ip="1.2.3.4", user_agent="ua")
        self.assertNotEqual(token, csrf)
        stored = self.conn.execute("SELECT * FROM admin_sessions").fetchone()
        self.assertNotEqual(stored["token_hash"], token)
        self.assertEqual(len(stored["token_hash"]), 64)
        session = get_session(self.conn, token)
        self.assertIsNotNone(session)
        self.assertEqual(session["username"], "admin")
        self.assertEqual(session["csrf_token"], csrf)
        self.assertIsNone(get_session(self.conn, "wrong-token"))
        self.assertTrue(verify_csrf(session, csrf))
        self.assertFalse(verify_csrf(session, "wrong"))
        self.assertFalse(verify_csrf(session, None))

        delete_session(self.conn, token)
        self.assertIsNone(get_session(self.conn, token))

    def test_expired_session_not_returned_and_cleaned(self) -> None:
        admin_id = create_admin(self.conn, "admin", "password123")
        token, _ = create_session(self.conn, admin_id, ttl_hours=-1)
        self.assertIsNone(get_session(self.conn, token))
        self.assertEqual(cleanup_expired_sessions(self.conn), 1)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM admin_sessions").fetchone()[0], 0)

    def test_inactive_admin_session_rejected(self) -> None:
        admin_id = create_admin(self.conn, "admin", "password123")
        token, _ = create_session(self.conn, admin_id)
        self.conn.execute("UPDATE admin_users SET active = 0 WHERE id = ?", (admin_id,))
        self.assertIsNone(get_session(self.conn, token))


class RateLimiterTests(unittest.TestCase):
    def test_limiter_window_and_reset(self) -> None:
        now = [0.0]
        limiter = LoginRateLimiter(2, 60, clock=lambda: now[0])
        self.assertFalse(limiter.is_limited("ip"))
        limiter.record_failure("ip")
        self.assertFalse(limiter.is_limited("ip"))
        self.assertEqual(limiter.retry_after("ip"), 0)
        limiter.record_failure("ip")
        self.assertTrue(limiter.is_limited("ip"))
        self.assertEqual(limiter.retry_after("ip"), 60)
        self.assertFalse(limiter.is_limited("other-ip"))
        now[0] = 30.0
        self.assertEqual(limiter.retry_after("ip"), 30)
        now[0] = 61.0
        self.assertFalse(limiter.is_limited("ip"))
        limiter.record_failure("ip")
        limiter.reset("ip")
        self.assertFalse(limiter.is_limited("ip"))


if __name__ == "__main__":
    unittest.main()
