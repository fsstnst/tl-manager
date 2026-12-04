"""Database, authorization, tasks and Telegram notifications for TL Manager.

Requires Railway PostgreSQL DATABASE_URL and BOT_TOKEN. No fake production data.
"""
import os
import json
import hmac
import hashlib
import time
import threading
import logging
from datetime import datetime, timezone, timedelta, date
from zoneinfo import ZoneInfo
from urllib.parse import parse_qsl
from urllib.request import Request, urlopen
from urllib.error import HTTPError, URLError

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

LOG=logging.getLogger("tlmanager")
TEAM={
    "yantoxic": ("Yan Tsurkan","ua"),
    "meeplzc": ("Oleksandr Palii","ua"),
    "d_dzvinka": ("Dzvenymyra Dovhaliuk","ua"),
    "vl_ad_os": ("Vladyslav Zadorozhnyi","ua"),
    "e_koliesnikovgb": ("Eduard Koliesnikov","ua"),
    "namidik": ("Dmytro Trukhin","ua"),
    "nikgrkv": ("Mykyta Horkavchuk","pl"),
    "dmytro_kyryk": ("Dmytro Kyryk","pl"),
    "qwertyfix": ("Yuliia Zvenyhorodska","pl"),
}

class AppError(Exception):
    def __init__(self, message, code=400):
        super().__init__(message)
        self.code=code


def db():
    url=os.environ.get("DATABASE_URL","").strip()
    if not url:
        raise AppError("База данных пока не подключена. Добавь PostgreSQL и DATABASE_URL в Railway.",503)
    try:
        return psycopg.connect(url, row_factory=dict_row, connect_timeout=5)
    except psycopg.Error:
        LOG.exception("Database connection error")
        raise AppError("Не удалось подключиться к базе данных PostgreSQL.",503)


def init_schema():
    with db() as conn:
        with conn.cursor() as cur:
            cur.execute("""
            CREATE TABLE IF NOT EXISTS staff (
                slug TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                direction TEXT NOT NULL CHECK(direction IN ('ua','pl')),
                telegram_id BIGINT UNIQUE,
                chat_ready BOOLEAN NOT NULL DEFAULT FALSE,
                bound_at TIMESTAMPTZ
            );
            CREATE TABLE IF NOT EXISTS tasks (
                id BIGSERIAL PRIMARY KEY,
                title TEXT NOT NULL,
                description TEXT NOT NULL DEFAULT '',
                direction TEXT NOT NULL CHECK(direction IN ('ua','pl','all')),
                priority TEXT NOT NULL DEFAULT 'normal' CHECK(priority IN ('low','normal','high')),
                due TIMESTAMPTZ NOT NULL,
                created_by BIGINT NOT NULL,
                owner TEXT NOT NULL,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            );
            CREATE TABLE IF NOT EXISTS assignments (
                task_id BIGINT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
                slug TEXT NOT NULL REFERENCES staff(slug),
                status TEXT NOT NULL DEFAULT 'open' CHECK(status IN ('open','blocked','done')),
                note TEXT,
                completed_at TIMESTAMPTZ,
                updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                PRIMARY KEY(task_id,slug)
            );
            CREATE TABLE IF NOT EXISTS events (
                id BIGSERIAL PRIMARY KEY,
                task_id BIGINT REFERENCES tasks(id) ON DELETE CASCADE,
                actor BIGINT,
                actor_name TEXT NOT NULL,
                action TEXT NOT NULL,
                message TEXT NOT NULL,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            );
            CREATE TABLE IF NOT EXISTS notifications (
                id BIGSERIAL PRIMARY KEY,
                task_id BIGINT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
                recipient_id BIGINT NOT NULL,
                kind TEXT NOT NULL,
                body TEXT NOT NULL,
                attempts INT NOT NULL DEFAULT 0,
                next_attempt_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                sent_at TIMESTAMPTZ,
                UNIQUE(task_id,recipient_id,kind)
            );
            """)
            # Link each source row to exactly one task; row identifiers move
            # with hidden sheet column E when rows are sorted or inserted.
            cur.execute("""
              CREATE TABLE IF NOT EXISTS rtc_task_links (
                spreadsheet_id TEXT NOT NULL,
                row_id TEXT NOT NULL,
                task_id BIGINT NOT NULL UNIQUE REFERENCES tasks(id),
                slug TEXT NOT NULL REFERENCES staff(slug),
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                PRIMARY KEY(spreadsheet_id,row_id)
              )
            """)
            # Existing databases were created with the UA/PL-only task constraint.
            # Extend it in place, preserving tasks, assignments and audit history.
            cur.execute("ALTER TABLE tasks DROP CONSTRAINT IF EXISTS tasks_direction_check")
            cur.execute("""ALTER TABLE tasks ADD CONSTRAINT tasks_direction_check
                CHECK(direction IN ('ua','pl','all'))""")
            # Soft delete preserves tasks and historical TL status, while hiding them in live views.
            cur.execute("ALTER TABLE tasks ADD COLUMN IF NOT EXISTS deleted_at TIMESTAMPTZ")
            cur.execute("ALTER TABLE tasks ADD COLUMN IF NOT EXISTS deleted_by BIGINT")
            cur.execute("""
              CREATE TABLE IF NOT EXISTS task_audit (
                id BIGSERIAL PRIMARY KEY,
                task_id BIGINT NOT NULL REFERENCES tasks(id),
                admin_id BIGINT NOT NULL,
                admin_name TEXT NOT NULL,
                action TEXT NOT NULL CHECK(action IN ('edit','delete')),
                before_data JSONB NOT NULL,
                after_data JSONB,
                recorded_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
              )
            """)
            # Backward-compatible migrations: existing tasks and TL assignments are retained.
            cur.execute("ALTER TABLE assignments ADD COLUMN IF NOT EXISTS due_override TIMESTAMPTZ")
            cur.execute("ALTER TABLE assignments ADD COLUMN IF NOT EXISTS reminder_epoch INT NOT NULL DEFAULT 0")
            cur.execute("""
              CREATE TABLE IF NOT EXISTS extension_requests (
                id BIGSERIAL PRIMARY KEY,
                task_id BIGINT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
                slug TEXT NOT NULL REFERENCES staff(slug),
                requester_id BIGINT NOT NULL,
                reason TEXT NOT NULL,
                original_due TIMESTAMPTZ NOT NULL,
                proposed_due TIMESTAMPTZ NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending'
                    CHECK(status IN ('pending','approved','rejected','cancelled')),
                requested_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                decided_by BIGINT,
                decided_by_name TEXT,
                decided_at TIMESTAMPTZ
              )
            """)
            # A previous deployment may have created the table before 'cancelled'
            # was added to the allowed statuses. Keep existing requests and migrate safely.
            cur.execute("""ALTER TABLE extension_requests
                DROP CONSTRAINT IF EXISTS extension_requests_status_check""")
            cur.execute("""ALTER TABLE extension_requests
                ADD CONSTRAINT extension_requests_status_check
                CHECK(status IN ('pending','approved','rejected','cancelled'))""")
            cur.execute("""
              CREATE UNIQUE INDEX IF NOT EXISTS one_pending_extension_per_assignee
              ON extension_requests(task_id, slug) WHERE status='pending'
            """)
            cur.execute("""
              CREATE TABLE IF NOT EXISTS vacations (
                id BIGSERIAL PRIMARY KEY,
                tl_slug TEXT NOT NULL REFERENCES staff(slug) DEFERRABLE INITIALLY DEFERRED,
                substitute_slug TEXT NOT NULL REFERENCES staff(slug) DEFERRABLE INITIALLY DEFERRED,
                start_date DATE NOT NULL,
                end_date DATE NOT NULL,
                created_by BIGINT NOT NULL,
                created_by_name TEXT NOT NULL,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                applied_at TIMESTAMPTZ,
                cancelled_at TIMESTAMPTZ,
                CHECK(start_date <= end_date),
                CHECK(tl_slug <> substitute_slug)
              )
            """)
            cur.execute("""CREATE INDEX IF NOT EXISTS vacations_current_idx
                ON vacations(tl_slug,start_date,end_date) WHERE cancelled_at IS NULL""")
            for slug,(name,direction) in TEAM.items():
                cur.execute("""INSERT INTO staff(slug,name,direction) VALUES(%s,%s,%s)
                    ON CONFLICT(slug) DO UPDATE SET name=EXCLUDED.name,direction=EXCLUDED.direction""",
                            (slug,name,direction))
    LOG.info("Database schema ready, 9 TLs seeded")


