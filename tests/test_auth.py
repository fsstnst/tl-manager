"""Offline smoke tests for Telegram Mini App authentication."""
import hashlib
import hmac
import json
import os
import time
import unittest
from unittest.mock import patch
from urllib.parse import urlencode
from datetime import datetime, timezone, timedelta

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

    def test_extension_deadline_must_be_later(self):
        now=datetime.now(timezone.utc)
        existing=now+timedelta(hours=2)
        proposed=now+timedelta(hours=4)
        self.assertEqual(backend.parse_extension_due(proposed.isoformat(),existing),proposed)
        with self.assertRaises(backend.AppError):
            backend.parse_extension_due(existing.isoformat(),existing)
        with self.assertRaises(backend.AppError):
            backend.parse_extension_due((now-timedelta(minutes=5)).isoformat(),existing)
        with self.assertRaises(backend.AppError):
            backend.parse_extension_due("2026-12-03T14:00",existing)

    def test_assignment_effective_deadline_and_pending_request(self):
        now=datetime.now(timezone.utc)
        task_due=now+timedelta(hours=1)
        extended=now+timedelta(hours=6)
        rows=[{
          "id":13,"title":"Shared task","description":"","direction":"ua",
          "priority":"normal","due":task_due,"created_at":now,"owner":"Manager",
          "slug":"yantoxic","status":"blocked","note":"Need more time",
          "completed_at":None,"due_override":extended,
          "staff_name":"Yan Tsurkan","request_id":10,
          "proposed_due":extended+timedelta(hours=3),"request_reason":"Need more data"
        },{
          "id":13,"title":"Shared task","description":"","direction":"ua",
          "priority":"normal","due":task_due,"created_at":now,"owner":"Manager",
          "slug":"meeplzc","status":"open","note":None,
          "completed_at":None,"due_override":None,
          "staff_name":"Oleksandr Palii","request_id":None,
          "proposed_due":None,"request_reason":None
        }]
        result=backend.task_payload(rows)
        self.assertEqual(len(result),1)
        self.assertEqual(len(result[0]["assignments"]),2)
        self.assertEqual(result[0]["assignments"][0]["due"],extended.isoformat())
        self.assertEqual(result[0]["assignments"][1]["due"],task_due.isoformat())
        self.assertEqual(result[0]["assignments"][0]["extension"]["status"],"pending")

    def test_nine_tl_slots(self):
        self.assertEqual(len(backend.TEAM),9)
        self.assertEqual(backend.TEAM["e_koliesnikovgb"][0],"Eduard Koliesnikov")

if __name__ == "__main__":
    unittest.main()
