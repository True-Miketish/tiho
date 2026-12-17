import sys
import subprocess
import os
import glob
import threading
import time
import re
import secrets
import hashlib
import asyncio
from datetime import datetime, timedelta
from contextlib import asynccontextmanager

for pkg in ["fastapi", "uvicorn", "sqlalchemy", "aiosqlite", "pydantic", "python-dotenv", "httpx", "google-genai"]:
    try:
        mod_name = pkg.replace("-", "_").split("_")[0]
        if pkg == "python-dotenv":
            mod_name = "dotenv"
        if pkg == "google-genai":
            mod_name = "google.genai"
        __import__(mod_name)
    except ImportError:
        subprocess.check_call([sys.executable, "-m", "pip", "install", pkg])

from dotenv import load_dotenv
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
load_dotenv(os.path.join(BASE_DIR, ".env"))
load_dotenv(os.path.join(BASE_DIR, "2.env"))

import httpx
from fastapi import FastAPI, HTTPException, Request, Response, Header
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse
from pydantic import BaseModel
from sqlalchemy import select, func

from database import init_db, SessionLocal, User, Note
from ai_shopping import process_note_ai, guess_category_fast

db_write_lock = asyncio.Lock()
PUBLIC_TUNNEL_URL = None

FRONTEND_URL = os.getenv("FRONTEND_URL", "https://true-miketish.github.io/tiho/").strip()
GIST_ID_DEFAULT = "8810dcd29988295f9b3a5d563a94ac6f"
GIST_RAW_URL = os.getenv(
    "GIST_RAW_URL",
    "https://gist.githubusercontent.com/True-Miketish/8810dcd29988295f9b3a5d563a94ac6f/raw/server.json"
).strip()

PRIORITY_WEIGHT = {"high": 3, "medium": 2, "low": 1}
PRIORITY_ICON = {"high": "🔴 Важно", "medium": "🟡 Средне", "low": "🟢 Неважно"}


def hash_password(password: str, salt: str | None = None) -> str:
    salt = salt or secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), 100_000)
    return f"pbkdf2:{salt}:{dk.hex()}"


def verify_password(password: str, stored: str) -> bool:
    if not stored:
        return False
    if stored.startswith("pbkdf2:"):
        body = stored[len("pbkdf2:"):]
        if ":" in body:
            salt, hex_hash = body.split(":", 1)
        elif "$" in body:
            salt, hex_hash = body.split("$", 1)
        else:
            return False
        if not salt or not hex_hash:
            return False
        dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), 100_000)
        return secrets.compare_digest(dk.hex(), hex_hash)
    return secrets.compare_digest(password, stored)


def get_env_tg_id() -> str | None:
    val = os.getenv("TELEGRAM_USER_ID", "").strip()
    return val if val else None


def get_env_bot_token() -> str | None:
    val = (os.getenv("TELEGRAM_BOT_TOKEN") or os.getenv("BOT_TOKEN") or "").strip()
    return val if val else None


def get_env_bot_username() -> str:
    return (os.getenv("TELEGRAM_BOT_USERNAME") or os.getenv("BOT_USERNAME") or "").strip().lstrip("@")


async def resolve_bot_username() -> str:
    cached = get_env_bot_username()
    if cached:
        return cached
    token = get_env_bot_token()
    if not token:
        return ""
    try:
        async with httpx.AsyncClient(verify=False, timeout=8.0) as client:
            resp = await client.get(f"https://api.telegram.org/bot{token}/getMe")
            data = resp.json()
            if data.get("ok"):
                uname = (data.get("result") or {}).get("username", "").strip().lstrip("@")
                if uname:
                    os.environ["TELEGRAM_BOT_USERNAME"] = uname
                    return uname
    except Exception as e:
        print(f"Ошибка получения username бота (getMe): {e}")
    return "" 