def verify_init_data(raw):
    token=os.environ.get("BOT_TOKEN","").strip()
    if not token:
        raise AppError("BOT_TOKEN не настроен в Railway.",503)
    if not isinstance(raw,str) or not raw or len(raw)>16384:
        raise AppError("Открой Mini App через кнопку Telegram-бота.",401)
    try:
        pairs=dict(parse_qsl(raw,keep_blank_values=True,strict_parsing=False))
        supplied=pairs.pop("hash","")
        issued=int(pairs.get("auth_date","0"))
        if issued>time.time()+60 or time.time()-issued>86400:
            raise AppError("Сессия Telegram истекла. Закрой и открой Mini App заново.",401)
        check="\n".join(f"{k}={v}" for k,v in sorted(pairs.items()))
        secret=hmac.new(b"WebAppData",token.encode(),hashlib.sha256).digest()
        expected=hmac.new(secret,check.encode(),hashlib.sha256).hexdigest()
        if len(supplied)!=64 or not hmac.compare_digest(supplied,expected):
            raise AppError("Telegram не подтвердил подпись. Открой Mini App заново.",401)
        user=json.loads(pairs["user"])
        if type(user.get("id")) is not int or user["id"]<=0:
            raise ValueError("Invalid user")
        return user
    except AppError:
        raise
    except (KeyError,ValueError,TypeError,OverflowError):
        raise AppError("Некорректные данные входа Telegram.",401)


def admin_ids():
    return {int(s.strip()) for s in os.environ.get("ADMIN_TELEGRAM_IDS","").split(",")
            if s.strip().isdigit() and int(s.strip())>0}


def resolve_identity(user, conn):
    uid=int(user["id"])
    if uid in admin_ids():
        return {"role":"admin","telegram_id":uid,
                "name":user.get("first_name") or "Руководитель","direction":"all"}
    username=str(user.get("username") or "").strip().lstrip("@").casefold()
    with conn.cursor() as cur:
        # Already bound ID always wins over a mutable Telegram username.
        cur.execute("SELECT * FROM staff WHERE telegram_id=%s",(uid,))
        row=cur.fetchone()
        if row:
            return {"role":"tl","telegram_id":uid,"name":row["name"],
                    "direction":row["direction"],"username":"@"+row["slug"]}
        if username in TEAM:
            # First verified sign-in reserves this TL identity against later username changes.
            cur.execute("""UPDATE staff SET telegram_id=%s,bound_at=NOW()
                        WHERE slug=%s AND telegram_id IS NULL RETURNING *""",(uid,username))
            row=cur.fetchone()
            if row:
                return {"role":"tl","telegram_id":uid,"name":row["name"],
                        "direction":row["direction"],"username":"@"+row["slug"]}
    return {"role":"pending","telegram_id":uid,"name":user.get("first_name") or "Пользователь"}


def session(raw):
    user=verify_init_data(raw)
    with db() as conn:
        return resolve_identity(user,conn)


def require_identity(raw, role=None):
    ident=session(raw)
    if ident["role"]=="pending":
        raise AppError("Доступ не выдан для этого Telegram ID.",403)
    if role and ident["role"]!=role:
        raise AppError("Недостаточно прав.",403)
    return ident


def event(cur, task_id, actor, actor_name, action, message):
    cur.execute("""INSERT INTO events(task_id,actor,actor_name,action,message)
                VALUES(%s,%s,%s,%s,%s)""",(task_id,actor,actor_name,action,message))


def queue_message(cur, taskid, uid, kind, message):
    cur.execute("""INSERT INTO notifications(task_id,recipient_id,kind,body)
                VALUES(%s,%s,%s,%s) ON CONFLICT DO NOTHING""",
                (taskid,int(uid),kind,message))


def task_payload(rows):
    tasks={}
    for row in rows:
        tid=row["id"]
        if tid not in tasks:
            tasks[tid]={
                "id":tid,"title":row["title"],"description":row["description"],
                "direction":row["direction"],"priority":row["priority"],
                "due":row["due"].isoformat(),"repeat":"none",
                "owner":row["owner"],"created":row["created_at"].isoformat(),
                "assignments":[]
            }
        if row["slug"]:
            assignment_due=row["due_override"] or row["due"]
            tasks[tid]["assignments"].append({
                "name":row["staff_name"],"status":row["status"],
                "note":row["note"],"completedAt":row["completed_at"].isoformat()
                    if row["completed_at"] else None,
                "due":assignment_due.isoformat(),
                "extension":({
                    "id":row["request_id"],
                    "proposedDue":row["proposed_due"].isoformat(),
                    "reason":row["request_reason"],
                    "status":"pending"
                } if row["request_id"] is not None else None)
            })
    return list(tasks.values())


