"""RTC Google Sheets <-> TL task synchronization.

Google Apps Script calls these endpoints with a server-side shared secret.
No Telegram login bypass is provided to end users: this is a scoped
machine-to-machine integration protected by RTC_SYNC_TOKEN and sheet allowlist.
"""
import hmac
import os
import re
from datetime import datetime, timezone, timedelta

from backend import AppError, TEAM, db, event, queue_message, vacation_cover_for

SLUG_BY_NAME={" ".join(name.split()).casefold():slug for slug,(name,_country) in TEAM.items()}


def authenticate(token):
    expected=os.environ.get("RTC_SYNC_TOKEN","").strip()
    if not expected or len(expected)<32:
        raise AppError("RTC synchronization not configured.",503)
    if not isinstance(token,str) or not hmac.compare_digest(expected,token):
        raise AppError("Forbidden",403)


def allow_sheet(spreadsheet_id):
    allowed=os.environ.get("RTC_SPREADSHEET_ID","").strip()
    if not allowed:
        raise AppError("RTC_SPREADSHEET_ID is not configured.",503)
    if not isinstance(spreadsheet_id,str) or spreadsheet_id!=allowed:
        raise AppError("Spreadsheet not authorized.",403)


def create_from_row(payload):
    if not isinstance(payload,dict):
        raise AppError("Invalid RTC payload.")
    spreadsheet_id=payload.get("spreadsheetId")
    allow_sheet(spreadsheet_id)
    row_id=str(payload.get("rowId") or "")
    if not re.fullmatch(r"[A-Za-z0-9_-]{12,100}",row_id):
        raise AppError("Invalid row identifier.")
    agent=str(payload.get("agent") or "").strip()
    leader=" ".join(str(payload.get("teamLeader") or "").split())
    details=str(payload.get("details") or "").strip()
    if not agent or not leader or not details:
        raise AppError("Agent, Team Leader and task details are required.")
    if len(agent)>200 or len(leader)>200 or len(details)>4500:
        raise AppError("RTC row exceeds maximum length.")
    slug=SLUG_BY_NAME.get(leader.casefold())
    if not slug:
        raise AppError("Unknown Team Leader: check the name in column B.")
    leader_name,country=TEAM[slug]
    title=agent[:120]  # Task title is exactly the agent name from column A.
    description="Агент: "+agent+"\n\nЩо потрібно пропрацювати:\n"+details
    with db() as conn:
        with conn.cursor() as cur:
            # Serializes the same row across overlapping Apps Script runs.
            cur.execute("SELECT pg_advisory_xact_lock(hashtext(%s))",(spreadsheet_id+":"+row_id,))
            cur.execute("""SELECT task_id FROM rtc_task_links
                WHERE spreadsheet_id=%s AND row_id=%s""",(spreadsheet_id,row_id))
            existing=cur.fetchone()
            if existing:
                return {"taskId":existing["task_id"],"created":False}
            # Route RTC tasks to holiday cover, retaining the original agent/title.
            assigned_slug=vacation_cover_for(cur,slug)
            cur.execute("SELECT telegram_id FROM staff WHERE slug=%s",(assigned_slug,))
            staff=cur.fetchone()
            if not staff:
                raise AppError("Team Leader not configured in task manager.",422)
            due=datetime.now(timezone.utc)+timedelta(hours=24)
            cur.execute("""INSERT INTO tasks
                (title,description,direction,priority,due,created_by,owner)
                VALUES(%s,%s,%s,'normal',%s,0,'RTC Automation') RETURNING id""",
                (title,description,country,due))
            task_id=cur.fetchone()["id"]
            cur.execute("INSERT INTO assignments(task_id,slug) VALUES(%s,%s)",
                        (task_id,assigned_slug))
            cur.execute("""INSERT INTO rtc_task_links
                (spreadsheet_id,row_id,task_id,slug)
                VALUES(%s,%s,%s,%s)""",(spreadsheet_id,row_id,task_id,assigned_slug))
            event(cur,task_id,0,"RTC Automation","created",
                  "Task created by Google Sheets RTC synchronization"
                  + (f"; отпуск: {TEAM[slug][0]} → {TEAM[assigned_slug][0]}"
                     if assigned_slug!=slug else ""))
            if staff["telegram_id"]:
                queue_message(cur,task_id,staff["telegram_id"],"assigned",
                    "📋 Новая задача #"+str(task_id)+"\n"+title+
                    "\nДедлайн: "+due.astimezone(__import__('zoneinfo').ZoneInfo("Europe/Kyiv")).strftime("%d.%m.%Y %H:%M")+
                    " (Киев)\nОткрой TL Manager для деталей.")
    return {"taskId":task_id,"created":True}


def statuses(spreadsheet_id):
    allow_sheet(spreadsheet_id)
    with db() as conn:
        with conn.cursor() as cur:
            cur.execute("""SELECT l.row_id,l.task_id,a.status,t.deleted_at
                FROM rtc_task_links l
                JOIN tasks t ON t.id=l.task_id
                LEFT JOIN assignments a ON a.task_id=l.task_id AND a.slug=l.slug
                WHERE l.spreadsheet_id=%s ORDER BY l.created_at DESC""",(spreadsheet_id,))
            rows=cur.fetchall()
    return {"rows":[{
        "rowId":r["row_id"],"taskId":r["task_id"],
        "done":r["deleted_at"] is None and r["status"]=="done",
        "deleted":r["deleted_at"] is not None
    } for r in rows]}