def publish_url_to_gist(new_url: str):
    global GIST_RAW_URL
    gh_token = os.getenv("GITHUB_TOKEN", "").strip()
    gist_id = (os.getenv("GIST_ID") or GIST_ID_DEFAULT).strip()
    if not gh_token or not gist_id:
        print("⚠️ GITHUB_TOKEN не задан в .env — ссылка в Gist не обновлена!")
        return
    try:
        with httpx.Client(verify=False, timeout=10.0) as client:
            resp = client.patch(
                f"https://api.github.com/gists/{gist_id}",
                headers={"Authorization": f"token {gh_token}", "Accept": "application/vnd.github+json"},
                json={"files": {"server.json": {"content": f'{{"url": "{new_url}"}}'}}}
            )
            if resp.status_code == 200:
                data = resp.json()
                raw = data.get("files", {}).get("server.json", {}).get("raw_url", "")
                if raw:
                    GIST_RAW_URL = re.sub(r"/raw/[a-f0-9]+/", "/raw/", raw)
                print(f"☁️ Ссылка обновлена в GitHub Gist: {new_url}")
            else:
                print(f"⚠️ GitHub Gist вернул статус {resp.status_code}: {resp.text[:150]}")
    except Exception as e:
        print(f"Ошибка обновления Gist: {e}")


def notify_tester_tg_sync(text: str):
    token = get_env_bot_token()
    chat_id = get_env_tg_id()
    if not token or not chat_id:
        return
    try:
        with httpx.Client(verify=False, timeout=10.0) as client:
            client.post(
                f"https://api.telegram.org/bot{token}/sendMessage",
                json={"chat_id": chat_id, "text": text[:4000]}
            )
    except Exception as e:
        print(f"Ошибка отправки ссылки в ТГ: {e}")


async def send_tg_to_chat(chat_id: str | int | None, text: str) -> tuple[bool, str]:
    token = get_env_bot_token()
    if not token:
        return False, "Не задан TELEGRAM_BOT_TOKEN в .env"
    if not chat_id:
        return False, "К аккаунту не привязан Telegram. Нажмите кнопку привязки Telegram в приложении и нажмите «Старт» в боте."

    url = f"https://api.telegram.org/bot{token}/sendMessage"
    clean_text = re.sub(r"<br\s*/?>", "\\n", text, flags=re.IGNORECASE)

    try:
        async with httpx.AsyncClient(verify=False, timeout=10.0) as client:
            resp = await client.post(url, json={"chat_id": str(chat_id), "text": clean_text[:4000]})
            data = resp.json()
            if data.get("ok"):
                return True, "OK"
            return False, data.get("description", "Ошибка Telegram API")
    except Exception as e:
        return False, str(e)


async def notify_user_tg(user: User | None, text: str) -> tuple[bool, str]:
    target_chat_id = user.tg_chat_id if (user and user.tg_chat_id) else None
    if not target_chat_id:
        return False, "У пользователя не привязан Telegram"
    return await send_tg_to_chat(target_chat_id, text)


async def _ensure_link_code(session, user: User) -> str:
    if not user.tg_link_code:
        user.tg_link_code = secrets.token_urlsafe(8)
        await session.commit()
        await session.refresh(user)
    return user.tg_link_code


async def _bind_chat_to_user(chat_id: str, code_or_username: str | None) -> tuple[bool, str]:
    raw = (code_or_username or "").strip()
    if raw.startswith("link_"):
        raw = raw[len("link_"):]

    async with db_write_lock:
        async with SessionLocal() as session:
            target_user = None
            if raw:
                res = await session.execute(select(User).where(User.tg_link_code == raw))
                target_user = res.scalar_one_or_none()
                if not target_user:
                    res = await session.execute(
                        select(User).where(func.lower(User.username) == raw.lstrip("@").lower())
                    )
                    target_user = res.scalar_one_or_none()

            if not target_user:
                return (
                    False,
                    "Не удалось найти аккаунт для привязки. Откройте приложение «Тихо» и нажмите кнопку привязки Telegram, чтобы перейти по ссылке с кодом."
                )

            other_users = (
                await session.execute(select(User).where(User.tg_chat_id == chat_id, User.id != target_user.id))
            ).scalars().all()
            for ou in other_users:
                ou.tg_chat_id = None

            target_user.tg_chat_id = chat_id
            if not target_user.tg_link_code:
                target_user.tg_link_code = secrets.token_urlsafe(8)
            await session.commit()
            return True, f"✅ Аккаунт «{target_user.username}» привязан к этому Telegram (ID: {chat_id}). Теперь алерты будут приходить сюда!"