def bootstrap(raw):
    ident=require_identity(raw)
    with db() as conn:
        with conn.cursor() as cur:
            query="""SELECT t.*,a.slug,a.status,a.note,a.completed_at,a.due_override,
                   s.name AS staff_name,x.id AS request_id,x.proposed_due,
                   x.reason AS request_reason
              FROM tasks t JOIN assignments a ON a.task_id=t.id
              JOIN staff s ON s.slug=a.slug
              LEFT JOIN LATERAL (
                SELECT e.id,e.proposed_due,e.reason
                FROM extension_requests e
                WHERE e.task_id=t.id AND e.slug=a.slug AND e.status='pending'
                ORDER BY e.id DESC LIMIT 1
              ) x ON TRUE
              WHERE t.deleted_at IS NULL"""
            args=[]
            if ident["role"]=="tl":
                # TL receives ONLY their own assignment (even in a shared task).
                query+=" AND s.telegram_id=%s"
                args.append(ident["telegram_id"])
            query+=" ORDER BY t.created_at DESC,t.id DESC,a.slug"
            cur.execute(query,args)
            rows=cur.fetchall()
            if ident["role"]=="admin":
                cur.execute("""SELECT action,message,actor_name,created_at
                    FROM events ORDER BY id DESC LIMIT 40""")
            else:
                cur.execute("""SELECT e.action,e.message,e.actor_name,e.created_at
                    FROM events e JOIN assignments a ON e.task_id=a.task_id
                    JOIN staff s ON a.slug=s.slug
                    WHERE s.telegram_id=%s AND (e.actor=%s OR e.action='created')
                    ORDER BY e.id DESC LIMIT 25""",
                    (ident["telegram_id"],ident["telegram_id"]))
            events=[{"action":r["action"],"message":r["message"],
                     "actor_name":r["actor_name"],"created":r["created_at"].isoformat()}
                    for r in cur.fetchall()]
            requests=[]
            if ident["role"]=="admin":
                cur.execute("""SELECT e.id,e.task_id,t.title,s.name AS staff_name,
                    e.reason,e.proposed_due,e.requested_at,
                    COALESCE(a.due_override,t.due) AS current_due,
                    t.direction,s.direction AS staff_direction
                    FROM extension_requests e
                    JOIN tasks t ON t.id=e.task_id
                    JOIN assignments a ON a.task_id=e.task_id AND a.slug=e.slug
                    JOIN staff s ON s.slug=e.slug
                    WHERE e.status='pending' AND t.deleted_at IS NULL
                    ORDER BY e.requested_at ASC,e.id ASC""")
                requests=[{"id":r["id"],"taskId":r["task_id"],"taskTitle":r["title"],
                           "staffName":r["staff_name"],"reason":r["reason"],
                           "proposedDue":r["proposed_due"].isoformat(),
                           "currentDue":r["current_due"].isoformat(),
                           "requestedAt":r["requested_at"].isoformat(),
                           "direction":r["direction"],
                           "staffDirection":r["staff_direction"]} for r in cur.fetchall()]
            if ident["role"]=="tl":
                cur.execute("SELECT chat_ready FROM staff WHERE telegram_id=%s",
                            (ident["telegram_id"],))
                ready=bool((cur.fetchone() or {}).get("chat_ready"))
            else:
                ready=None
    leave=vacation_records(raw)["vacations"]
    return {"tasks":task_payload(rows),"events":events,"identity":ident,
            "pending_extensions":requests,"bot_notifications_enabled":ready,
            "vacations":leave}


def vacation_cover_for(cur, slug):
    """Return today's actual assignee (Europe/Kyiv); no duplicate assignment."""
    cur.execute("""SELECT substitute_slug FROM vacations
        WHERE tl_slug=%s AND cancelled_at IS NULL
          AND start_date <= (NOW() AT TIME ZONE 'Europe/Kyiv')::date
          AND end_date >= (NOW() AT TIME ZONE 'Europe/Kyiv')::date
        ORDER BY id DESC LIMIT 1""",(slug,))
    row=cur.fetchone()
    return row["substitute_slug"] if row else slug


def apply_vacation(cur, vacation):
    """Transfer only unfinished assignments; keep the same task id and deadline."""
    origin,cover=vacation["tl_slug"],vacation["substitute_slug"]
    cur.execute("""SELECT a.task_id,t.title,s.telegram_id AS old_telegram_id
        FROM assignments a
        JOIN tasks t ON t.id=a.task_id
        JOIN staff s ON s.slug=a.slug
        WHERE a.slug=%s AND a.status!='done' AND t.deleted_at IS NULL
        FOR UPDATE OF a""",(origin,))
    outgoing=cur.fetchall()
    cur.execute("SELECT telegram_id FROM staff WHERE slug=%s",(cover,))
    replacement=cur.fetchone()
    if not replacement:
        raise AppError("Заменяющий TL не найден.",422)
    count=0
    for item in outgoing:
        tid=item["task_id"]
        # Existing shared tasks must never create a duplicate assignee row.
        cur.execute("""SELECT 1 FROM assignments
            WHERE task_id=%s AND slug=%s""",(tid,cover))
        already=cur.fetchone() is not None
        cur.execute("""UPDATE extension_requests SET status='cancelled',
            decided_at=NOW() WHERE task_id=%s AND slug=%s AND status='pending'""",
            (tid,origin))
        if already:
            cur.execute("DELETE FROM assignments WHERE task_id=%s AND slug=%s",(tid,origin))
        else:
            cur.execute("""UPDATE assignments SET slug=%s,
                reminder_epoch=reminder_epoch+1,updated_at=NOW()
                WHERE task_id=%s AND slug=%s""",(cover,tid,origin))
        # Critical: Google Sheets D checkbox follows the CURRENT assignee.
        cur.execute("""UPDATE rtc_task_links SET slug=%s
            WHERE task_id=%s AND slug=%s""",(cover,tid,origin))
        if item["old_telegram_id"]:
            cur.execute("""DELETE FROM notifications WHERE task_id=%s
                AND recipient_id=%s AND sent_at IS NULL""",
                (tid,item["old_telegram_id"]))
        if replacement["telegram_id"] and not already:
            queue_message(cur,tid,replacement["telegram_id"],
                f"vacation_transfer_{vacation['id']}_{tid}",
                f"🏖 Подмена на время отпуска: задача #{tid}\n"
                f"{item['title']}\n"
                f"Вместо {TEAM[origin][0]} теперь отвечаешь ты. "
                "Дедлайн не изменён. Открой TL Manager.")
        event(cur,tid,vacation["created_by"],vacation["created_by_name"],
              "vacation_transfer",
              f"Задача #{tid} передана: {TEAM[origin][0]} → {TEAM[cover][0]} "
              "(отпуск, без дублирования).")
        count+=1
    cur.execute("UPDATE vacations SET applied_at=NOW() WHERE id=%s",(vacation["id"],))
    event(cur,None,vacation["created_by"],vacation["created_by_name"],
          "vacation_started",
          f"Отпуск {TEAM[origin][0]}: {vacation['start_date']} — "
          f"{vacation['end_date']}, замена {TEAM[cover][0]}; "
          f"передано задач: {count}.")
    return count


def apply_due_vacations():
    """Worker activates future leave even if nobody opens Mini App."""
    with db() as conn:
        with conn.cursor() as cur:
            cur.execute("""SELECT * FROM vacations
                WHERE cancelled_at IS NULL AND applied_at IS NULL
                  AND start_date <= (NOW() AT TIME ZONE 'Europe/Kyiv')::date
                  AND end_date >= (NOW() AT TIME ZONE 'Europe/Kyiv')::date
                ORDER BY start_date,id FOR UPDATE SKIP LOCKED""")
            vacations=cur.fetchall()
            for vacation in vacations:
                apply_vacation(cur,vacation)


