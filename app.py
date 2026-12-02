"""TL Task Manager static preview and verified Telegram Mini App session.

This is not yet a live task manager. No task persistence, notifications or staff approval
are implemented. Telegram usernames are used for *preview identification only*.
"""
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qsl
import hashlib
import hmac
import json
import os
import time

WEB_ROOT = Path(__file__).resolve().parent / "public"

TEAM_LEADS = {
    "yantoxic": ("Yan Tsurkan", "ua"),
    "meeplzc": ("Oleksandr Palii", "ua"),
    "d_dzvinka": ("Dzvenymyra Dovhaliuk", "ua"),
    "vl_ad_os": ("Vladyslav Zadorozhnyi", "ua"),
    "e_koliesnikovgb": ("Eduard Koliesnikov", "ua"),
    "namidik": ("Dmytro Trukhin", "ua"),
    "nikgrkv": ("Mykyta Horkavchuk", "pl"),
    "dmytro_kyryk": ("Dmytro Kyryk", "pl"),
    "qwertyfix": ("Yuliia Zvenyhorodska", "pl"),
}


def validated_telegram_user(init_data, token, max_age=86400):
    """Verify the Telegram WebApp initData server-side; never trust initDataUnsafe."""
    if not isinstance(init_data, str) or not init_data or len(init_data) > 16384:
        raise ValueError("Missing Telegram initData")
    token = (token or "").strip()
    if not token:
        raise RuntimeError("BOT_TOKEN is not configured")
    pairs = dict(parse_qsl(init_data, keep_blank_values=True))
    supplied_hash = pairs.pop("hash", "")
    # HMAC(bot token) validation must include every field except "hash".
    # Telegram's separate Ed25519 third-party validation excludes "signature",
    # but that is a DIFFERENT validation algorithm.
    if not supplied_hash or len(supplied_hash) != 64:
        raise ValueError("Missing Telegram signature")
    try:
        stamp = int(pairs.get("auth_date", "0"))
    except (TypeError, ValueError) as error:
        raise ValueError("Invalid auth date") from error
    now = int(time.time())
    if stamp > now + 60 or stamp < now - max_age:
        raise ValueError("Expired Telegram authorization")
    check_string = "\n".join(f"{key}={value}" for key, value in sorted(pairs.items()))
    secret = hmac.new(b"WebAppData", token.encode("utf-8"), hashlib.sha256).digest()
    computed = hmac.new(secret, check_string.encode("utf-8"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(computed, supplied_hash):
        raise ValueError("Invalid Telegram signature")
    try:
        user = json.loads(pairs["user"])
        user_id = int(user["id"])
    except (KeyError, ValueError, TypeError, json.JSONDecodeError) as error:
        raise ValueError("Missing Telegram user") from error
    if user_id <= 0:
        raise ValueError("Invalid Telegram user")
    return user


def identify_user(user):
    user_id = str(user["id"])
    admin_ids = {value.strip() for value in os.environ.get("ADMIN_TELEGRAM_IDS", "").split(",") if value.strip()}
    if user_id in admin_ids:
        return {
            "role": "admin",
            "name": user.get("first_name") or "Руководитель",
            "telegram_id": user_id,
            "direction": "all",
        }
    username = (user.get("username") or "").strip().lstrip("@").casefold()
    person = TEAM_LEADS.get(username)
    if person:
        return {
            "role": "tl",
            "name": person[0],
            "telegram_id": user_id,
            "direction": person[1],
            "username": "@" + username,
            # Access is preliminary; real tasks will require fixed Telegram ID binding.
            "preview_only": True,
        }
    return {"role": "pending", "name": user.get("first_name") or "Пользователь", "telegram_id": user_id}


class StaticApp(SimpleHTTPRequestHandler):
    def respond_json(self, status, payload):
        response = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(response)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(response)

    def do_POST(self):
        if self.path.split("?", 1)[0] != "/api/session":
            return self.respond_json(404, {"error": "Not found"})
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size <= 20000:
                return self.respond_json(400, {"error": "Invalid request size"})
            body = json.loads(self.rfile.read(size).decode("utf-8"))
            user = validated_telegram_user(body.get("initData", ""), os.environ.get("BOT_TOKEN", ""))
            return self.respond_json(200, identify_user(user))
        except RuntimeError:
            return self.respond_json(503, {"error": "Сервис авторизации ещё не настроен: нужен BOT_TOKEN в Railway Variables."})
        except (ValueError, KeyError, TypeError, json.JSONDecodeError) as error:
            reason = str(error)
            # Report safe failure categories only; never log the token or initData.
            if reason == "Invalid Telegram signature":
                hint = "Подпись Telegram не совпала. Проверь в Railway Variables, что BOT_TOKEN принадлежит именно @TLTaskManager_bot, затем открой Mini App заново."
            elif reason == "Expired Telegram authorization":
                hint = "Срок Telegram-авторизации истёк. Полностью закрой Mini App и открой его заново из чата с ботом."
            elif reason in ("Missing Telegram initData", "Missing Telegram signature"):
                hint = "Telegram не передал данные для входа. Запусти Mini App из кнопки в чате @TLTaskManager_bot."
            else:
                hint = "Telegram не удалось подтвердить. Закрой и снова открой Mini App; если ошибка повторится, проверь BOT_TOKEN."
            return self.respond_json(401, {"error": hint})

    def do_GET(self):
        if self.path.split("?", 1)[0] == "/healthz":
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(b"ok\n")
            return
        return super().do_GET()

    def end_headers(self):
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "strict-origin-when-cross-origin")
        self.send_header("Cache-Control", "no-store")
        return super().end_headers()


def main():
    port = int(os.environ.get("PORT", "8080"))
    server = ThreadingHTTPServer(("0.0.0.0", port), partial(StaticApp, directory=str(WEB_ROOT)))
    print(f"TL Manager preview listening on 0.0.0.0:{port}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