async def telegram_polling_worker():
    token = get_env_bot_token()
    if not token:
        return

    offset = 0
    base_url = f"https://api.telegram.org/bot{token}"

    if not get_env_bot_username():
        try:
            async with httpx.AsyncClient(verify=False, timeout=8.0) as client:
                me_resp = await client.get(f"{base_url}/getMe")
                me_data = me_resp.json()
                if me_data.get("ok") and me_data.get("result", {}).get("username"):
                    os.environ["TELEGRAM_BOT_USERNAME"] = me_data["result"]["username"]
        except Exception:
            pass

    while True:
        try:
            async with httpx.AsyncClient(verify=False, timeout=25.0) as client:
                resp = await client.get(
                    f"{base_url}/getUpdates",
                    params={"offset": offset, "timeout": 15}
                )
                data = resp.json()
                if not data.get("ok"):
                    await asyncio.sleep(3)
                    continue

                for upd in data.get("result", []):
                    offset = upd["update_id"] + 1
                    msg = upd.get("message") or upd.get("edited_message")
                    if not msg:
                        continue
                    chat_id = str(msg.get("chat", {}).get("id", ""))
                    text = (msg.get("text") or "").strip()
                    if not chat_id or not text:
                        continue

                    if text.startswith("/start"):
                        parts = text.split(maxsplit=1)
                        payload = parts[1].strip() if len(parts) > 1 else ""
                        if payload:
                            _, reply = await _bind_chat_to_user(chat_id, payload)
                            await send_tg_to_chat(chat_id, reply)
                        else:
                            await send_tg_to_chat(
                                chat_id,
                                "👋 Привет! Чтобы привязать Telegram в один клик:\n"
                                "1. Открой свой аккаунт в приложении «Тихо».\n"
                                "2. Нажми кнопку «Привязать ТГ» — откроется этот бот с персональным кодом, и нажми «Старт»."
                            )
                    elif text.startswith("/link"):
                        parts = text.split(maxsplit=1)
                        target_login = parts[1].strip() if len(parts) > 1 else ""
                        if not target_login:
                            await send_tg_to_chat(chat_id, "Укажите логин: /link ваш_логин")
                        else:
                            _, reply = await _bind_chat_to_user(chat_id, target_login)
                            await send_tg_to_chat(chat_id, reply)
        except asyncio.CancelledError:
            break
        except Exception as e:
            print(f"Ошибка опроса Telegram бота: {e}")
            await asyncio.sleep(3)


async def get_current_user(session, token: str | None) -> User:
    if not token:
        raise HTTPException(401, "Требуется вход в аккаунт")
    res = await session.execute(select(User).where(User.auth_token == token.strip()))
    user = res.scalar_one_or_none()
    if not user:
        raise HTTPException(401, "Сессия недействительна, войдите заново")
    return user


async def reminder_worker():
    while True:
        try:
            now = datetime.now()
            soon = now + timedelta(minutes=15)
            async with SessionLocal() as session:
                q = select(Note).where(Note.remind_at.isnot(None), Note.notified == False, Note.is_done == False)
                notes = (await session.execute(q)).scalars().all()

                for note in notes:
                    try:
                        remind_dt = datetime.fromisoformat(note.remind_at)
                        if remind_dt <= soon:
                            owner = await session.get(User, note.owner_id)
                            async with db_write_lock:
                                note.notified = True
                                await session.commit()

                            p_label = PRIORITY_ICON.get(note.priority, "🟡 Средне")
                            msg = (
                                f"⏰ Напоминание ({p_label})!\n"
                                f"{note.category} «{note.title}»\n"
                                f"🕒 Время: {note.remind_at.replace('T', ' ')}\n"
                                f"📝 {note.content}"
                            )
                            if note.ai_summary:
                                msg += f"\n\n✨ Решение ИИ:\n{note.ai_summary}"
                            await notify_user_tg(owner, msg)
                    except ValueError:
                        pass
        except Exception as e:
            print(f"Ошибка таймера: {e}")
        await asyncio.sleep(15)