def vacation_records(raw):
    identity=require_identity(raw)
    current=datetime.now(ZoneInfo("Europe/Kyiv")).date()
    own_slug=next((s for s,(n,_) in TEAM.items() if n==identity["name"]),None)
    with db() as conn:
        with conn.cursor() as cur:
            cur.execute("""SELECT * FROM vacations ORDER BY start_date DESC,id DESC LIMIT 250""")
            records=cur.fetchall()
    result=[]
    for v in records:
        if identity["role"]!="admin" and own_slug not in (v["tl_slug"],v["substitute_slug"]):
            continue
        status=("cancelled" if v["cancelled_at"] else
                "finished" if v["end_date"]<current else
                "scheduled" if v["start_date"]>current else "active")
        result.append({
            "id":v["id"],"tlSlug":v["tl_slug"],"tlName":TEAM[v["tl_slug"]][0],
            "substituteSlug":v["substitute_slug"],
            "substituteName":TEAM[v["substitute_slug"]][0],
            "startDate":v["start_date"].isoformat(),
            "endDate":v["end_date"].isoformat(),
            "status":status,"applied":v["applied_at"] is not None,
            "createdBy":v["created_by_name"]
        })
    return {"vacations":result}


def create_vacation(raw,payload):
    ident=require_identity(raw)
    if not isinstance(payload,dict):
        raise AppError("Некорректные данные отпуска.")
    origin=str(payload.get("tlSlug") or "").strip().casefold()
    cover=str(payload.get("substituteSlug") or "").strip().casefold()
    if origin not in TEAM or cover not in TEAM:
        raise AppError("Выбери TL и заменяющего из списка.")
    if origin==cover:
        raise AppError("Нельзя выбрать себя в качестве замены.")
    if TEAM[origin][1]!=TEAM[cover][1]:
        raise AppError("Заменяющий должен работать в том же направлении (UA/PL).")
    if ident["role"]!="admin" and TEAM[origin][0]!=ident["name"]:
        raise AppError("TL может оформить только свой отпуск.",403)
    try:
        start=date.fromisoformat(str(payload.get("startDate") or ""))
        end=date.fromisoformat(str(payload.get("endDate") or ""))
    except ValueError:
        raise AppError("Укажи корректные даты начала и окончания.")
    today=datetime.now(ZoneInfo("Europe/Kyiv")).date()
    if end<start or (end-start).days>180:
        raise AppError("Период отпуска: не более 181 календарного дня.")
    if end<today or start<today-timedelta(days=180) or start>today+timedelta(days=730):
        raise AppError("Нельзя назначить полностью прошедший отпуск или слишком далёкие даты.")
    with db() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT pg_advisory_xact_lock(hashtext('tl_vacations'))")
            # A TL cannot be on leave AND cover someone else over the same dates.
            cur.execute("""SELECT id FROM vacations WHERE cancelled_at IS NULL
                AND start_date<=%s AND end_date>=%s
                AND (tl_slug=ANY(%s) OR substitute_slug=%s)
                LIMIT 1""",(end,start,[origin,cover],origin))
            if cur.fetchone():
                raise AppError("Даты пересекаются с отпуском или замещением. Проверь расписание.",409)
            cur.execute("""INSERT INTO vacations(
                tl_slug,substitute_slug,start_date,end_date,created_by,created_by_name)
                VALUES(%s,%s,%s,%s,%s,%s) RETURNING *""",
                (origin,cover,start,end,ident["telegram_id"],ident["name"]))
            vacation=cur.fetchone()
            transferred=apply_vacation(cur,vacation) if start<=today<=end else 0
            if start>today:
                event(cur,None,ident["telegram_id"],ident["name"],"vacation_scheduled",
                      f"Запланирован отпуск {TEAM[origin][0]}: {start} — {end}, "
                      f"замена {TEAM[cover][0]}.")
    return {"ok":True,"id":vacation["id"],"transferred":transferred}


def cancel_vacation(raw,vacation_id):
    ident=require_identity(raw)
    with db() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT pg_advisory_xact_lock(hashtext('tl_vacations'))")
            cur.execute("SELECT * FROM vacations WHERE id=%s FOR UPDATE",(vacation_id,))
            v=cur.fetchone()
            if not v:
                raise AppError("Отпуск не найден.",404)
            if ident["role"]!="admin" and ident["name"]!=TEAM[v["tl_slug"]][0]:
                raise AppError("Нельзя отменить чужой отпуск.",403)
            if v["cancelled_at"]:
                raise AppError("Отпуск уже отменён.",409)
            cur.execute("UPDATE vacations SET cancelled_at=NOW() WHERE id=%s",(vacation_id,))
            event(cur,None,ident["telegram_id"],ident["name"],"vacation_cancelled",
                  f"Отменён отпуск {TEAM[v['tl_slug']][0]}: {v['start_date']} — "
                  f"{v['end_date']}. Уже переданные задачи остаются у заменяющего.")
    return {"ok":True,"id":vacation_id}


def create_task(raw, payload):
    ident=require_identity(raw,"admin")
    if not isinstance(payload,dict):
        raise AppError("Неверные данные задачи.")
    title=str(payload.get("title") or "").strip()
    desc=str(payload.get("description") or "").strip()
    direction=payload.get("direction")
    priority=payload.get("priority","normal")
    assignees=payload.get("assignees")
    due_text=payload.get("due")
    if not 1<=len(title)<=120 or len(desc)>5000:
        raise AppError("Название задачи: 1–120 символов; описание — до 5000.")
    if direction not in ("ua","pl","all") or priority not in ("low","normal","high"):
        raise AppError("Неверное направление или приоритет.")
    if not isinstance(assignees,list) or not 1<=len(assignees)<=9 or len(assignees)!=len(set(map(str,assignees))):
        raise AppError("Выбери одного или нескольких TL.")
    try:
        due=datetime.fromisoformat(str(due_text).replace("Z","+00:00"))
        if due.tzinfo is None: raise ValueError("Timezone required")
    except (ValueError,TypeError):
        raise AppError("Дедлайн должен содержать дату и часовой пояс.")
    if due<=datetime.now(timezone.utc):
        raise AppError("Дедлайн должен быть в будущем.")
    if due>datetime.now(timezone.utc)+timedelta(days=365*2):
        raise AppError("Дедлайн слишком далеко.")
    names=list(assignees)
    with db() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT slug,name,direction,telegram_id FROM staff WHERE name=ANY(%s)",(names,))
            people=cur.fetchall()
            if len(people)!=len(names) or (
                    direction!="all" and any(p["direction"]!=direction for p in people)):
                raise AppError("Все исполнители должны принадлежать выбранному направлению.")
            # Replace vacationing assignees before inserting (no duplicate tasks).
            actual_slugs=list({vacation_cover_for(cur,p["slug"]) for p in people})
            cur.execute("""SELECT slug,name,direction,telegram_id FROM staff
                WHERE slug=ANY(%s)""",(actual_slugs,))
            people=cur.fetchall()
            cur.execute("""INSERT INTO tasks(title,description,direction,priority,due,created_by,owner)
                VALUES(%s,%s,%s,%s,%s,%s,%s) RETURNING id""",
                (title,desc,direction,priority,due,ident["telegram_id"],ident["name"]))
            tid=cur.fetchone()["id"]
            for p in people:
                cur.execute("INSERT INTO assignments(task_id,slug) VALUES(%s,%s)",(tid,p["slug"]))
                if p["telegram_id"]:
                    queue_message(cur,tid,p["telegram_id"],"assigned",
                        f"📋 Новая задача #{tid}\n{title}\nДедлайн: {due.astimezone(ZoneInfo('Europe/Kyiv')).strftime('%d.%m.%Y %H:%M')} (Киев)\nОткрой TL Manager для деталей.")
            event(cur,tid,ident["telegram_id"],ident["name"],"created",f"Создана задача #{tid}: {title}")
    return {"id":tid}


