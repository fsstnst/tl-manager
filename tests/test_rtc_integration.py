"""Regression tests for RTC Google Sheets <-> TL Task Manager integration.

Mocks only: no production PostgreSQL, Telegram or Google credentials.
"""
import unittest
from datetime import datetime, timezone
from unittest.mock import MagicMock, patch

import rtc_integration as rtc
from backend import AppError


SHEET="1" + "A"*43
TOKEN="x"*48
PAYLOAD={
  "spreadsheetId":SHEET,
  "rowId":"ad4b93ed-43b8-41b3-8eb5-583903a95b9e",
  "agent":"Agent Example",
  "teamLeader":"Yan Tsurkan",
  "details":"Проверить кейс https://teams.microsoft.com/example",
}


class RtcSyncTests(unittest.TestCase):
    def test_token_is_required_and_compared(self):
        with patch.dict("os.environ",{"RTC_SYNC_TOKEN":TOKEN},clear=False):
            rtc.authenticate(TOKEN)
            for bad in ("",TOKEN[:-1]+"y"):
                with self.assertRaises(AppError) as err:
                    rtc.authenticate(bad)
                self.assertEqual(err.exception.code,403)

    def test_sheet_allowlist_blocks_other_sources(self):
        with patch.dict("os.environ",{"RTC_SPREADSHEET_ID":SHEET},clear=False):
            rtc.allow_sheet(SHEET)
            with self.assertRaises(AppError) as err:
                rtc.allow_sheet("different-spreadsheet")
            self.assertEqual(err.exception.code,403)

    def db_cursor(self,fetchone=None,fetchall=None):
        cur=MagicMock()
        cur.fetchone.side_effect=fetchone
        if fetchall is not None:
            cur.fetchall.return_value=fetchall
        conn=MagicMock()
        conn.cursor.return_value.__enter__.return_value=cur
        conn.__enter__.return_value=conn
        return conn,cur

    def test_creates_single_tl_task_with_24_hour_deadline(self):
        conn,cur=self.db_cursor([
            None,{"telegram_id":123456},{"id":41}
        ])
        before=datetime.now(timezone.utc)
        with patch.dict("os.environ",{"RTC_SPREADSHEET_ID":SHEET},clear=False),\
             patch.object(rtc,"db",return_value=conn),\
             patch.object(rtc,"event"),\
             patch.object(rtc,"vacation_cover_for",return_value="yantoxic"),\
             patch.object(rtc,"queue_message") as message:
            result=rtc.create_from_row(PAYLOAD)
        after=datetime.now(timezone.utc)
        self.assertEqual(result,{"taskId":41,"created":True})
        insert=next(call for call in cur.execute.call_args_list
                    if "INSERT INTO tasks" in call.args[0])
        values=insert.args[1]
        self.assertEqual(values[0], "Agent Example")
        due=values[3]
        self.assertLessEqual(before.timestamp()+86400,due.timestamp())
        self.assertGreaterEqual(after.timestamp()+86400,due.timestamp())
        self.assertEqual(values[2],"ua")
        self.assertIn("teams.microsoft.com",values[1])
        self.assertEqual(message.call_count,1)
        assigned=next(call for call in cur.execute.call_args_list
                      if "INSERT INTO assignments" in call.args[0])
        self.assertEqual(assigned.args[1],(41,"yantoxic"))

    def test_retry_returns_existing_task_without_duplicate(self):
        conn,cur=self.db_cursor([{"task_id":41}])
        with patch.dict("os.environ",{"RTC_SPREADSHEET_ID":SHEET},clear=False),\
             patch.object(rtc,"db",return_value=conn):
            result=rtc.create_from_row(PAYLOAD)
        self.assertEqual(result,{"taskId":41,"created":False})
        self.assertFalse(any("INSERT INTO tasks" in call.args[0]
                             for call in cur.execute.call_args_list))

    def test_unknown_team_leader_not_assigned_to_wrong_person(self):
        payload={**PAYLOAD,"teamLeader":"Unknown Team Leader"}
        with patch.dict("os.environ",{"RTC_SPREADSHEET_ID":SHEET},clear=False):
            with self.assertRaises(AppError):
                rtc.create_from_row(payload)

    def test_completion_status_only_for_assignee_and_not_deleted(self):
        conn,cur=self.db_cursor(fetchall=[
            {"row_id":"a","task_id":1,"status":"done","deleted_at":None},
            {"row_id":"b","task_id":2,"status":"open","deleted_at":None},
            {"row_id":"c","task_id":3,"status":"done","deleted_at":datetime.now(timezone.utc)},
        ])
        with patch.dict("os.environ",{"RTC_SPREADSHEET_ID":SHEET},clear=False),\
             patch.object(rtc,"db",return_value=conn):
            result=rtc.statuses(SHEET)
        self.assertEqual([x["done"] for x in result["rows"]],[True,False,False])
        self.assertTrue(result["rows"][2]["deleted"])


if __name__=="__main__":
    unittest.main()
