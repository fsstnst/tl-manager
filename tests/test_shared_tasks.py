"""Creation of joint Ukraine/Poland tasks should retain per-TL assignments.

These tests use mocks only: no production database, Telegram or credentials.
"""
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

import backend


class SharedTaskTests(unittest.TestCase):
    def make_request(self, direction, people):
        cursor=MagicMock()
        cursor.fetchall.return_value=people
        cursor.fetchone.return_value={"id":42}
        conn=MagicMock()
        conn.cursor.return_value.__enter__.return_value=cursor
        conn.__enter__.return_value=conn
        payload={
            "title":"Проверить общий гайд",
            "description":"Единая инструкция для UA и PL",
            "direction":direction,
            "priority":"normal",
            "due":(datetime.now(timezone.utc)+timedelta(days=5)).isoformat(),
            "assignees":[person["name"] for person in people],
        }
        with patch.object(backend,"require_identity",return_value={
                "role":"admin","telegram_id":100,"name":"Руководитель"
             }), patch.object(backend,"db",return_value=conn), \
             patch.object(backend,"queue_message") as notify, \
             patch.object(backend,"vacation_cover_for",side_effect=lambda cur,slug:slug), \
             patch.object(backend,"event"):
            if direction=="ua" and any(p["direction"]=="pl" for p in people):
                with self.assertRaises(backend.AppError):
                    backend.create_task("signed",payload)
                return cursor,None,notify
            response=backend.create_task("signed",payload)
        return cursor,response,notify

    def test_combined_task_assigns_ua_and_pl(self):
        people=[
            {"slug":"yantoxic","name":"Yan Tsurkan","direction":"ua","telegram_id":111},
            {"slug":"nikgrkv","name":"Mykyta Horkavchuk","direction":"pl","telegram_id":222},
        ]
        cursor,response,notify=self.make_request("all",people)
        self.assertEqual(response["id"],42)
        assignment_calls=[
            call for call in cursor.execute.call_args_list
            if call.args[0].startswith("INSERT INTO assignments")
        ]
        self.assertEqual(len(assignment_calls),2)
        self.assertEqual({call.args[1][1] for call in assignment_calls},
                         {"yantoxic","nikgrkv"})
        self.assertEqual(notify.call_count,2)

    def test_single_country_scope_rejects_mixed_assignees(self):
        people=[
            {"slug":"yantoxic","name":"Yan Tsurkan","direction":"ua","telegram_id":111},
            {"slug":"nikgrkv","name":"Mykyta Horkavchuk","direction":"pl","telegram_id":222},
        ]
        cursor,response,notify=self.make_request("ua",people)
        self.assertIsNone(response)
        self.assertEqual(notify.call_count,0)
        self.assertFalse(any("INSERT INTO tasks" in call.args[0]
                             for call in cursor.execute.call_args_list))

    def test_shared_task_allows_all_nine_tl(self):
        people=[
            {"slug":slug,"name":name,"direction":direction,"telegram_id":None}
            for slug,(name,direction) in backend.TEAM.items()
        ]
        self.assertEqual(len(people),9)
        cursor,response,notify=self.make_request("all",people)
        self.assertEqual(response["id"],42)
        self.assertEqual(sum("INSERT INTO assignments" in call.args[0]
                             for call in cursor.execute.call_args_list),9)
        self.assertEqual(notify.call_count,0)


if __name__=="__main__":
    unittest.main()