def parse_extension_due(proposed, current_due):
    try:
        value=datetime.fromisoformat(str(proposed).replace("Z","+00:00"))
        if value.tzinfo is None:
            raise ValueError("Missing time zone")
    except (ValueError,TypeError,OverflowError):
        raise AppError("Укажи корректную новую дату и время дедлайна.")
    now=datetime.now(timezone.utc)
    if value<=now:
        raise AppError("Новая дата должна быть в будущем.")
    if value<=current_due:
        raise AppError("Предложенный срок должен быть позже текущего дедлайна.")
    if value>now+timedelta(days=730):
        raise AppError("Предложенный срок слишком далеко.")
    return value


def monthly_bonus_report(raw, month, direction="all"):
    """Manager-only monthly scorecard.

    Cohort: assignments whose effective deadline belongs to the month (Kyiv).
    Completion: finished by the *end of that month*, measured using completed_at,
    rather than the current mutable status alone.
    On-time: completed_at <= assignee's effective deadline.
    Primary bonus KPI: assignments completed on or before the approved deadline.
    No payout calculations: thresholds and coefficients are HR decisions.
    """
    identity=require_identity(raw,"admin")
    if direction not in ("all","ua","pl"):
        raise AppError("Неизвестное направление.")
    if not isinstance(month,str) or not (
            len(month)==7 and month[4]=="-" and month[:4].isdigit()
            and month[5:].isdigit()):
        raise AppError("Месяц должен быть в формате YYYY-MM.")
    year,number=map(int,month.split("-"))
    if not 2026<=year<=2035 or not 1<=number<=12:
        raise AppError("Месяц отчёта вне допустимого периода.")
    tz=ZoneInfo("Europe/Kyiv")
    period_start=datetime(year,number,1,tzinfo=tz)
    period_end=(datetime(year+1,1,1,tzinfo=tz)
        if number==12 else datetime(year,number+1,1,tzinfo=tz))
    now=datetime.now(timezone.utc)
    cutoff=min(now,period_end.astimezone(timezone.utc))
    provisional=now<period_end.astimezone(timezone.utc)
    report_rows={slug:{
        "slug":slug,"name":name,"direction":country,
        "assigned":0,"completed":0,"on_time":0,"completed_late":0,
        "pending":0,"overdue":0,"completed_after_month":0
    } for slug,(name,country) in TEAM.items() if direction in ("all",country)}
    with db() as conn:
        with conn.cursor() as cur:
            cur.execute("""SELECT a.slug,a.status,a.completed_at,
                      COALESCE(a.due_override,t.due) AS effective_due
                      FROM assignments a
                      JOIN tasks t ON t.id=a.task_id
                      WHERE t.deleted_at IS NULL""")
            for assignment in cur.fetchall():
                data=report_rows.get(assignment["slug"])
                if data is None:
                    continue
                deadline=assignment["effective_due"]
                if not period_start<=deadline.astimezone(tz)<period_end:
                    continue
                data["assigned"]+=1
                completed=assignment["completed_at"]
                if completed and completed<=cutoff:
                    data["completed"]+=1
                    if completed<=deadline:
                        data["on_time"]+=1
                    else:
                        data["completed_late"]+=1
                else:
                    data["pending"]+=1
                    if completed and completed>period_end.astimezone(timezone.utc):
                        data["completed_after_month"]+=1
                    if deadline<=cutoff:
                        data["overdue"]+=1
    people=[]
    totals={name:0 for name in ("assigned","completed","on_time","completed_late",
                                "pending","overdue","completed_after_month")}
    for person in report_rows.values():
        count=person["assigned"]
        person["completion_pct"]=round(person["completed"]*100/count,1) if count else None
        person["on_time_pct"]=round(person["on_time"]*100/count,1) if count else None
        person["bonus_pct"]=person["on_time_pct"]
        for field in totals:
            totals[field]+=person[field]
        people.append(person)
    count=totals["assigned"]
    totals["completion_pct"]=round(totals["completed"]*100/count,1) if count else None
    totals["on_time_pct"]=round(totals["on_time"]*100/count,1) if count else None
    totals["bonus_pct"]=totals["on_time_pct"]
    return {
      "month":month,"direction":direction,
      "period_start":period_start.isoformat(),"period_end":period_end.isoformat(),
      "as_of":now.isoformat(),"provisional":provisional,
      "basis":"effective_deadline_month_kyiv",
      "completion_rule":"completed_by_month_end",
      "bonus_kpi":"on_time_pct",
      "bonus_rule":"completed_by_approved_deadline_divided_by_assigned",
      "people":people,"totals":totals
    }


def admin_task_snapshot(cur, task):
    cur.execute("""SELECT a.slug,s.name,a.status,a.note,a.completed_at,
                  a.due_override,a.reminder_epoch,s.telegram_id
                  FROM assignments a JOIN staff s ON s.slug=a.slug
                  WHERE a.task_id=%s ORDER BY a.slug""",(task["id"],))
    people=cur.fetchall()
    return {
        "id":task["id"],"title":task["title"],"description":task["description"],
        "direction":task["direction"],"priority":task["priority"],
        "due":task["due"].isoformat(),
        "assignments":[{
            "slug":x["slug"],"name":x["name"],"status":x["status"],
            "note":x["note"],"completed_at":x["completed_at"].isoformat() if x["completed_at"] else None,
            "due_override":x["due_override"].isoformat() if x["due_override"] else None,
            "reminder_epoch":x["reminder_epoch"],
        } for x in people]
    },people