@asynccontextmanager
async def lifespan(app: FastAPI):
    await init_db()
    timer_task = asyncio.create_task(reminder_worker())
    bot_task = asyncio.create_task(telegram_polling_worker())
    yield
    timer_task.cancel()
    bot_task.cancel()


app = FastAPI(title="Тихо — Планер + ИИ", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


class AuthRequest(BaseModel):
    username: str
    password: str


class NoteCreate(BaseModel):
    title: str
    content: str = ""
    ai_prompt: str | None = None
    is_family: bool = False
    remind_at: str | None = None
    priority: str = "auto"
    is_pinned: bool = False


class NoteUpdate(BaseModel):
    title: str | None = None
    content: str = ""
    priority: str | None = None
    is_family: bool | None = None
    remind_at: str | None = None
    is_pinned: bool | None = None


class NotePromptRequest(BaseModel):
    prompt: str


class NotePriorityRequest(BaseModel):
    priority: str


@app.get("/health")
async def health_check():
    return {"status": "ok", "app": "tiho"}


@app.get("/", response_class=HTMLResponse)
async def read_index():
    index_path = os.path.join(BASE_DIR, "index.html")
    if os.path.exists(index_path):
        with open(index_path, "r", encoding="utf-8") as f:
            html_content = f.read().replace("{{GIST_RAW_URL}}", GIST_RAW_URL)
            return HTMLResponse(
                content=html_content,
                headers={"Cache-Control": "no-store, no-cache, must-revalidate, max-age=0"}
            )
    return HTMLResponse("<h3>Файл index.html не найден!</h3>")


@app.get("/manifest.json")
async def pwa_manifest():
    return {
        "name": "Тихо — Планер + ИИ",
        "short_name": "Тихо",
        "start_url": "./",
        "display": "standalone",
        "background_color": "#11151e",
        "theme_color": "#11151e",
        "icons": [{"src": "./icon.svg", "sizes": "any", "type": "image/svg+xml"}]
    }


@app.get("/icon.svg")
async def pwa_icon():
    svg = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100">
        <defs>
            <linearGradient id="g" x1="0" y1="0" x2="1" y2="1">
                <stop offset="0%" stop-color="#7c98ff"/>
                <stop offset="100%" stop-color="#5875e5"/>
            </linearGradient>
        </defs>
        <rect width="100" height="100" rx="26" fill="url(#g)"/>
        <path d="M50 24 L56 44 L76 50 L56 56 L50 76 L44 56 L24 50 L44 44 Z" fill="#11151e"/>
    </svg>"""
    return HTMLResponse(content=svg, media_type="image/svg+xml")


@app.get("/sw.js")
async def pwa_service_worker():
    js = """
    // tiho-sw-v9-no-cache
    self.addEventListener('install', () => self.skipWaiting());
    self.addEventListener('activate', (e) => {
        e.waitUntil(
            caches.keys()
                .then((keys) => Promise.all(keys.map((k) => caches.delete(k))))
                .then(() => self.registration.unregister())
        );
    });
    """
    return Response(
        content=js,
        media_type="application/javascript",
        headers={"Cache-Control": "no-store, no-cache, must-revalidate, max-age=0"}
    )


@app.get("/download/windows")
async def download_windows_app(request: Request):
    target_url = FRONTEND_URL or PUBLIC_TUNNEL_URL or str(request.base_url).rstrip("/")
    vbs_code = (
        'Set WshShell = CreateObject("WScript.Shell")\r\n'
        f'WshShell.Run "msedge --app={target_url} --window-size=1220,800", 1, False\r\n'
    )
    return Response(
        content=vbs_code,
        media_type="application/octet-stream",
        headers={"Content-Disposition": 'attachment; filename="TihoPlanner.vbs"'}
    )


@app.get("/download/mac")
async def download_mac_app(request: Request):
    target_url = FRONTEND_URL or PUBLIC_TUNNEL_URL or str(request.base_url).rstrip("/")
    sh_code = f"""#!/bin/bash
URL="{target_url}"
if [ -d "/Applications/Google Chrome.app" ]; then
  open -na "Google Chrome" --args --app="$URL"
elif [ -d "/Applications/Microsoft Edge.app" ]; then
  open -na "Microsoft Edge" --args --app="$URL"
else
  open "$URL"
fi
"""
    return Response(
        content=sh_code,
        media_type="application/octet-stream",
        headers={"Content-Disposition": 'attachment; filename="TihoPlanner.command"'}
    )


@app.post("/auth/register")
async def register_user(data: AuthRequest):
    username = data.username.strip()
    password = data.password.strip()

    if len(username) < 3 or len(username) > 32:
        raise HTTPException(400, "Логин должен быть от 3 до 32 символов")
    if not re.match(r"^[a-zA-Z0-9_а-яА-ЯёЁ-]+$", username):
        raise HTTPException(400, "Логин может содержать только буквы, цифры, _ и -")
    if len(password) < 4:
        raise HTTPException(400, "Пароль должен быть не короче 4 символов")

    async with db_write_lock:
        async with SessionLocal() as session:
            existing = (
                await session.execute(
                    select(User).where(func.lower(User.username) == username.lower())
                )
            ).scalar_one_or_none()
            if existing:
                raise HTTPException(409, "Такой логин уже занят! Придумайте другой.")

            token = secrets.token_hex(32)
            link_code = secrets.token_urlsafe(8)
            user = User(
                username=username,
                password=hash_password(password),
                auth_token=token,
                tg_chat_id=None,
                tg_link_code=link_code,
                lat=59.875,
                lon=29.839
            )
            session.add(user)
            await session.commit()
            await session.refresh(user)

    return {"id": user.id, "username": user.username, "token": token, "tg_linked": False}


@app.post("/auth/login")
async def login_user(data: AuthRequest):
    username = data.username.strip()
    password = data.password.strip()
    if not username or not password:
        raise HTTPException(400, "Введите логин и пароль")

    async with db_write_lock:
        async with SessionLocal() as session:
            user = (
                await session.execute(
                    select(User).where(func.lower(User.username) == username.lower())
                )
            ).scalar_one_or_none()
            if not user:
                raise HTTPException(401, "Аккаунт с таким логином не найден")

            verified = (
                verify_password(password, user.password)
                or verify_password(data.password, user.password)
            )
            if not verified:
                raise HTTPException(401, "Неверный пароль")

            user.password = hash_password(password)
            if not user.auth_token:
                user.auth_token = secrets.token_hex(32)
            if not user.tg_link_code:
                user.tg_link_code = secrets.token_urlsafe(8)
            token = user.auth_token
            await session.commit()

    return {
        "id": user.id,
        "username": user.username,
        "token": token,
        "tg_linked": bool(user.tg_chat_id),
    }


@app.get("/auth/me")
async def auth_me(x_auth_token: str | None = Header(default=None)):
    async with SessionLocal() as session:
        user = await get_current_user(session, x_auth_token)
        code = await _ensure_link_code(session, user)
        bot_username = await resolve_bot_username()
        tg_url = f"https://t.me/{bot_username}?start=link_{code}" if bot_username else None
        return {
            "id": user.id,
            "username": user.username,
            "tg_linked": bool(user.tg_chat_id),
            "tg_chat_id": user.tg_chat_id,
            "tg_link_code": code,
            "tg_bot_username": bot_username or None,
            "tg_link_url": tg_url,
        }


@app.post("/tg/test")
async def test_telegram_ping(x_auth_token: str | None = Header(default=None)):
    async with SessionLocal() as session:
        user = await get_current_user(session, x_auth_token)
    ok, err = await notify_user_tg(user, f"✅ Связь с «Тихо» работает! Аккаунт: {user.username}")
    if not ok:
        raise HTTPException(400, f"Ошибка ТГ: {err}")
    return {"status": "ok"}


async def _background_ai_and_notify(
    note_id: int, user_id: int, username: str, title: str, content: str, category: str,
    remind_at: str | None, prompt_to_run: str | None, requested_priority: str
):
    cat, ai_summary, ai_priority = await process_note_ai(title, content, prompt_to_run, lat=None, lon=None)
    final_priority = ai_priority if requested_priority == "auto" else requested_priority

    async with db_write_lock:
        async with SessionLocal() as session:
            note = await session.get(Note, note_id)
            if note:
                note.category = cat or category
                if prompt_to_run or ai_summary:
                    note.ai_summary = ai_summary
                note.priority = final_priority
                await session.commit()
            owner = await session.get(User, user_id)

    # Уведомления в ТГ приходят только по напоминаниям (reminder_worker) или по кнопке «Отправить в ТГ»


@app.post("/notes")
async def create_note(data: NoteCreate, x_auth_token: str | None = Header(default=None)):
    prompt_to_run = data.ai_prompt.strip() if data.ai_prompt else None
    fast_cat = guess_category_fast(data.title, data.content)
    initial_priority = data.priority if data.priority in ("high", "medium", "low") else "medium"
    now_iso = datetime.now().isoformat()

    async with db_write_lock:
        async with SessionLocal() as session:
            user = await get_current_user(session, x_auth_token)
            note = Note(
                owner_id=user.id,
                title=data.title.strip() or "Без названия",
                content=data.content.strip(),
                is_family=data.is_family,
                remind_at=data.remind_at if data.remind_at else None,
                category=fast_cat,
                priority=initial_priority,
                is_pinned=data.is_pinned,
                created_at=now_iso,
                ai_summary="⏳ ИИ выполняет задачу..." if prompt_to_run else None
            )
            session.add(note)
            await session.commit()
            await session.refresh(note)
            note_id = note.id
            user_id = user.id
            username = user.username

    asyncio.create_task(_background_ai_and_notify(
        note_id, user_id, username, note.title, note.content, fast_cat,
        data.remind_at, prompt_to_run, data.priority
    ))

    return {"status": "ok", "note_id": note_id, "id": note_id, "category": fast_cat}


async def _get_accessible_note(session, note_id: int, user: User) -> Note:
    note = await session.get(Note, note_id)
    if not note:
        raise HTTPException(404, "Заметка не найдена")
    if note.owner_id != user.id:
        raise HTTPException(403, "Нет доступа к этой заметке")
    return note


@app.post("/notes/{note_id}/prompt")
async def run_prompt_on_note(note_id: int, data: NotePromptRequest, x_auth_token: str | None = Header(default=None)):
    async with SessionLocal() as session:
        user = await get_current_user(session, x_auth_token)
        note = await _get_accessible_note(session, note_id, user)
        title, content = note.title, note.content

    category, ai_summary, _ = await process_note_ai(title, content, data.prompt, lat=None, lon=None)

    async with db_write_lock:
        async with SessionLocal() as session:
            note = await session.get(Note, note_id)
            if note:
                note.category = category or note.category
                note.ai_summary = ai_summary
                await session.commit()
            owner = await session.get(User, user.id)


    return {"status": "ok", "category": category, "ai_summary": ai_summary}


@app.post("/notes/{note_id}/toggle-done")
async def toggle_note_done(note_id: int, x_auth_token: str | None = Header(default=None)):
    async with db_write_lock:
        async with SessionLocal() as session:
            user = await get_current_user(session, x_auth_token)
            note = await _get_accessible_note(session, note_id, user)
            note.is_done = not bool(note.is_done)
            status = note.is_done
            await session.commit()
    return {"status": "ok", "is_done": status}


@app.post("/notes/{note_id}/toggle-pin")
async def toggle_note_pin(note_id: int, x_auth_token: str | None = Header(default=None)):
    async with db_write_lock:
        async with SessionLocal() as session:
            user = await get_current_user(session, x_auth_token)
            note = await _get_accessible_note(session, note_id, user)
            note.is_pinned = not bool(note.is_pinned)
            pinned = note.is_pinned
            await session.commit()
    return {"status": "ok", "is_pinned": pinned}


@app.patch("/notes/{note_id}/priority")
async def change_note_priority(note_id: int, data: NotePriorityRequest, x_auth_token: str | None = Header(default=None)):
    if data.priority not in ("high", "medium", "low"):
        raise HTTPException(400, "Недопустимый приоритет")
    async with db_write_lock:
        async with SessionLocal() as session:
            user = await get_current_user(session, x_auth_token)
            note = await _get_accessible_note(session, note_id, user)
            note.priority = data.priority
            await session.commit()
    return {"status": "ok", "priority": data.priority}


@app.post("/notes/{note_id}/notify")
async def send_note_to_tg(note_id: int, x_auth_token: str | None = Header(default=None)):
    async with SessionLocal() as session:
        user = await get_current_user(session, x_auth_token)
        note = await _get_accessible_note(session, note_id, user)
        p_label = PRIORITY_ICON.get(note.priority, "🟡 Средне")
        msg = f"📌 Заметка ({p_label}) от {user.username}:\n{note.category} «{note.title}»\n📝 {note.content}"
        if note.remind_at:
            msg += f"\n⏰ Время: {note.remind_at.replace('T', ' ')}"
        if note.ai_summary:
            msg += f"\n\n✨ Решение ИИ:\n{note.ai_summary}"

    ok, err = await notify_user_tg(user, msg)
    if not ok:
        raise HTTPException(400, f"Ошибка ТГ: {err}")
    return {"status": "sent"}


@app.patch("/notes/{note_id}")
async def update_note(note_id: int, data: NoteUpdate, x_auth_token: str | None = Header(default=None)):
    async with db_write_lock:
        async with SessionLocal() as session:
            user = await get_current_user(session, x_auth_token)
            note = await _get_accessible_note(session, note_id, user)
            if data.title is not None:
                note.title = data.title.strip() or "Без названия"
            note.content = data.content.strip()
            if data.priority in ("high", "medium", "low"):
                note.priority = data.priority
            if data.is_family is not None:
                note.is_family = data.is_family
            if data.remind_at is not None:
                note.remind_at = data.remind_at if data.remind_at else None
                note.notified = False
            if data.is_pinned is not None:
                note.is_pinned = data.is_pinned
            title, content = note.title, note.content
            await session.commit()

    return {"status": "updated"}


@app.delete("/notes/{note_id}")
async def delete_note(note_id: int, x_auth_token: str | None = Header(default=None)):
    async with db_write_lock:
        async with SessionLocal() as session:
            user = await get_current_user(session, x_auth_token)
            note = await _get_accessible_note(session, note_id, user)
            title = note.title
            await session.delete(note)
            await session.commit()

    return {"status": "deleted"}


@app.get("/notes")
async def get_user_notes(x_auth_token: str | None = Header(default=None)):
    async with SessionLocal() as session:
        user = await get_current_user(session, x_auth_token)
        q = select(Note).where(Note.owner_id == user.id).order_by(Note.id.desc())
        notes = (await session.execute(q)).scalars().all()
        notes_sorted = sorted(
            notes,
            key=lambda n: (
                bool(n.is_done),
                not bool(n.is_pinned),
                -PRIORITY_WEIGHT.get(n.priority or "medium", 2),
                -n.id
            )
        )
        return [{
            "id": n.id,
            "title": n.title,
            "content": n.content,
            "is_owner": n.owner_id == user.id,
            "is_family": bool(n.is_family),
            "remind_at": n.remind_at,
            "category": n.category or "📝 Заметка",
            "ai_summary": n.ai_summary,
            "priority": n.priority or "medium",
            "is_done": bool(n.is_done),
            "is_pinned": bool(n.is_pinned),
            "created_at": n.created_at or datetime.now().isoformat(),
        } for n in notes_sorted]


if __name__ == "__main__":
    import uvicorn

    try:
        import webview
    except ImportError:
        subprocess.check_call([sys.executable, "-m", "pip", "install", "pywebview"])
        import webview

    def start_cloudflare_tunnel():
        global PUBLIC_TUNNEL_URL
        time.sleep(2)
        matches = glob.glob(os.path.join(BASE_DIR, "cloudflared*"))
        if not matches:
            print("\n⚠️ Файл cloudflared не найден в папке проекта!\n")
            return

        exe_path = matches[0]
        process = subprocess.Popen(
            [exe_path, "tunnel", "--url", "http://127.0.0.1:8000"],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="ignore"
        )
        for line in process.stdout:
            m = re.search(r"https://[a-zA-Z0-9-]+\.trycloudflare\.com", line)
            if m and not PUBLIC_TUNNEL_URL:
                PUBLIC_TUNNEL_URL = m.group(0)
                publish_url_to_gist(PUBLIC_TUNNEL_URL)
                print("\n" + "="*65)
                print(f"🌍 ВЕЧНАЯ ССЫЛКА ДЛЯ ВСЕХ ПОЛЬЗОВАТЕЛЕЙ: {FRONTEND_URL}")
                print(f"🔌 Активный туннель (обновлён в Gist):  {PUBLIC_TUNNEL_URL}")
                print("="*65 + "\n")
                notify_tester_tg_sync(
                    f"🚀 Сервер «Тихо» запущен!\n"
                    f"🌍 Вечная ссылка для всех устройств:\n{FRONTEND_URL}\n"
                    f"🔌 Туннель обновлён автоматически."
                )

    def is_port_in_use(port: int) -> bool:
        import socket
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.settimeout(0.5)
            return s.connect_ex(("127.0.0.1", port)) == 0

    def free_port_8000_if_stale():
        if not is_port_in_use(8000):
            return
        if os.name == "nt":
            try:
                out = subprocess.check_output(["netstat", "-ano"], text=True, encoding="utf-8", errors="ignore")
                pids = set()
                for line in out.splitlines():
                    if ":8000" in line and ("LISTENING" in line or "ESTABLISHED" in line):
                        parts = line.strip().split()
                        if parts and parts[-1].isdigit():
                            pid = int(parts[-1])
                            if pid != os.getpid() and pid > 4:
                                pids.add(pid)
                for pid in pids:
                    subprocess.run(["taskkill", "/F", "/PID", str(pid)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                time.sleep(0.8)
            except Exception as e:
                print(f"⚠️ Не удалось освободить порт 8000 автоматически: {e}")

    def start_server():
        free_port_8000_if_stale()
        try:
            uvicorn.run("main:app", host="0.0.0.0", port=8000, reload=False, log_level="warning")
        except SystemExit:
            if not is_port_in_use(8000):
                raise

    threading.Thread(target=start_server, daemon=True).start()
    threading.Thread(target=start_cloudflare_tunnel, daemon=True).start()

    print("\n" + "="*65)
    print("🖥️  Открываю десктопное окно «Тихо»...")
    print(f"🌍  Вечный адрес (GitHub Pages): {FRONTEND_URL}")
    print("="*65 + "\n")

    time.sleep(1.5)
    webview_data_dir = os.path.join(BASE_DIR, ".webview_data")
    os.makedirs(webview_data_dir, exist_ok=True)
    webview.create_window(
        "Тихо — Планер + ИИ",
        "http://127.0.0.1:8000",
        width=1220,
        height=800,
        min_size=(420, 620)
    )
    webview.start(private_mode=False, storage_path=webview_data_dir)