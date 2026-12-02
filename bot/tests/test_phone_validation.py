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


class RefundTests(unittest.TestCase):
    def test_refund_restores_balance_but_retires_delivered_unit(self):
        with tempfile.TemporaryDirectory() as tmp:
            original_db = app.DB
            app.DB = os.path.join(tmp, "refund.sqlite3")
            try:
                app.init_db()
                with app.connect() as db:
                    db.execute(
                        "INSERT INTO users(tg_id,username,balance,created) VALUES(?,?,?,?)",
                        (12345, "buyer", 40, app.now()),
                    )
                    item = db.execute(
                        "INSERT INTO items(category,title,price,stock) VALUES(?,?,?,?)",
                        ("numbers", "Test number", 30, 0),
                    )
                    unit = db.execute(
                        "INSERT INTO item_stock_units(item_id,secret,status,created) VALUES(?,?,?,?)",
                        (item.lastrowid, "+12025550123", "sold", app.now()),
                    )
                    db.execute(
                        """INSERT INTO purchases(tg_id,item_id,title,price,status,created,unit_id)
                           VALUES(?,?,?,?,?,?,?)""",
                        (12345, item.lastrowid, "Test number", 30, "paid", app.now(), unit.lastrowid),
                    )
                self.assertEqual(app.refund_purchase(1, 999), "refunded")
                self.assertEqual(app.refund_purchase(1, 999), "already_refunded")
                with app.connect() as db:
                    user = db.execute("SELECT balance FROM users WHERE tg_id=12345").fetchone()
                    stock = db.execute("SELECT stock FROM items WHERE id=?", (item.lastrowid,)).fetchone()
                    purchase = db.execute("SELECT status FROM purchases WHERE id=1").fetchone()
                    restored_unit = db.execute("SELECT status,purchase_id FROM item_stock_units WHERE id=?", (unit.lastrowid,)).fetchone()
                    ledger = db.execute(
                        "SELECT delta,reason FROM wallet_ledger WHERE tg_id=12345 ORDER BY id"
                    ).fetchall()
                self.assertEqual(user["balance"], 70)
                self.assertEqual(stock["stock"], 0)
                self.assertEqual(purchase["status"], "refunded")
                self.assertEqual(restored_unit["status"], "refunded")
                self.assertEqual(restored_unit["purchase_id"], 1)
                self.assertEqual([row["delta"] for row in ledger], [30])
            finally:
                app.DB = original_db

    def test_refund_unknown_order_does_not_change_wallet(self):
        with tempfile.TemporaryDirectory() as tmp:
            original_db = app.DB
            app.DB = os.path.join(tmp, "refund.sqlite3")
            try:
                app.init_db()
                self.assertEqual(app.refund_purchase(404, 999), "not_found")
            finally:
                app.DB = original_db

class PaymentSchemaTests(unittest.TestCase):
    def test_unmatched_payment_is_recorded_once_for_manual_review(self):
        from types import SimpleNamespace
        with tempfile.TemporaryDirectory() as tmp:
            original_db = app.DB
            app.DB = os.path.join(tmp, "payment-issues.sqlite3")
            try:
                app.init_db()
                payment = SimpleNamespace(
                    telegram_payment_charge_id="charge-orphan-1",
                    invoice_payload="unknown-payload",
                    total_amount=75,
                    currency="XTR",
                )
                app.record_payment_exception(payment, 777, "invoice_mismatch")
                app.record_payment_exception(payment, 777, "invoice_mismatch")
                with app.connect() as db:
                    rows = db.execute(
                        "SELECT tg_id,amount,currency,reason,resolved_at FROM payment_exceptions"
                    ).fetchall()
                self.assertEqual(len(rows), 1)
                self.assertEqual(tuple(rows[0]), (777, 75, "XTR", "invoice_mismatch", None))
            finally:
                app.DB = original_db

    def test_payment_tables_are_created_and_charge_is_unique(self):
        with tempfile.TemporaryDirectory() as tmp:
            original_db = app.DB
            app.DB = os.path.join(tmp, "payments.sqlite3")
            try:
                app.init_db()
                with app.connect() as db:
                    db.execute("INSERT INTO users(tg_id,username,created) VALUES(?,?,?)", (555, "payer", app.now()))
                    db.execute("INSERT INTO payment_intents(payload,tg_id,amount,created) VALUES(?,?,?,?)", ("intent-1", 555, 50, app.now()))
                    db.execute("INSERT INTO star_payments(charge_id,payload,tg_id,amount,created) VALUES(?,?,?,?,?)", ("charge-1", "intent-1", 555, 50, app.now()))
                    with self.assertRaises(sqlite3.IntegrityError):
                        db.execute("INSERT INTO star_payments(charge_id,payload,tg_id,amount,created) VALUES(?,?,?,?,?)", ("charge-1", "intent-2", 555, 50, app.now()))
            finally:
                app.DB = original_db

if __name__ == "__main__":
    unittest.main()
