import os
import unittest

os.environ.setdefault("BOT_TOKEN", "123456:unit-test-token")
os.environ.setdefault("DATABASE_PATH", "/tmp/boxgram-bot-tests.sqlite3")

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


if __name__ == "__main__":
    unittest.main()