def edit_task(raw, taskid, payload):
    """Managers may correct task fields and assignees within its chosen scope.

    A shared 'all' task can include TLs from both countries. Unchanged assignees
    retain their progress; the task scope remains fixed to preserve audit history.
    """
    identity=require_identity(raw,"admin")
    if not isinstance(payload,dict):
        raise AppError("Некорректные данные задачи.")
    title=str(payload.get("title") or "").strip()
    description=str(payload.get("description") or "").strip()
    direction=payload.get("direction")
    priority=payload.get("priority")
    due_str=payload.get("due")
    names=payload.get("assignees")
    if not 1<=len(title)<=120 or len(description)>5000:
        raise AppError("Название: 1–120 символов, описание — до 5000.")
    if priority not in ("low","normal","high"):
        raise AppError("Неверный приоритет.")
    if not isinstance(names,list) or not 1<=len(names)<=9:
        raise AppError("Выбери хотя бы одного исполнителя.")
    if not all(isinstance(x,str) for x in names) or len(set(names))!=len(names):
        raise AppError("В списке исполнителей есть повторения.")
    try:
        due=datetime.fromisoformat(str(due_str).replace("Z","+00:00"))
        if due.tzinfo is None: raise ValueError("Time zone missing")
    except (ValueError,TypeError):
        raise AppError("Укажи корректный дедлайн с часовым поясом.")
    with db() as conn:
        with conn.cursor() as cur:
            cur.execute("""SELECT id,title,description,direction,priority,due
              FROM tasks WHERE id=%s AND deleted_at IS NULL FOR UPDATE""",(taskid,))
            old=cur.fetchone()
            if not old:
                raise AppError("Задача не найдена или уже удалена.",404)
            if direction!=old["direction"]:
                raise AppError("Направление существующей задачи менять нельзя. Создай новую задачу для другого направления.")
            due_changed=due!=old["due"]
            if due_changed and (due<=datetime.now(timezone.utc)
                or due>datetime.now(timezone.utc)+timedelta(days=730)):
                raise AppError("Новый дедлайн должен быть в будущем (не далее 2 лет).")
            cur.execute("""SELECT slug,name,direction,telegram_id
                      FROM staff WHERE name=ANY(%s)""",(names,))
            people=cur.fetchall()
            if (len(people)!=len(names)
                or (old["direction"]!="all"
                    and any(p["direction"]!=old["direction"] for p in people))):
                raise AppError("Все TL должны принадлежать исходному направлению.")
            # Editing a task cannot assign it back to a TL currently on leave.
            actual_slugs=list({vacation_cover_for(cur,p["slug"]) for p in people})
            cur.execute("""SELECT slug,name,direction,telegram_id FROM staff
                WHERE slug=ANY(%s)""",(actual_slugs,))
            people=cur.fetchall()
            before, old_people=admin_task_snapshot(cur,old)
            old_slugs={p["slug"] for p in old_people}
            wanted_slugs={p["slug"] for p in people}
            removed=old_slugs-wanted_slugs
            added=wanted_slugs-old_slugs
            changed=(title!=old["title"] or description!=old["description"]
                or priority!=old["priority"] or due_changed or bool(removed or added))
            if not changed:
                return {"ok":True,"unchanged":True}
            cur.execute("""UPDATE tasks SET title=%s,description=%s,priority=%s,due=%s
                      WHERE id=%s""",
                      (title,description,priority,due,taskid))
            if removed:
                cur.execute("""UPDATE extension_requests SET status='cancelled',decided_at=NOW()
                      WHERE task_id=%s AND slug=ANY(%s) AND status='pending'""",
                      (taskid,list(removed)))
                # Prevent old task messages from being delivered to removed TLs.
                old_recips=[p["telegram_id"] for p in old_people
                            if p["slug"] in removed and p["telegram_id"]]
                if old_recips:
                    cur.execute("""DELETE FROM notifications
                          WHERE task_id=%s AND recipient_id=ANY(%s) AND sent_at IS NULL""",
                          (taskid,old_recips))
                cur.execute("""DELETE FROM assignments
                      WHERE task_id=%s AND slug=ANY(%s)""",(taskid,list(removed)))
            if added:
                for p in people:
                    if p["slug"] in added:
                        cur.execute("""INSERT INTO assignments(task_id,slug)
                                      VALUES(%s,%s)""",(taskid,p["slug"]))
            if due_changed:
                # Preserve per-TL manager-approved extensions, but reset pending
                # requests because the task's base deadline has changed.
                cur.execute("""UPDATE extension_requests
                     SET status='cancelled',decided_at=NOW()
                     WHERE task_id=%s AND status='pending'""",(taskid,))
            # Cancel stale messages/reminders, then requeue with the new data.
            cur.execute("""UPDATE assignments
                   SET reminder_epoch=reminder_epoch+1,updated_at=NOW()
                   WHERE task_id=%s AND status!='done'""",(taskid,))
            cur.execute("""DELETE FROM notifications WHERE task_id=%s
                      AND sent_at IS NULL""",(taskid,))
            cur.execute("""SELECT s.telegram_id,s.name,a.status,
                      COALESCE(a.due_override,t.due) AS effective_due
                      FROM assignments a JOIN staff s ON s.slug=a.slug
                      JOIN tasks t ON t.id=a.task_id WHERE a.task_id=%s""",(taskid,))
            for person in cur.fetchall():
                if person["telegram_id"]:
                    when=person["effective_due"].astimezone(ZoneInfo("Europe/Kyiv")).strftime("%d.%m.%Y %H:%M")
                    queue_message(cur,taskid,person["telegram_id"],
                                  f"edited_{time.time_ns()}",
                                  f"📝 Задача #{taskid} обновлена\n{title}\nДедлайн: {when} (Киев)\n"
                                  "Проверь детали в TL Manager.")
            for person in old_people:
                if person["slug"] in removed and person["telegram_id"]:
                    queue_message(cur,taskid,person["telegram_id"],
                                  f"unassigned_{time.time_ns()}",
                                  f"ℹ️ Ты снят(а) с задачи #{taskid}: {old['title']}. "
                                  "Она больше не отображается в твоём кабинете.")
            cur.execute("""SELECT id,title,description,direction,priority,due
                FROM tasks WHERE id=%s""",(taskid,))
            now_row=cur.fetchone()
            after,_=admin_task_snapshot(cur,now_row)
            cur.execute("""INSERT INTO task_audit
                     (task_id,admin_id,admin_name,action,before_data,after_data)
                     VALUES(%s,%s,%s,'edit',%s,%s)""",
                     (taskid,identity["telegram_id"],identity["name"],
                      Jsonb(before),Jsonb(after)))
            event(cur,taskid,identity["telegram_id"],identity["name"],"edited",
                  f"{identity['name']} отредактировал(а) задачу #{taskid}: {title}")
    return {"ok":True,"id":taskid}


def delete_task(raw,taskid):
    """Soft-delete with audit, Telegram cancellation, and optional removal notice."""
    identity=require_identity(raw,"admin")
    with db() as conn:
        with conn.cursor() as cur:
            cur.execute("""SELECT id,title,description,direction,priority,due
                FROM tasks WHERE id=%s AND deleted_at IS NULL FOR UPDATE""",(taskid,))
            task=cur.fetchone()
            if not task:
                raise AppError("Задача не найдена или уже удалена.",404)
            before,people=admin_task_snapshot(cur,task)
            cur.execute("""UPDATE tasks SET deleted_at=NOW(),deleted_by=%s
                        WHERE id=%s""",(identity["telegram_id"],taskid))
            cur.execute("""UPDATE extension_requests
                        SET status='cancelled',decided_at=NOW()
                        WHERE task_id=%s AND status='pending'""",(taskid,))
            cur.execute("DELETE FROM notifications WHERE task_id=%s AND sent_at IS NULL",(taskid,))
            for person in people:
                if person["telegram_id"]:
                    queue_message(cur,taskid,person["telegram_id"],
                                  f"deleted_{time.time_ns()}",
                                  f"🗑 Задача #{taskid} отменена руководителем: "
                                  f"{task['title']}\nВыполнять её больше не нужно.")
            cur.execute("""INSERT INTO task_audit
                     (task_id,admin_id,admin_name,action,before_data,after_data)
                     VALUES(%s,%s,%s,'delete',%s,%s)""",
                     (taskid,identity["telegram_id"],identity["name"],
                      Jsonb(before),Jsonb({"deleted":True})))
            event(cur,taskid,identity["telegram_id"],identity["name"],"deleted",
                  f"{identity['name']} удалил(а) задачу #{taskid}: {task['title']}")
    return {"ok":True,"id":taskid}


