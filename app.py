"""TL Task Manager: authenticated Mini App + Telegram webhook HTTP service."""
import csv
import io
import json
import logging
import os
import re
import hmac
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import backend
import rtc_integration

logging.basicConfig(level=logging.INFO,format="%(asctime)s %(levelname)s %(message)s")
WEB_ROOT=Path(__file__).resolve().parent/"public"

class Handler(SimpleHTTPRequestHandler):
    def json_response(self,code,body):
        payload=json.dumps(body,ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type","application/json; charset=utf-8")
        self.send_header("Content-Length",str(len(payload)))
        self.send_header("Cache-Control","no-store")
        self.end_headers()
        self.wfile.write(payload)

    def read_json(self,limit=20000):
        try:
            n=int(self.headers.get("Content-Length","0"))
            if not 0<n<=limit:raise ValueError
            data=json.loads(self.rfile.read(n))
            if not isinstance(data,dict):raise ValueError
            return data
        except (ValueError,TypeError,json.JSONDecodeError):
            raise backend.AppError("Некорректные данные запроса.")

    def auth_header(self):
        return self.headers.get("X-Telegram-Init-Data","")

    def handle_api(self,func):
        try:
            return self.json_response(200,func())
        except backend.AppError as err:
            return self.json_response(err.code,{"error":str(err)})
        except Exception:
            logging.exception("Unexpected API failure")
            return self.json_response(500,{"error":"Внутренняя ошибка сервера. Попробуй позже."})

    def do_POST(self):
        path=self.path.split("?",1)[0]
        if path=="/api/integrations/rtc/tasks":
            def create_rtc():
                rtc_integration.authenticate(self.headers.get("X-RTC-Sync-Token",""))
                return rtc_integration.create_from_row(self.read_json(limit=16000))
            return self.handle_api(create_rtc)
        if path=="/api/vacations":
            return self.handle_api(lambda:backend.create_vacation(
                self.auth_header(),self.read_json()))
        vacation_cancel=re.fullmatch(r"/api/vacations/([1-9]\\d*)/cancel",path)
        if vacation_cancel:
            return self.handle_api(lambda:backend.cancel_vacation(
                self.auth_header(),int(vacation_cancel.group(1))))
        if path=="/api/session":
            return self.handle_api(lambda:backend.session(self.read_json().get("initData","")))
        if path=="/api/telegram/webhook":
            secret=backend.webhook_secret()
            provided=self.headers.get("X-Telegram-Bot-Api-Secret-Token","")
            if not secret or not hmac.compare_digest(secret,provided):
                return self.json_response(403,{"error":"Forbidden"})
            try:
                backend.bot_update(self.read_json(limit=30000))
                return self.json_response(200,{"ok":True})
            except backend.AppError as e:
                return self.json_response(e.code,{"error":str(e)})
            except Exception:
                logging.exception("Telegram webhook failed")
                return self.json_response(503,{"error":"Try later"})
        if path=="/api/tasks":
            return self.handle_api(lambda:backend.create_task(
                self.auth_header(),self.read_json()))
        edit_match=re.fullmatch(r"/api/tasks/([1-9]\d*)/(edit|delete)",path)
        if edit_match:
            task_id=int(edit_match.group(1))
            if edit_match.group(2)=="edit":
                return self.handle_api(lambda:backend.edit_task(
                    self.auth_header(),task_id,self.read_json()))
            return self.handle_api(lambda:backend.delete_task(
                self.auth_header(),task_id))
        extension_match=re.fullmatch(r"/api/extensions/([1-9]\d*)/(approve|reject)",path)
        if extension_match:
            return self.handle_api(lambda:backend.decide_extension(
                self.auth_header(),int(extension_match.group(1)),
                extension_match.group(2)))
        match=re.fullmatch(r"/api/tasks/([1-9]\d*)/(complete|problem)",path)
        if match:
            task_id=int(match.group(1))
            action=match.group(2)
            def update_assignment():
                body=self.read_json()
                return backend.change_assignment(
                    self.auth_header(),task_id,action,
                    note=body.get("note",""),proposed_due=body.get("proposedDue"))
            return self.handle_api(update_assignment)
        return self.json_response(404,{"error":"Not found"})

    def do_GET(self):
        path=self.path.split("?",1)[0]
        if path=="/api/integrations/rtc/statuses":
            def rtc_status():
                rtc_integration.authenticate(self.headers.get("X-RTC-Sync-Token",""))
                query=parse_qs(urlsplit(self.path).query)
                return rtc_integration.statuses(query.get("spreadsheetId",[""])[0])
            return self.handle_api(rtc_status)
        if path=="/healthz":
            self.send_response(200)
            self.send_header("Content-Type","text/plain; charset=utf-8")
            self.send_header("Cache-Control","no-store")
            self.end_headers()
            return self.wfile.write(b"ok\n")
        if path=="/api/bootstrap":
            return self.handle_api(lambda:backend.bootstrap(self.auth_header()))
        if path=="/api/bonus-report":
            def bonus_view():
                query=parse_qs(urlsplit(self.path).query)
                return backend.monthly_bonus_report(
                    self.auth_header(),
                    query.get("month",[""])[0],
                    query.get("direction",["all"])[0])
            return self.handle_api(bonus_view)
        if path=="/api/bonus.csv":
            try:
                query=parse_qs(urlsplit(self.path).query)
                report=backend.monthly_bonus_report(
                    self.auth_header(),
                    query.get("month",[""])[0],
                    query.get("direction",["all"])[0])
                buff=io.StringIO()
                writer=csv.writer(buff)
                writer.writerow([
                    "month","direction","TL","assigned","completed_on_time",
                    "bonus_kpi_on_time_percent","completed_by_month_end","completion_percent_info",
                    "completed_late_in_month","uncompleted_at_month_end",
                    "overdue_at_month_end","completed_after_month_end","provisional"
                ])
                def safe_spreadsheet(value):
                    value=str(value if value is not None else "")
                    return "'"+value if value and value[0] in "=+-@\t\r\n" else value
                for row in report["people"]:
                    writer.writerow([
                      report["month"],row["direction"],safe_spreadsheet(row["name"]),
                      row["assigned"],row["on_time"],
                      row["bonus_pct"] if row["bonus_pct"] is not None else "",
                      row["completed"],row["completion_pct"] if row["completion_pct"] is not None else "",
                      row["completed_late"],row["pending"],row["overdue"],
                      row["completed_after_month"],report["provisional"]
                    ])
                total=report["totals"]
                writer.writerow([
                    report["month"],report["direction"],"TOTAL",
                    total["assigned"],total["on_time"],
                    total["bonus_pct"] if total["bonus_pct"] is not None else "",
                    total["completed"],total["completion_pct"] if total["completion_pct"] is not None else "",
                    total["completed_late"],total["pending"],total["overdue"],
                    total["completed_after_month"],report["provisional"]
                ])
                payload=("\ufeff"+buff.getvalue()).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type","text/csv; charset=utf-8")
                self.send_header("Content-Disposition",
                    f'attachment; filename="tl_bonus_{report["month"]}_{report["direction"]}.csv"')
                self.send_header("Content-Length",str(len(payload)))
                self.send_header("Cache-Control","no-store")
                self.end_headers()
                return self.wfile.write(payload)
            except backend.AppError as err:
                return self.json_response(err.code,{"error":str(err)})
            except Exception:
                logging.exception("Bonus CSV export failed")
                return self.json_response(500,{"error":"Не удалось сформировать отчёт для бонуса."})
        if path=="/api/export.csv":
            try:
                view=backend.bootstrap(self.auth_header())
                if view["identity"]["role"]!="admin":
                    raise backend.AppError("Только руководитель может выгружать отчёт.",403)
                buf=io.StringIO()
                writer=csv.writer(buf)
                writer.writerow(["task_id","direction","title","priority","deadline",
                                 "assignee","status","completed_at","late","note"])
                def safe(value):
                    s=str(value if value is not None else "")
                    return "'"+s if s and s[0] in "=+-@\t\r\n" else s
                for task in view["tasks"]:
                    for a in task["assignments"]:
                        writer.writerow([task["id"],task["direction"],safe(task["title"]),
                            task["priority"],a.get("due") or task["due"],safe(a["name"]),a["status"],
                            a["completedAt"] or "",
                            bool(a["completedAt"] and a["completedAt"]>(a.get("due") or task["due"])),
                            safe(a["note"] or "")])
                content=("\ufeff"+buf.getvalue()).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type","text/csv; charset=utf-8")
                self.send_header("Content-Disposition",'attachment; filename="tl_tasks.csv"')
                self.send_header("Content-Length",str(len(content)))
                self.send_header("Cache-Control","no-store")
                self.end_headers()
                return self.wfile.write(content)
            except backend.AppError as e:
                return self.json_response(e.code,{"error":str(e)})
            except Exception:
                logging.exception("CSV export failure")
                return self.json_response(500,{"error":"Не удалось выгрузить отчёт."})
        # Nothing under /api may fall through to the static file handler.
        if path.startswith("/api/"):
            return self.json_response(404,{"error":"Not found"})
        return super().do_GET()

    def end_headers(self):
        self.send_header("X-Content-Type-Options","nosniff")
        self.send_header("Referrer-Policy","strict-origin-when-cross-origin")
        self.send_header("Cache-Control","no-store")
        return super().end_headers()

    def log_message(self,fmt,*args):
        # Never emit Telegram initData, bearer secret, task text in access logs.
        if self.path.startswith("/api/"):
            logging.info("%s %s %s",self.command,self.path.split("?")[0],args[1] if len(args)>1 else "")
        else:
            super().log_message(fmt,*args)

def main():
    port=int(os.environ.get("PORT","8080"))
    stop=backend.start_worker()
    try:
        server=ThreadingHTTPServer(("0.0.0.0",port),partial(Handler,directory=str(WEB_ROOT)))
        logging.info("TL Manager server listening on %s",port)
        server.serve_forever()
    finally:
        stop.set()

if __name__=="__main__":
    main()
