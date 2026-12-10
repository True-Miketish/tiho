from aiogram import Bot, Dispatcher, types, F
from aiogram.filters import Command
from sqlalchemy import select
from database import SessionLocal, User, Note, NotePermission
from config import BOT_TOKEN

bot = Bot(token=BOT_TOKEN)
dp = Dispatcher()

@dp.message(Command("start"))
async def start_cmd(message: types.Message):
    username = message.from_user.username or f"user_{message.from_user.id}"
    async with SessionLocal() as session:
        result = await session.execute(select(User).where(User.username == username))
        user = result.scalar_one_or_none()

        if not user:
            user = User(username=username, password="1234", tg_chat_id=message.chat.id)
            session.add(user)
        else:
            user.tg_chat_id = message.chat.id
        await session.commit()

        await message.answer(
            f"👋 Привет! Твой Telegram привязан.\n"
            f"Чтобы привязать логин с сайта (например, mike), просто отправь:\n"
            f"`/link mike`"
        )

@dp.message(Command("link"))
async def link_account(message: types.Message):
    parts = message.text.split()
    if len(parts) < 2:
        return await message.answer("Напиши логин в одной строчке с командой! Вот так:\n/link mike")
    target_username = parts[1].strip()

    async with SessionLocal() as session:
        # Отвязываем старый аккаунт от этого чата, чтобы не было путаницы
        old_users = (await session.execute(select(User).where(User.tg_chat_id == message.chat.id))).scalars().all()
        for u in old_users:
            u.tg_chat_id = None

        res = await session.execute(select(User).where(User.username == target_username))
        user = res.scalar_one_or_none()
        if not user:
            # Если еще не успел войти на сайте — создаем автоматически
            user = User(username=target_username, password="1234", tg_chat_id=message.chat.id)
            session.add(user)
        else:
            user.tg_chat_id = message.chat.id

        await session.commit()
        await message.answer(
            f"✅ Готово! Логин `{target_username}` (пароль: `{user.password}`) привязан к твоему Telegram!\n"
            f"Теперь перезагрузи страницу сайта — плашка сверху станет зеленой."
        )

@dp.message(F.location)
async def handle_location(message: types.Message):
    async with SessionLocal() as session:
        res = await session.execute(select(User).where(User.tg_chat_id == message.chat.id))
        user = res.scalar_one_or_none()
        if user:
            user.lat = message.location.latitude
            user.lon = message.location.longitude
            await session.commit()
            await message.answer(f"📍 Координаты обновлены ({user.lat:.4f}, {user.lon:.4f})!")

@dp.message(Command("notes"))
async def list_notes(message: types.Message):
    async with SessionLocal() as session:
        res = await session.execute(select(User).where(User.tg_chat_id == message.chat.id))
        user = res.scalar_one_or_none()
        if not user:
            return await message.answer("Сначала привяжи логин командой: /link mike")

        own_notes = (await session.execute(select(Note).where(Note.owner_id == user.id))).scalars().all()
        shared_query = (
            select(Note, NotePermission.role)
            .join(NotePermission, Note.id == NotePermission.note_id)
            .where(NotePermission.user_id == user.id)
        )
        shared_notes = (await session.execute(shared_query)).all()

        text = f"📓 Заметки аккаунта {user.username}:\n"
        for n in own_notes:
            text += f"• [ID {n.id}] ({n.category}) {n.title}: {n.content}\n"

        text += "\n👨‍👩‍👧 Семейные заметки:\n"
        for n, role in shared_notes:
            r_icon = "✏️ Редактор" if role == "editor" else "👀 Читатель"
            text += f"• [ID {n.id}] {n.title}: {n.content} [{r_icon}]\n"

        await message.answer(text)

async def send_tg_notification(chat_id: int | None, text: str):
    if chat_id:
        try:
            await bot.send_message(chat_id=chat_id, text=text)
        except Exception as e:
            print(f"Ошибка отправки в ТГ: {e}")
