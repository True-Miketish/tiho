import os
from datetime import datetime
from sqlalchemy import Column, Integer, String, Boolean, Float, ForeignKey, text
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker
from sqlalchemy.orm import declarative_base

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_URL = f"sqlite+aiosqlite:///{os.path.join(BASE_DIR, 'planner.db')}"

engine = create_async_engine(DB_URL, echo=False)
SessionLocal = async_sessionmaker(engine, expire_on_commit=False)
Base = declarative_base()


class User(Base):
    __tablename__ = "users"
    id = Column(Integer, primary_key=True, index=True)
    username = Column(String, unique=True, index=True)
    password = Column(String)
    auth_token = Column(String, unique=True, index=True, nullable=True)
    tg_chat_id = Column(String, nullable=True)
    tg_link_code = Column(String, unique=True, index=True, nullable=True)
    lat = Column(Float, default=59.875)
    lon = Column(Float, default=29.839)


class Note(Base):
    __tablename__ = "notes"
    id = Column(Integer, primary_key=True, index=True)
    owner_id = Column(Integer, ForeignKey("users.id"))
    title = Column(String)
    content = Column(String)
    is_family = Column(Boolean, default=False)
    remind_at = Column(String, nullable=True)
    notified = Column(Boolean, default=False)
    category = Column(String, default="⚡ Заметка")
    ai_summary = Column(String, nullable=True)
    priority = Column(String, default="medium")  # high, medium, low
    is_done = Column(Boolean, default=False)
    is_pinned = Column(Boolean, default=False)
    created_at = Column(String, default=lambda: datetime.now().isoformat())


class NotePermission(Base):
    __tablename__ = "note_permissions"
    id = Column(Integer, primary_key=True, index=True)
    note_id = Column(Integer, ForeignKey("notes.id"))
    user_id = Column(Integer, ForeignKey("users.id"))
    role = Column(String, default="viewer")


async def init_db():
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        for col_sql in [
            "ALTER TABLE users ADD COLUMN auth_token TEXT",
            "ALTER TABLE users ADD COLUMN tg_link_code TEXT",
            "ALTER TABLE notes ADD COLUMN priority TEXT DEFAULT 'medium'",
            "ALTER TABLE notes ADD COLUMN is_done BOOLEAN DEFAULT 0",
            "ALTER TABLE notes ADD COLUMN is_pinned BOOLEAN DEFAULT 0",
            "ALTER TABLE notes ADD COLUMN created_at TEXT",
        ]:
            try:
                await conn.execute(text(col_sql))
            except Exception:
                pass
