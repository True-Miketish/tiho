from datetime import datetime, timedelta, timezone
import os
import secrets
from typing import Optional
import httpx

TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
TELEGRAM_BOT_USERNAME = os.getenv("TELEGRAM_BOT_USERNAME", "").strip().lstrip("@")
TELEGRAM_WEBHOOK_SECRET = os.getenv("TELEGRAM_WEBHOOK_SECRET", "").strip()
LINK_CODE_TTL_MINUTES = 10


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def generate_link_code() -> str:
    """Генерирует читаемый одноразовый код привязки."""
    digits = "".join(str(secrets.randbelow(10)) for _ in range(6))
    return f"KF-{digits}"


def code_expiration_time() -> datetime:
    return utc_now() + timedelta(minutes=LINK_CODE_TTL_MINUTES)


def is_code_expired(expires_at: datetime) -> bool:
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)
    return utc_now() > expires_at


async def send_telegram_message(
    chat_id: int | str,
    text: str,
    bot_token: Optional[str] = None,
    parse_mode: str = "HTML",
) -> bool:
    """Отправляет сообщение в Telegram. При ошибке не роняет основной запрос."""
    token = (bot_token or TELEGRAM_BOT_TOKEN).strip()
    if not token or not chat_id:
        return False

    url = f"https://api.telegram.org/bot{token}/sendMessage"
    payload = {
        "chat_id": chat_id,
        "text": text,
        "parse_mode": parse_mode,
        "disable_web_page_preview": True,
    }

    try:
        async with httpx.AsyncClient(timeout=8.0) as client:
            resp = await client.post(url, json=payload)
            return resp.status_code == 200 and bool(resp.json().get("ok"))
    except httpx.HTTPError:
        return False


def format_note_notification(action: str, title: str, body: str = "") -> str:
    """Формирует текст уведомления о заметке."""
    safe_title = (title or "Без названия").replace("<", "&lt;").replace(">", "&gt;")
    clean_body = (body or "").strip().replace("<", "&lt;").replace(">", "&gt;")
    if len(clean_body) > 240:
        clean_body = clean_body[:237] + "..."

    headers = {
        "created": "Новая заметка",
        "updated": "Заметка обновлена",
        "reminder": "Напоминание по заметке",
    }
    header = headers.get(action, "Уведомление о заметке")

    lines = [f"<b>{header}</b>", f"<b>{safe_title}</b>"]
    if clean_body:
        lines.append(clean_body)
    return "\n".join(lines)