def change_assignment(raw,taskid,action,note="",proposed_due=None):
    ident=require_identity(raw,"tl")
    if action not in ("complete","problem"):
        raise AppError("Неизвестная операция.")
    if proposed_due is not None and action!="problem":
        raise AppError("Перенос дедлайна можно запросить только вместе с описанием проблемы.")
    note=str(note or "").strip()
    if action=="problem" and not 1<=len(note)<=2000:
        raise AppError("Опиши проблему (до 2000 символов).")
    with db() as conn:
        with conn.cursor() as cur:
            cur.execute("""SELECT t.id,t.title,t.due,a.slug,a.status,s.name,
                    COALESCE(a.due_override,t.due) AS effective_due
                    FROM tasks t JOIN assignments a ON a.task_id=t.id
                    JOIN staff s ON s.slug=a.slug
                    WHERE t.id=%s AND s.telegram_id=%s
                      AND t.deleted_at IS NULL FOR UPDATE OF a""",
                    (taskid,ident["telegram_id"]))
            row=cur.fetchone()
            if not row:
                raise AppError("Задача не найдена или тебе не назначена.",404)
            if row["status"]=="done":
                raise AppError("Задача уже выполнена.")
            requested_date=None
            if proposed_due is not None:
                requested_date=parse_extension_due(proposed_due,row["effective_due"])
                cur.execute("""SELECT id FROM extension_requests
                    WHERE task_id=%s AND slug=%s AND status='pending'""",
                    (taskid,row["slug"]))
                if cur.fetchone():
                    raise AppError("Запрос на перенос уже ожидает решения руководителя.",409)
            new_status="done" if action=="complete" else "blocked"
            cur.execute("""UPDATE assignments SET status=%s,note=%s,completed_at=%s,
                        updated_at=NOW() WHERE task_id=%s AND slug=%s""",
                (new_status,None if action=="complete" else note,
                 datetime.now(timezone.utc) if action=="complete" else None,
                 taskid,row["slug"]))
            request_id=None
            if new_status=="done":
                # Finish closes any pending request for this TL and cancels future reminders.
                cur.execute("""UPDATE extension_requests
                    SET status='cancelled',decided_at=NOW()
                    WHERE task_id=%s AND slug=%s AND status='pending'""",
                    (taskid,row["slug"]))
                cur.execute("""DELETE FROM notifications WHERE task_id=%s
                    AND recipient_id=%s AND sent_at IS NULL
                    AND (kind LIKE %s OR kind LIKE %s)""",
                    (taskid,ident["telegram_id"],"before_%","overdue_%"))
            if requested_date is not None:
                cur.execute("""INSERT INTO extension_requests
                    (task_id,slug,requester_id,reason,original_due,proposed_due)
                    VALUES(%s,%s,%s,%s,%s,%s) RETURNING id""",
                    (taskid,row["slug"],ident["telegram_id"],note,
                     row["effective_due"],requested_date))
                request_id=cur.fetchone()["id"]
            past_due=row["effective_due"]<datetime.now(timezone.utc)
            message=(f"{ident['name']}: задача #{taskid} "
                     f"{'выполнена с опозданием' if past_due else 'выполнена'}"
                 if action=="complete" else
                 f"{ident['name']}: проблема в задаче #{taskid} — {note}")
            event(cur,taskid,ident["telegram_id"],ident["name"],new_status,message)
            if requested_date is not None:
                time_label=requested_date.astimezone(ZoneInfo("Europe/Kyiv")).strftime("%d.%m.%Y %H:%M")
                request_message=(f"📅 Запрос переноса #{request_id}\n"
                    f"{ident['name']} · задача #{taskid}: {row['title']}\n"
                    f"Предлагает дедлайн: {time_label} (Киев)\nПричина: {note}\n"
                    "Открой TL Manager → Обзор, чтобы одобрить или отклонить.")
                event(cur,taskid,ident["telegram_id"],ident["name"],
                      "extension_requested",
                      f"{ident['name']} запросил(а) перенос задачи #{taskid} до {time_label}")
            for aid in admin_ids():
                if requested_date is not None:
                    queue_message(cur,taskid,aid,
                                  f"extension_request_{request_id}",request_message)
                else:
                    queue_message(cur,taskid,aid,
                                  f"{new_status}_{ident['telegram_id']}_{time.time_ns()}",
                                  message)
    return {"ok":True,"extension_request_id":request_id}


def decide_extension(raw,request_id,decision):
    ident=require_identity(raw,"admin")
    if decision not in ("approve","reject"):
        raise AppError("Неизвестное решение.")
    with db() as conn:
        with conn.cursor() as cur:
            cur.execute("""SELECT e.*,t.title,t.due AS task_due,
                a.status AS assignee_status,
                COALESCE(a.due_override,t.due) AS effective_due,
                s.name AS staff_name,s.telegram_id
                FROM extension_requests e
                JOIN tasks t ON t.id=e.task_id
                JOIN assignments a ON a.task_id=e.task_id AND a.slug=e.slug
                JOIN staff s ON s.slug=e.slug
                WHERE e.id=%s AND t.deleted_at IS NULL
                FOR UPDATE OF e,a""",(request_id,))
            request=cur.fetchone()
            if not request:
                raise AppError("Запрос на перенос не найден.",404)
            if request["status"]!="pending":
                raise AppError("По этому запросу уже принято решение.",409)
            if request["assignee_status"]=="done":
                raise AppError("TL уже завершил задачу. Перенос больше не требуется.",409)
            if decision=="approve" and request["proposed_due"]<=request["effective_due"]:
                raise AppError("Предложенный срок уже не позже текущего дедлайна.",409)
            if decision=="approve" and request["proposed_due"]<=datetime.now(timezone.utc):
                raise AppError("Предложенный срок уже прошёл. TL должен запросить новую дату.",409)
            status="approved" if decision=="approve" else "rejected"
            cur.execute("""UPDATE extension_requests
                SET status=%s,decided_by=%s,decided_by_name=%s,decided_at=NOW()
                WHERE id=%s""",(status,ident["telegram_id"],ident["name"],request_id))
            if decision=="approve":
                # Individual deadline: never change co-assignees' due dates.
                cur.execute("""UPDATE assignments
                    SET due_override=%s,reminder_epoch=reminder_epoch+1,
                        status=CASE WHEN status='blocked' THEN 'open' ELSE status END,
                        updated_at=NOW()
                    WHERE task_id=%s AND slug=%s""",
                    (request["proposed_due"],request["task_id"],request["slug"]))
                cur.execute("""DELETE FROM notifications WHERE task_id=%s
                    AND recipient_id=%s AND sent_at IS NULL
                    AND (kind LIKE %s OR kind LIKE %s)""",
                    (request["task_id"],request["telegram_id"],
                     "before_%","overdue_%"))
            time_label=request["proposed_due"].astimezone(
                ZoneInfo("Europe/Kyiv")).strftime("%d.%m.%Y %H:%M")
            verdict="одобрен" if decision=="approve" else "отклонён"
            message=(f"Перенос задачи #{request['task_id']} для "
                     f"{request['staff_name']} {verdict} "
                     f"руководителем {ident['name']}."
                     +(f" Новый дедлайн: {time_label} (Киев)." if decision=="approve" else ""))
            event(cur,request["task_id"],ident["telegram_id"],ident["name"],
                  "extension_"+status,message)
            if request["telegram_id"]:
                queue_message(cur,request["task_id"],request["telegram_id"],
                              f"extension_{status}_{request_id}",
                              f"{'✅' if decision=='approve' else '❌'} {message}")
            for aid in admin_ids():
                if aid!=ident["telegram_id"]:
                    queue_message(cur,request["task_id"],aid,
                                  f"extension_decided_{request_id}",message)
    return {"ok":True,"status":status}

