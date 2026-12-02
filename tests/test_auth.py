"""Offline smoke tests for Telegram Mini App authentication."""
import hashlib
import hmac
import json
import os
import time
import unittest
from unittest.mock import patch
from urllib.parse import urlencode

import backend

class AuthorizationTests(unittest.TestCase):
    def init_data(self, token="123:TEST-TOKEN"):
        payload = {
            "auth_date": str(int(time.time())),
            "user": json.dumps({"id":123456789,"username":"E_KoliesnikovGB","first_name":"Eduard"},
                               separators=(",",":"), ensure_ascii=False),
            "signature": "telegram-third-party-ed25519-placeholder",
        }
        check = "\n".join(f"{k}={v}" for k,v in sorted(payload.items()))
        key = hmac.new(b"WebAppData", token.encode(), hashlib.sha256).digest()
        payload["hash"] = hmac.new(key,check.encode(),hashlib.sha256).hexdigest()
        return urlencode(payload)

    def test_good_init_data(self):
        with patch.dict(os.environ,{"BOT_TOKEN":"123:TEST-TOKEN"}):
            user=backend.verify_init_data(self.init_data())
            self.assertEqual(user["id"],123456789)
            self.assertEqual(user["username"],"E_KoliesnikovGB")

    def test_tamper_rejected(self):
        with patch.dict(os.environ,{"BOT_TOKEN":"123:TEST-TOKEN"}):
            raw=self.init_data().replace("E_KoliesnikovGB","other_user")
            with self.assertRaises(backend.AppError):
                backend.verify_init_data(raw)

    def test_wrong_token_rejected(self):
        with patch.dict(os.environ,{"BOT_TOKEN":"wrong-token"}):
            with self.assertRaises(backend.AppError):
                backend.verify_init_data(self.init_data())

    def test_admin_ids(self):
        with patch.dict(os.environ,{"ADMIN_TELEGRAM_IDS":"123456, 987654, abc"}):
            self.assertEqual(backend.admin_ids(),{123456,987654})

    def test_nine_tl_slots(self):
        self.assertEqual(len(backend.TEAM),9)
        self.assertEqual(backend.TEAM["e_koliesnikovgb"][0],"Eduard Koliesnikov")

if __name__ == "__main__":
    unittest.main()
