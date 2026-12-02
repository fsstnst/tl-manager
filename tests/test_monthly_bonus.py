"""Regression tests for monthly per-TL bonus percentages.

No database, Telegram token, internet or production data is needed.
"""
import unittest
from datetime import datetime, timezone, timedelta
from unittest.mock import MagicMock, patch
from zoneinfo import ZoneInfo

import backend


def kyiv(y,m,d,h=12):
    return datetime(y,m,d,h,tzinfo=ZoneInfo("Europe/Kyiv"))


class BonusReportTests(unittest.TestCase):
    def fake_report(self, month, country, items):
        cursor=MagicMock()
        cursor.fetchall.return_value=items
        connection=MagicMock()
        connection.cursor.return_value.__enter__.return_value=cursor
        connection.__enter__.return_value=connection
        with patch.object(backend, "require_identity",
                          return_value={"role":"admin","telegram_id":101}),\
             patch.object(backend, "db",return_value=connection):
            report=backend.monthly_bonus_report("signed",month,country)
        self.assertIn("t.deleted_at IS NULL",cursor.execute.call_args[0][0])
        return report

    def test_scores_each_tl_assignment_separately(self):
        items=[
          {"slug":"yantoxic","status":"done",
           "effective_due":kyiv(2026,11,12),
           "completed_at":kyiv(2026,11,11)},
          {"slug":"yantoxic","status":"done",
           "effective_due":kyiv(2026,11,20),
           "completed_at":kyiv(2026,11,25)},
          {"slug":"e_koliesnikovgb","status":"done",
           "effective_due":kyiv(2026,11,20),
           "completed_at":kyiv(2026,12,1)},
          {"slug":"yantoxic","status":"open",
           "effective_due":kyiv(2026,12,25),
           "completed_at":None},
        ]
        result=self.fake_report("2026-11","ua",items)
        by_name={row["slug"]:row for row in result["people"]}
        yan=by_name["yantoxic"]
        self.assertEqual(yan["assigned"],2)
        self.assertEqual(yan["completed"],2)
        self.assertEqual(yan["on_time"],1)
        self.assertEqual(yan["completed_late"],1)
        self.assertEqual(yan["completion_pct"],100.0)
        self.assertEqual(yan["on_time_pct"],50.0)
        self.assertEqual(yan["bonus_pct"],50.0)
        self.assertEqual(result["bonus_kpi"],"on_time_pct")
        edik=by_name["e_koliesnikovgb"]
        self.assertEqual(edik["assigned"],1)
        self.assertEqual(edik["completed"],0)
        self.assertEqual(edik["completed_after_month"],1)
        self.assertEqual(edik["pending"],1)
        self.assertEqual(result["totals"]["assigned"],3)
        self.assertEqual(result["totals"]["completion_pct"],66.7)
        self.assertEqual(len(result["people"]),6)
        self.assertIsNone(by_name["meeplzc"]["completion_pct"])

    def test_team_filter(self):
        items=[
            {"slug":"yantoxic","status":"done",
             "effective_due":kyiv(2026,11,8),
             "completed_at":kyiv(2026,11,7)},
            {"slug":"nikgrkv","status":"open",
             "effective_due":kyiv(2026,11,15),
             "completed_at":None}
        ]
        result=self.fake_report("2026-11","pl",items)
        self.assertEqual(len(result["people"]),3)
        self.assertEqual(result["totals"]["assigned"],1)
        self.assertEqual(result["totals"]["completed"],0)

    def test_month_boundary_uses_kyiv_not_utc(self):
        # 2026-11-30 22:30 UTC is December 1 in Kyiv.
        row={"slug":"yantoxic","status":"open",
             "effective_due":datetime(2026,11,30,22,30,tzinfo=timezone.utc),
             "completed_at":None}
        nov=self.fake_report("2026-11","ua",[row])
        dec=self.fake_report("2026-12","ua",[row])
        self.assertEqual(nov["totals"]["assigned"],0)
        self.assertEqual(dec["totals"]["assigned"],1)

    def test_month_and_direction_validation(self):
        with patch.object(backend,"require_identity",return_value={"role":"admin"}):
            for m in ("2026-00","not-a-month","2026-13","2025-12"):
                with self.assertRaises(backend.AppError):
                    backend.monthly_bonus_report("signed",m)
            with self.assertRaises(backend.AppError):
                backend.monthly_bonus_report("signed","2026-12","invalid")


if __name__=="__main__":
    unittest.main()