def tg_call(method, payload):
    token=os.environ.get("BOT_TOKEN","").strip()
    if not token:return False
    req=Request("https://api.telegram.org/bot"+token+"/"+method,
                data=json.dumps(payload,ensure_ascii=False).encode("utf-8"),
                headers={"Content-Type":"application/json"},method="POST")
    try:
        with urlopen(req,timeout=8) as response:
            return bool(json.loads(response.read().decode()).get("ok"))
    except (HTTPError,URLError,TimeoutError,ValueError):
        LOG.warning("Telegram API request failed: %s",method)
        return False


def bot_update(update):
    if not isinstance(update,dict):return
    msg=update.get("message")
    if not isinstance(msg,dict) or msg.get("chat",{}).get("type")!="private":
        return
    who=msg.get("from") or {}
    chat=msg["chat"].get("id")
    if not isinstance(chat,int) or chat!=who.get("id"):return
    raw=msg.get("text") or ""
    if not raw.startswith("/start") and not raw.startswith("/help"):return
    with db() as conn:
        identity=resolve_identity(who,conn)
        if identity["role"]=="tl":
            with conn.cursor() as cur:
                cur.execute("UPDATE staff SET chat_ready=TRUE WHERE telegram_id=%s",(chat,))
                # Deliver still-open assignments created before this TL first started the bot.
                cur.execute("""SELECT t.id,t.title FROM tasks t
                    JOIN assignments a ON a.task_id=t.id
                    JOIN staff s ON s.slug=a.slug
                    WHERE s.telegram_id=%s AND a.status!='done'
                      AND t.deleted_at IS NULL""",(chat,))
                for task in cur.fetchall():
                    queue_message(cur,task["id"],chat,"assigned",
                                  f"📋 Задача #{task['id']}: {task['title']}\\nОткрой TL Manager.")
    base=app_base_url()
    message=("✅ Telegram-бот подключён. Теперь сюда могут приходить поручения и напоминания."
             if identity["role"]!="pending" else
             "Аккаунт пока не включён в список TL/руководителей.")
    payload={"chat_id":chat,"text":message}
    if base and identity["role"]!="pending":
        payload["reply_markup"]={"inline_keyboard":[[{"text":"Открыть TL Manager",
                                                        "web_app":{"url":base}}]]}
    tg_call("sendMessage",payload)


def send_due_notifications():
    now=datetime.now(timezone.utc)
    with db() as conn:
        with conn.cursor() as cur:
            cur.execute("""SELECT t.id,t.title,COALESCE(a.due_override,t.due) AS due,
                        a.reminder_epoch,s.telegram_id,a.status FROM tasks t
                        JOIN assignments a ON a.task_id=t.id JOIN staff s ON s.slug=a.slug
                        WHERE t.deleted_at IS NULL AND a.status!='done'
                          AND s.telegram_id IS NOT NULL AND s.chat_ready=TRUE""")
            for r in cur.fetchall():
                left=(r["due"]-now).total_seconds()
                if left>86400:continue
                if left>7200:kind="before_24h";label="⏳ До дедлайна менее 24 часов"
                elif left>0:kind="before_2h";label="🚨 До дедлайна менее 2 часов"
                else:
                    count=int(-left//14400)
                    kind=f"overdue_{count}"
                    label="🔴 Дедлайн просрочен" if count==0 else f"🔴 Просрочка: {count*4}+ часов"
                queue_message(cur,r["id"],r["telegram_id"],
                              f"{kind}_v{r['reminder_epoch']}",
                              f"{label}\nЗадача #{r['id']}: {r['title']}\nОткрой TL Manager.")


def deliver_notifications():
    # Work is claimed transactionally. SKIP LOCKED prevents simultaneous workers double sending.
    with db() as conn:
        with conn.cursor() as cur:
            cur.execute("""SELECT id,recipient_id,body,attempts FROM notifications
              WHERE sent_at IS NULL AND next_attempt_at<=NOW()
              ORDER BY id LIMIT 15 FOR UPDATE SKIP LOCKED""")
            for item in cur.fetchall():
                success=tg_call("sendMessage",{"chat_id":item["recipient_id"],"text":item["body"]})
                if success:
                    cur.execute("UPDATE notifications SET sent_at=NOW() WHERE id=%s",(item["id"],))
                else:
                    attempts=item["attempts"]+1
                    delay=min(3600,max(120,2**min(attempts,10)))
                    cur.execute("""UPDATE notifications
                        SET attempts=%s,next_attempt_at=NOW()+(%s * INTERVAL '1 second')
                        WHERE id=%s""",(attempts,delay,item["id"]))


def background_worker(stop):
    while not stop.wait(45):
        try:
            apply_due_vacations()
            send_due_notifications()
            deliver_notifications()
        except Exception:
            LOG.exception("Notification worker error")


def app_base_url():
    return (os.environ.get("APP_BASE_URL") or
            ("https://"+os.environ["RAILWAY_PUBLIC_DOMAIN"]
             if os.environ.get("RAILWAY_PUBLIC_DOMAIN") else
             "https://tl-manager-production-35f1c89c.up.railway.app")).strip().rstrip("/")


def webhook_secret():
    custom=os.environ.get("TELEGRAM_WEBHOOK_SECRET","").strip()
    token=os.environ.get("BOT_TOKEN","").strip()
    if custom:return custom
    return hmac.new(token.encode(),b"tl-manager:telegram-webhook",hashlib.sha256).hexdigest() if token else ""


def configure_webhook():
    base=app_base_url()
    secret=webhook_secret()
    if not base or not secret:
        LOG.warning("Webhook not configured: missing public domain or BOT_TOKEN")
        return
    if not base.startswith("https://"):
        LOG.error("APP_BASE_URL must be https")
        return
    if not tg_call("setWebhook",{"url":base+"/api/telegram/webhook",
                                 "secret_token":secret,"allowed_updates":["message"]}):
        LOG.warning("Telegram webhook setup failed")
    else:LOG.info("Telegram webhook configured")


def start_worker():
    stop=threading.Event()
    def run():
        # Retry on startup when db temporarily cannot be reached.
        for _ in range(20):
            try:
                init_schema()
                break
            except Exception:
                LOG.warning("Database not ready yet")
                if stop.wait(15):return
        else:
            LOG.error("Database setup failed; check DATABASE_URL in Railway")
            return
        configure_webhook()
        background_worker(stop)
    threading.Thread(target=run,name="tl-notifications",daemon=True).start()
    return stop
