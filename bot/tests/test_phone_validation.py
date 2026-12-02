import os
import sqlite3
import tempfile
import unittest

os.environ.setdefault("BOT_TOKEN", "123456:AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA")
os.environ.setdefault("DATABASE_PATH", "/tmp/boxgram-bot-tests.sqlite3")

import bot.bot as app
from bot.bot import normalize_phone, valid_e164


class PhoneValidationTests(unittest.TestCase):
    def test_normalize_phone(self):
        self.assertEqual(normalize_phone("+1 (202) 555-0123"), "+12025550123")
        self.assertEqual(normalize_phone(""), "")
        self.assertEqual(normalize_phone(None), "")
        self.assertEqual(normalize_phone(12025550123), "")
        self.assertEqual(normalize_phone("+1abc2025550123"), "")
        self.assertEqual(normalize_phone("202-555-0123 ext 4"), "")
        self.assertEqual(normalize_phone("202+5550123"), "")
        self.assertEqual(normalize_phone("  +1 (202) 555-0123  "), "+12025550123")

    def test_valid_e164(self):
        self.assertTrue(valid_e164("+12025550123"))
        self.assertTrue(valid_e164("+819012345678"))
        self.assertFalse(valid_e164("12025550123"))
        self.assertFalse(valid_e164("+0123456789"))
        self.assertFalse(valid_e164("+123"))
        self.assertFalse(valid_e164("+1234567890123456"))
        self.assertFalse(valid_e164("+1 (202) 555-0123"))
        self.assertFalse(valid_e164("+1abc2025550123"))



class DatabaseMigrationTests(unittest.TestCase):
    def test_legacy_balance_is_backfilled_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            original_db = app.DB
            app.DB = os.path.join(tmp, "legacy.sqlite3")
            try:
                with sqlite3.connect(app.DB) as db:
                    db.execute("""
                        CREATE TABLE users(
                            tg_id INTEGER PRIMARY KEY, username TEXT, phone TEXT UNIQUE,
                            assigned_number TEXT, balance INTEGER NOT NULL DEFAULT 0,
                            created TEXT NOT NULL
                        )
                    """)
                    db.execute(
                        "INSERT INTO users(tg_id,username,balance,created) VALUES(?,?,?,?)",
                        (987654, "legacy", 125, "2026-01-01T00:00:00+00:00"),
                    )
                app.init_db()
                app.init_db()
                with sqlite3.connect(app.DB) as db:
                    rows = db.execute(
                        "SELECT tg_id,delta,reason FROM wallet_ledger"
                    ).fetchall()
                self.assertEqual(rows, [(987654, 125, "legacy balance migration")])
            finally:
                app.DB = original_db


if __name__ == "__main__":
    unittest.main()
